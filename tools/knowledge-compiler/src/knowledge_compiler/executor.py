"""Sandboxed execution of compiled procedures.

Safety model
------------
* Every run happens in a fresh temporary directory (or an explicit ``workdir``); ``HOME`` points
  at it and builtins (``cd``, ``mkdir``, ``cat``, ``touch``, file-write steps) cannot leave it.
* Only an allowlisted set of environment variables is inherited.
* Shell code is **not** handed to a shell. Each logical line is tokenised with ``shlex`` and run
  as an argv list; ``cd``, ``export``, ``VAR=value``, ``VAR=$(cmd)``, ``&&`` and ``;`` are
  interpreted natively. Lines that need real shell features (pipes, redirects, globbing, ...)
  only run with ``allow_shell=True`` and then with parameter values ``shlex.quote``-d.
* Parameter values are substituted per token after tokenisation, so they cannot inject
  arguments or shell syntax.
* Steps assessed ``high``/``critical`` risk are refused unless ``allow_risk=True``.
* Each step has a timeout; the run stops at the first failure unless ``stop_on_failure=False``.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .model import Command, Expectation, Procedure, Step
from .params import canonical_name, format_value, substitute
from .render import SHELL_STYLES, TEXT_STYLES, bind_parameters, missing_required
from .risk import assess, level_value, max_level
from .shellutil import logical_lines, needs_shell, scan_features, split_chain, tokenize

ENV_ALLOWLIST = (
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR", "LANG",
    "LC_ALL", "LC_CTYPE", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS", "LOCALAPPDATA", "APPDATA",
    "PROGRAMDATA", "PROGRAMFILES", "SSL_CERT_FILE", "SSL_CERT_DIR",
)
PY_ALIASES = {"python", "python3", "py", "python.exe", "python3.exe"}
_ASSIGN_RE = re.compile(r"^(?:export\s+|declare\s+(?:-x\s+)?|local\s+|readonly\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.S)
_ASSIGN_SUBST_RE = re.compile(r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=\"?\$\((.*)\)\"?$", re.S)
BUILTINS = {"echo", "cd", "pwd", "export", "unset", "set", "true", "false", "mkdir", "cat", "touch", "sleep", "exit", ":"}


def _is_wsl_stub(exe: str) -> bool:
    """Detect Windows WSL bash stubs (System32/WindowsApps) which cannot execute host-sandbox pipes reliably."""
    norm = os.path.normcase(os.path.abspath(exe))
    return norm.endswith((
        os.path.normcase(r"\system32\bash.exe"),
        os.path.normcase(r"\syswow64\bash.exe"),
        os.path.normcase(r"\windowsapps\bash.exe"),
    ))


def find_posix_shell(path: str | None = None) -> str | None:
    """Locate a native POSIX shell (``bash`` or ``sh``), avoiding Windows WSL stubs."""
    search_path = path if path is not None else os.environ.get("PATH", "")
    if os.name != "nt":
        return shutil.which("bash", path=search_path) or shutil.which("sh", path=search_path)
    # On Windows, search PATH entries while skipping WSL stubs, then check Git for Windows.
    dirs = [d for d in search_path.split(os.pathsep) if d]
    for exe_name in ("bash", "sh"):
        for d in dirs:
            cand = shutil.which(exe_name, path=d)
            if cand and not _is_wsl_stub(cand):
                return cand
    git_roots: list[Path] = []
    git_exe = shutil.which("git", path=search_path)
    if git_exe:
        gp = Path(git_exe).resolve()
        git_roots.extend([gp.parent.parent, gp.parent])
    for env_key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(env_key)
        if base:
            git_roots.append(Path(base) / "Git")
            git_roots.append(Path(base) / "Programs" / "Git")
    for root in git_roots:
        for rel in ("bin/bash.exe", "usr/bin/bash.exe", "bin/sh.exe", "usr/bin/sh.exe"):
            cand = root / rel
            if cand.is_file():
                return str(cand)
    return None


class SandboxError(RuntimeError):
    pass


@dataclass
class RunOptions:
    timeout: float = 60.0
    allow_risk: bool = False
    allow_shell: bool = False
    stop_on_failure: bool = True
    workdir: str | None = None
    env_allow: tuple[str, ...] = ()
    keep_sandbox: bool = False
    check_preconditions: bool = True
    max_output: int = 20000


@dataclass
class CommandResult:
    kind: str
    display: str
    argv: list[str] | None = None
    returncode: int | None = None
    stdout: str = ""
    stderr: str = ""
    duration: float = 0.0
    error: str | None = None
    builtin: bool = False

    @property
    def ok(self) -> bool:
        return self.error is None and self.returncode == 0


@dataclass
class AssertionResult:
    kind: str
    expected: Any
    passed: bool | None
    detail: str = ""


@dataclass
class StepResult:
    index: int
    text: str
    status: str = "pending"  # passed | failed | refused | manual | skipped
    risk: str = "none"
    commands: list[CommandResult] = field(default_factory=list)
    assertions: list[AssertionResult] = field(default_factory=list)
    captured: dict[str, str] = field(default_factory=dict)
    error: str | None = None
    duration: float = 0.0


@dataclass
class RunLog:
    procedure: str
    title: str
    status: str = "pending"  # passed | failed | refused | precondition_failed | invalid
    params: dict[str, Any] = field(default_factory=dict)
    sandbox: str = ""
    started: float = 0.0
    duration: float = 0.0
    preconditions: list[dict] = field(default_factory=list)
    steps: list[StepResult] = field(default_factory=list)
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == "passed"

    def to_dict(self) -> dict:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False, default=str)

    def summary(self) -> str:
        lines = [f"{self.title} ({self.procedure}): {self.status.upper()} in {self.duration:.2f}s"]
        for s in self.steps:
            mark = {"passed": "ok", "failed": "FAIL", "refused": "REFUSED", "manual": "manual", "skipped": "skip"}.get(s.status, s.status)
            lines.append(f"  [{mark:>7}] step {s.index}: {s.text.splitlines()[0][:70] if s.text else ''}")
            if s.error:
                lines.append(f"            {s.error}")
            for a in s.assertions:
                if a.passed is False:
                    lines.append(f"            assertion failed: {a.kind} {a.expected!r} {a.detail}")
        if self.error:
            lines.append(f"  error: {self.error}")
        return "\n".join(lines)


class TraceWriter:
    """Accumulates IronTrace v1 events for a run."""

    def __init__(self, run_id: str):
        self.run_id = run_id
        self.events: list[dict] = []

    def emit(self, type_: str, data: dict, span_id: str | None = None, parent_id: str | None = None) -> None:
        ev: dict[str, Any] = {"v": 1, "run_id": self.run_id, "seq": len(self.events), "ts": round(time.time(), 6),
                              "type": type_, "data": data}
        if span_id:
            ev["span_id"] = span_id
        if parent_id:
            ev["parent_id"] = parent_id
        self.events.append(ev)

    def to_jsonl(self) -> str:
        return "\n".join(json.dumps(e, ensure_ascii=False, default=str) for e in self.events) + "\n"

    def write(self, path: str | Path) -> None:
        Path(path).write_text(self.to_jsonl(), encoding="utf-8")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def check_expectation(exp: Expectation, stdout: str, stderr: str, rc: int | None, values: dict[str, Any]) -> AssertionResult:
    combined = stdout + ("\n" + stderr if stderr else "")
    if exp.kind == "exit_code":
        return AssertionResult("exit_code", exp.value, rc == int(exp.value), f"got {rc}")
    if exp.kind == "manual":
        return AssertionResult("manual", exp.value, None, "not machine-checkable")
    if exp.kind == "contains":
        want, _ = substitute(str(exp.value), values, TEXT_STYLES)
        ok = want in combined or _norm(want) in _norm(combined)
        return AssertionResult("contains", want, ok, "" if ok else f"not found in output ({len(combined)} chars)")
    if exp.kind == "regex":
        pat, _ = substitute(str(exp.value), values, TEXT_STYLES)
        try:
            ok = re.search(pat, combined, re.M) is not None
        except re.error as e:
            return AssertionResult("regex", pat, False, f"invalid regex: {e}")
        return AssertionResult("regex", pat, ok, "" if ok else "no match")
    if exp.kind == "lines":
        out_lines = [_norm(l) for l in combined.split("\n") if l.strip()]
        missing = []
        for want in exp.value:
            w, unbound = substitute(str(want), values, TEXT_STYLES)
            pattern = _line_pattern(_norm(w))
            if not any(pattern.search(l) for l in out_lines):
                missing.append(w)
        ok = not missing
        return AssertionResult("lines", exp.value, ok, "" if ok else f"missing lines: {missing[:3]}")
    return AssertionResult(exp.kind, exp.value, None, "unknown expectation kind")


def _line_pattern(line: str) -> re.Pattern:
    """Literal line match where ``...`` and leftover ``<placeholders>`` are wildcards."""
    parts = re.split(r"\.\.\.|\u2026|<[A-Za-z][\w.-]*>", line)
    return re.compile(".*".join(re.escape(p.strip()) if i in (0, len(parts) - 1) else re.escape(p) for i, p in enumerate(parts)))


class Executor:
    def __init__(self, proc: Procedure, values: dict[str, Any], options: RunOptions | None = None,
                 trace: TraceWriter | None = None):
        self.proc = proc
        self.opts = options or RunOptions()
        self.values = dict(values)
        self.trace = trace
        self.root: Path = Path(".")
        self.cwd: Path = Path(".")
        self.env: dict[str, str] = {}
        self._owns_root = False
        self._span = 0
        self._scripts = 0

    # ------------------------------------------------------------------ setup
    def _setup(self) -> None:
        if self.opts.workdir:
            self.root = Path(self.opts.workdir).resolve()
            self.root.mkdir(parents=True, exist_ok=True)
        else:
            self.root = Path(tempfile.mkdtemp(prefix="kc-run-")).resolve()
            self._owns_root = True
        self.cwd = self.root
        env = {k: v for k, v in os.environ.items() if k.upper() in ENV_ALLOWLIST or k in self.opts.env_allow}
        py_dir = str(Path(sys.executable).resolve().parent)
        path_key = next((k for k in env if k.upper() == "PATH"), "PATH")
        cur_path = env.get(path_key, "")
        if py_dir and py_dir not in cur_path.split(os.pathsep):
            env[path_key] = py_dir + (os.pathsep + cur_path if cur_path else "")
        env["HOME"] = str(self.root)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        env["KC_SANDBOX"] = str(self.root)
        for k, v in self.values.items():
            if v is not None:
                env[k.upper()] = format_value(v)
        self.env = env

    def _teardown(self) -> None:
        if self._owns_root and not self.opts.keep_sandbox:
            shutil.rmtree(self.root, ignore_errors=True)

    def _ctx(self) -> dict[str, Any]:
        ctx = {canonical_name(k): v for k, v in self.env.items()}
        ctx.update(self.values)
        return ctx

    def _inside(self, p: Path) -> Path:
        target = (self.cwd / p).resolve() if not p.is_absolute() else p.resolve()
        try:
            target.relative_to(self.root)
        except ValueError:
            raise SandboxError(f"path {str(p)!r} escapes the sandbox") from None
        return target

    # ------------------------------------------------------------------ run
    def run(self) -> RunLog:
        secrets = {p.name for p in self.proc.parameters if p.secret}
        log = RunLog(procedure=self.proc.id, title=self.proc.title, started=time.time(),
                     params={k: ("***" if k in secrets else v) for k, v in self.values.items()})
        t0 = time.monotonic()
        if self.trace:
            self.trace.emit("run_start", {"goal": self.proc.title, "agent": "knowledge-compiler",
                                          "inputs": dict(log.params), "env": {"platform": sys.platform}})
        missing = missing_required(self.proc.parameters, self.values)
        if missing:
            log.status = "invalid"
            log.error = "missing required parameters: " + ", ".join(missing)
            return self._finish(log, t0)
        if self.opts.check_preconditions:
            failed = False
            for pc in self.proc.preconditions:
                if pc.kind == "command" and pc.command:
                    ok = pc.command in PY_ALIASES or shutil.which(pc.command) is not None
                    log.preconditions.append({"text": pc.text, "command": pc.command, "ok": ok})
                    failed = failed or not ok
                else:
                    log.preconditions.append({"text": pc.text, "ok": None})
            if failed:
                log.status = "precondition_failed"
                log.error = "required commands not found: " + ", ".join(
                    p["command"] for p in log.preconditions if p.get("ok") is False)
                return self._finish(log, t0)
        self._setup()
        log.sandbox = str(self.root)
        try:
            failed = False
            for step in self.proc.steps:
                if failed and self.opts.stop_on_failure:
                    log.steps.append(StepResult(index=step.index, text=step.text, status="skipped", risk=step.risk))
                    continue
                res = self._run_step(step)
                log.steps.append(res)
                if res.status in ("failed", "refused"):
                    failed = True
                    if res.status == "refused" and log.status == "pending":
                        log.status = "refused"
            if log.status == "pending":
                log.status = "failed" if failed else "passed"
        finally:
            self._teardown()
        return self._finish(log, t0)

    def _finish(self, log: RunLog, t0: float) -> RunLog:
        log.duration = round(time.monotonic() - t0, 4)
        if self.trace:
            if log.error:
                self.trace.emit("error", {"kind": log.status, "message": log.error})
            self.trace.emit("run_end", {"status": "success" if log.ok else ("aborted" if log.status in ("refused", "invalid", "precondition_failed") else "failure"),
                                        "outcome": {"status": log.status, "steps": [s.status for s in log.steps]},
                                        "summary": log.summary().split("\n")[0]})
        return log

    def _rendered_risk(self, step: Step) -> tuple[str, list[dict]]:
        ctx = self._ctx()
        findings = list(step.risk_findings)
        level = step.risk
        for c in step.commands:
            if c.kind == "shell":
                txt, _ = substitute(c.code, ctx, SHELL_STYLES)
                extra = assess(txt, c.lang or "shell")
            elif c.kind == "python":
                txt, _ = substitute(c.code, ctx, TEXT_STYLES)
                extra = assess(txt, "python")
            else:
                extra = []
            for f in extra:
                if f.rule not in {x["rule"] for x in findings}:
                    findings.append(f.to_dict())
                    level = max_level([level, f.level])
        return level, findings

    def _run_step(self, step: Step) -> StepResult:
        res = StepResult(index=step.index, text=step.text, risk=step.risk)
        t0 = time.monotonic()
        if step.manual:
            res.status = "manual"
            res.assertions = [AssertionResult("manual", e.value, None, "manual step") for e in step.expectations]
            return res
        level, findings = self._rendered_risk(step)
        res.risk = level
        if level_value(level) >= level_value("high") and not self.opts.allow_risk:
            res.status = "refused"
            rules = ", ".join(f"{f['rule']} ({f['level']})" for f in findings if level_value(f["level"]) >= level_value("high"))
            res.error = f"refused: risk {level} [{rules}]; rerun with allow_risk to execute"
            if self.trace:
                self.trace.emit("error", {"kind": "refused", "message": res.error, "context": {"step": step.index}})
            return res
        deadline = t0 + self.opts.timeout
        step_out: list[str] = []
        step_err: list[str] = []
        failed = False
        expect_nonzero = any(e.kind == "exit_code" and int(e.value) != 0 for e in step.all_expectations())
        for cmd in step.commands:
            results = self._run_command(cmd, deadline)
            res.commands.extend(results)
            out = "".join(r.stdout for r in results)
            err = "".join(r.stderr for r in results)
            step_out.append(out)
            step_err.append(err)
            last = results[-1] if results else None
            rc = last.returncode if last else 0
            for e in cmd.expect:
                res.assertions.append(check_expectation(e, out, err, rc, self._ctx()))
            bad = [r for r in results if not r.ok]
            if bad and not (expect_nonzero and all(r.error is None for r in bad)):
                failed = True
                res.error = bad[0].error or f"command exited with {bad[0].returncode}: {bad[0].display[:120]}"
                break
        last_rc = res.commands[-1].returncode if res.commands else 0
        for e in step.expectations:
            res.assertions.append(check_expectation(e, "".join(step_out), "".join(step_err), last_rc, self._ctx()))
        if step.captures and not failed:
            val = (res.commands[-1].stdout if res.commands else "").strip()
            self.values[step.captures] = val
            self.env[step.captures.upper()] = val
            res.captured[step.captures] = val
        if any(a.passed is False for a in res.assertions):
            failed = True
            res.error = res.error or "assertion failed"
        res.status = "failed" if failed else "passed"
        res.duration = round(time.monotonic() - t0, 4)
        return res

    # ------------------------------------------------------------------ commands
    def _record(self, r: CommandResult) -> CommandResult:
        mx = self.opts.max_output
        if len(r.stdout) > mx:
            r.stdout = r.stdout[:mx] + f"\n...[truncated {len(r.stdout) - mx} chars]"
        if len(r.stderr) > mx:
            r.stderr = r.stderr[:mx] + f"\n...[truncated {len(r.stderr) - mx} chars]"
        if self.trace:
            self._span += 1
            sid = f"s{self._span}"
            self.trace.emit("tool_call", {"tool": r.kind, "args": {"command": r.display, "argv": r.argv, "cwd": str(self.cwd)},
                                          "call_id": sid}, span_id=sid)
            data: dict[str, Any] = {"call_id": sid, "ok": r.ok, "output": r.stdout[-2000:], "latency_ms": round(r.duration * 1000, 3)}
            if not r.ok:
                data["error"] = r.error or f"exit code {r.returncode}"
            self.trace.emit("tool_result", data, span_id=sid)
        return r

    def _run_command(self, cmd: Command, deadline: float) -> list[CommandResult]:
        ctx = self._ctx()
        if cmd.kind in ("write_file", "append_file"):
            path, _ = substitute(cmd.path or "", ctx, ("angle", "mustache", "bracket"))
            content, _ = substitute(cmd.code, ctx, ("angle", "mustache", "bracket"))
            r = CommandResult(kind=cmd.kind, display=f"{cmd.kind} {path}", builtin=True)
            try:
                target = self._inside(Path(path))
                target.parent.mkdir(parents=True, exist_ok=True)
                mode = "a" if cmd.kind == "append_file" else "w"
                with open(target, mode, encoding="utf-8", newline="\n") as fh:
                    fh.write(content if content.endswith("\n") else content + "\n")
                r.returncode = 0
                r.stdout = f"wrote {len(content.encode('utf-8'))} bytes to {path}\n"
            except (SandboxError, OSError) as e:
                r.error = str(e)
                r.returncode = 1
            return [self._record(r)]
        if cmd.kind == "python":
            code, _ = substitute(cmd.code, ctx, TEXT_STYLES)
            scripts = self.root / ".kc"
            scripts.mkdir(exist_ok=True)
            self._scripts += 1
            script = scripts / f"cmd_{self._scripts}.py"
            script.write_text(code + "\n", encoding="utf-8")
            argv = [sys.executable, str(script)]
            return [self._record(self._spawn(argv, "python", code.split("\n")[0][:80] + (" ..." if "\n" in code else ""), deadline))]
        # shell
        lang = (cmd.lang or "").lower()
        if lang in ("powershell", "ps1", "pwsh", "ps", "posh", "cmd", "bat", "batch", "dos", "batchfile"):
            return [self._record(self._foreign_shell(cmd.code, lang, deadline))]
        results: list[CommandResult] = []
        for line, _ in logical_lines(cmd.code):
            line_results = self._run_line(line, deadline)
            results.extend(line_results)
            if line_results and not line_results[-1].ok:
                break
        return results

    def _foreign_shell(self, code: str, lang: str, deadline: float) -> CommandResult:
        if not self.opts.allow_shell:
            return CommandResult(kind="shell", display=code[:120], returncode=None,
                                 error=f"{lang} block requires allow_shell")
        ctx = self._ctx()
        rendered, _ = substitute(code, ctx, ("angle", "mustache", "bracket"))
        if lang in ("cmd", "bat", "batch", "dos", "batchfile"):
            if os.name != "nt":
                return CommandResult(kind="shell", display=code[:120], error="cmd.exe is only available on Windows")
            argv = ["cmd", "/d", "/c", rendered]
        else:
            ps = shutil.which("pwsh") or shutil.which("powershell")
            if not ps:
                return CommandResult(kind="shell", display=code[:120], error="PowerShell not found")
            argv = [ps, "-NoProfile", "-NonInteractive", "-Command", rendered]
        return self._spawn(argv, "shell", rendered[:120], deadline)

    def _run_line(self, line: str, deadline: float) -> list[CommandResult]:
        m = _ASSIGN_SUBST_RE.match(line.strip())
        if m and not needs_shell(m.group(2)):
            inner = self._run_simple(m.group(2), deadline)
            out = [inner]
            if inner.ok:
                self._assign(m.group(1), inner.stdout.strip())
                out.append(self._record(CommandResult(kind="builtin", display=f"{m.group(1)}=$({m.group(2)})", returncode=0, builtin=True)))
            return out
        if needs_shell(line):
            feats = sorted(scan_features(line) - {"and", "sequence"})
            if not self.opts.allow_shell:
                return [self._record(CommandResult(kind="shell", display=line[:200], error=f"requires a shell ({', '.join(feats)}); rerun with allow_shell"))]
            return [self._record(self._posix_shell(line, deadline))]
        results: list[CommandResult] = []
        for op, seg in split_chain(line):
            if op == "&&" and results and not results[-1].ok:
                break
            results.append(self._run_simple(seg, deadline))
            if not results[-1].ok and op != ";" and results[-1].error:
                break
        return results

    def _posix_shell(self, line: str, deadline: float) -> CommandResult:
        sh = find_posix_shell(self.env.get("PATH"))
        if not sh:
            return CommandResult(kind="shell", display=line[:200], error="no POSIX shell (bash/sh) available")
        import shlex
        ctx = {k: v for k, v in self._ctx().items() if k in self.values}
        rendered, _ = substitute(line, ctx, ("angle", "mustache", "bracket"), quote=shlex.quote)
        return self._spawn([sh, "-c", rendered], "shell", rendered[:200], deadline)

    def _assign(self, name: str, value: str) -> None:
        cname = canonical_name(name)
        self.values[cname] = value
        self.env[name] = value

    def _expand(self, token: str) -> str:
        out, _ = substitute(token, self._ctx(), SHELL_STYLES)
        return out

    def _run_simple(self, seg: str, deadline: float) -> CommandResult:
        seg = seg.strip()
        am = _ASSIGN_RE.match(seg)
        if am and " " not in am.group(1):
            try:
                toks = tokenize(am.group(2)) if am.group(2).strip() else []
            except ValueError as e:
                return self._record(CommandResult(kind="builtin", display=seg, error=f"cannot tokenize: {e}"))
            if len(toks) <= 1:
                self._assign(am.group(1), self._expand(toks[0]) if toks else "")
                return self._record(CommandResult(kind="builtin", display=seg, returncode=0, builtin=True))
        try:
            toks = tokenize(seg)
        except ValueError as e:
            return self._record(CommandResult(kind="shell", display=seg, error=f"cannot tokenize: {e}"))
        if not toks:
            return CommandResult(kind="builtin", display=seg, returncode=0, builtin=True)
        argv = [self._expand(t) for t in toks]
        env_over: dict[str, str] = {}
        while argv and re.match(r"^[A-Za-z_]\w*=", argv[0]) and len(argv) > 1:
            k, v = argv.pop(0).split("=", 1)
            env_over[k] = v
        if argv[0] in BUILTINS:
            return self._record(self._builtin(argv, seg))
        if argv[0] == "sudo":
            return self._record(CommandResult(kind="shell", display=seg, argv=argv, error="sudo is not allowed in the sandbox"))
        prog = argv[0]
        if prog in PY_ALIASES or prog.lower().endswith(("/python", "/python3")):
            argv[0] = sys.executable
        elif prog in ("pip", "pip3"):
            argv = [sys.executable, "-m", "pip"] + argv[1:]
        else:
            found = shutil.which(prog, path=self.env.get("PATH"))
            if not found and ("/" in prog or "\\" in prog):
                try:
                    cand = self._inside(Path(prog))
                    found = str(cand) if cand.exists() else None
                except SandboxError:
                    found = None
            if not found:
                return self._record(CommandResult(kind="shell", display=seg, argv=argv, returncode=127,
                                                  error=f"command not found: {prog}"))
            argv[0] = found
        return self._record(self._spawn(argv, "shell", seg, deadline, env_over))

    def _spawn(self, argv: list[str], kind: str, display: str, deadline: float,
               env_over: dict[str, str] | None = None) -> CommandResult:
        remaining = deadline - time.monotonic()
        r = CommandResult(kind=kind, display=display, argv=list(argv))
        if remaining <= 0:
            r.error = f"timeout: step exceeded {self.opts.timeout}s"
            return r
        env = dict(self.env)
        if env_over:
            env.update(env_over)
        t0 = time.monotonic()
        try:
            cp = subprocess.run(argv, cwd=str(self.cwd), env=env, capture_output=True, stdin=subprocess.DEVNULL,
                                timeout=remaining, shell=False)
            r.returncode = cp.returncode
            r.stdout = cp.stdout.decode("utf-8", errors="replace").replace("\r\n", "\n")
            r.stderr = cp.stderr.decode("utf-8", errors="replace").replace("\r\n", "\n")
        except subprocess.TimeoutExpired as e:
            r.error = f"timeout after {self.opts.timeout}s"
            r.stdout = (e.stdout or b"").decode("utf-8", errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        except OSError as e:
            r.error = f"failed to start: {e}"
        r.duration = round(time.monotonic() - t0, 4)
        return r

    def _builtin(self, argv: list[str], display: str) -> CommandResult:
        r = CommandResult(kind="builtin", display=display, argv=list(argv), returncode=0, builtin=True)
        name, args = argv[0], argv[1:]
        try:
            if name == "echo":
                newline = True
                while args and args[0] in ("-n", "-e", "-E", "-ne", "-en"):
                    if "n" in args[0]:
                        newline = False
                    args = args[1:]
                r.stdout = " ".join(args) + ("\n" if newline else "")
            elif name == "cd":
                target = args[0] if args else str(self.root)
                if target == "~":
                    target = str(self.root)
                new = self._inside(Path(target))
                if not new.is_dir():
                    raise SandboxError(f"cd: no such directory: {target}")
                self.cwd = new
            elif name == "pwd":
                r.stdout = str(self.cwd) + "\n"
            elif name == "export":
                for a in args:
                    if "=" in a:
                        k, v = a.split("=", 1)
                        self._assign(k, v)
                    elif canonical_name(a) in self.values:
                        self.env[a] = format_value(self.values[canonical_name(a)])
            elif name == "unset":
                for a in args:
                    self.env.pop(a, None)
                    self.values.pop(canonical_name(a), None)
            elif name in ("set", ":", "true"):
                pass
            elif name == "false":
                r.returncode = 1
            elif name == "exit":
                r.returncode = int(args[0]) if args else 0
            elif name == "mkdir":
                parents = any(a in ("-p", "--parents") for a in args)
                for a in (x for x in args if not x.startswith("-")):
                    self._inside(Path(a)).mkdir(parents=parents, exist_ok=parents)
            elif name == "touch":
                for a in (x for x in args if not x.startswith("-")):
                    p = self._inside(Path(a))
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.touch()
            elif name == "cat":
                r.stdout = "".join(self._inside(Path(a)).read_text(encoding="utf-8", errors="replace")
                                   for a in args if not a.startswith("-"))
            elif name == "sleep":
                time.sleep(min(float(args[0]) if args else 0.0, self.opts.timeout))
        except (SandboxError, OSError, ValueError) as e:
            r.returncode = 1
            r.error = f"{name}: {e}"
        return r


def run_procedure(proc: Procedure, params: dict[str, Any] | None = None, options: RunOptions | None = None,
                  trace: TraceWriter | None = None, bind: bool = True) -> RunLog:
    """Bind ``params`` (coercing types, applying defaults) and execute ``proc`` in a sandbox."""
    values = bind_parameters(proc.parameters, params or {}) if bind else dict(params or {})
    return Executor(proc, values, options, trace).run()
