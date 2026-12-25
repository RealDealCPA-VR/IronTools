"""Execution-checked scoring of generated code.

Generated code is untrusted. It runs in a separate interpreter (``python -I``: isolated mode,
no user site-packages, no PYTHON* env vars), inside a fresh temporary directory, with a hard
timeout. Each unit test is an expression/statement string (usually an ``assert``) executed
after the solution; the harness reports which tests passed as one JSON line on stdout.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

_FENCE = re.compile(r"```[ \t]*([A-Za-z0-9_+-]*)[ \t]*\r?\n(.*?)```", re.DOTALL)

HARNESS = r'''
import json, sys, io, contextlib
results = []
ns = {"__name__": "solution"}
with open("solution.py", encoding="utf-8") as _f:
    src = _f.read()
with open("tests.json", encoding="utf-8") as _f:
    tests = json.load(_f)
sink = io.StringIO()
try:
    with contextlib.redirect_stdout(sink):
        exec(compile(src, "solution.py", "exec"), ns)
except BaseException as exc:
    print("@@RESULT@@" + json.dumps({"compile_error": f"{type(exc).__name__}: {exc}", "results": []}))
    sys.exit(0)
for t in tests:
    try:
        with contextlib.redirect_stdout(sink):
            exec(compile(t, "<test>", "exec"), ns)
        results.append([True, ""])
    except BaseException as exc:
        results.append([False, f"{type(exc).__name__}: {exc}"[:200]])
print("@@RESULT@@" + json.dumps({"compile_error": None, "results": results}))
'''


@dataclass
class ExecResult:
    passed: int
    total: int
    error: str | None = None
    failures: list[str] = field(default_factory=list)
    timed_out: bool = False

    @property
    def pass_rate(self) -> float:
        return self.passed / self.total if self.total else 0.0


def extract_code(text: str, entry: str | None = None) -> str:
    """Pull Python source out of a model response.

    Prefers a fenced block that defines *entry*, then any python/py/unfenced-language
    block, then the raw text from the first ``def``/``import`` line onwards.
    """
    blocks = [(lang.lower(), body) for lang, body in _FENCE.findall(text)]
    if blocks:
        if entry:
            for lang, body in blocks:
                if re.search(rf"\bdef\s+{re.escape(entry)}\s*\(", body):
                    return body.strip("\n")
        for lang, body in blocks:
            if lang in ("python", "py", "python3", ""):
                return body.strip("\n")
        return blocks[0][1].strip("\n")
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if re.match(r"\s*(def |import |from |class |@)", line):
            return "\n".join(lines[i:]).strip("\n")
    return text.strip()


def run_tests(code: str, tests: list[str], *, timeout: float = 10.0) -> ExecResult:
    """Run *tests* against *code* in an isolated subprocess."""
    if not tests:
        return ExecResult(0, 0, error="no tests")
    with tempfile.TemporaryDirectory(prefix="mp-exec-") as tmp:
        tmp_path = Path(tmp)
        (tmp_path / "solution.py").write_text(code, encoding="utf-8")
        (tmp_path / "tests.json").write_text(json.dumps(tests), encoding="utf-8")
        (tmp_path / "harness.py").write_text(HARNESS, encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "PATH", "TEMP", "TMP", "HOME", "USERPROFILE")}
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            proc = subprocess.run(
                [sys.executable, "-I", "harness.py"], cwd=tmp, capture_output=True, text=True,
                timeout=timeout, env=env, stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace",
            )
        except subprocess.TimeoutExpired:
            return ExecResult(0, len(tests), error=f"timeout after {timeout}s", timed_out=True)
        marker = [ln for ln in proc.stdout.splitlines() if ln.startswith("@@RESULT@@")]
        if not marker:
            err = (proc.stderr or proc.stdout or "no output").strip().splitlines()
            return ExecResult(0, len(tests), error=(err[-1] if err else "crashed")[:300])
        try:
            payload = json.loads(marker[-1][len("@@RESULT@@"):])
        except json.JSONDecodeError as exc:
            return ExecResult(0, len(tests), error=f"malformed harness output: {exc}")
        if payload.get("compile_error"):
            return ExecResult(0, len(tests), error=payload["compile_error"][:300])
        results = payload.get("results")
        if not isinstance(results, list) or len(results) != len(tests):
            return ExecResult(0, len(tests), error="harness returned unexpected result count")
        passed = sum(1 for ok, _ in results if ok)
        failures = [f"{tests[i]} -> {msg}" for i, (ok, msg) in enumerate(results) if not ok]
        return ExecResult(passed, len(tests), failures=failures[:5])
