"""Regression test generation: one pytest file per failure cluster."""
from __future__ import annotations

import ast
import os
import pprint
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import Cluster, ErrorEvent, Frame
from .normalize import is_library_frame

_IDENT = re.compile(r"^[A-Za-z_]\w*$")


@dataclass
class Reproduction:
    target: str                     # "module:qualname"
    args: list[Any] = field(default_factory=list)
    kwargs: dict[str, Any] = field(default_factory=dict)
    strategy: str = ""              # repro-block | tool-map | frame-literal-args
    import_root: str | None = None  # directory to put on sys.path


@dataclass
class GeneratedTest:
    fingerprint: str
    path: Path
    reproducible: bool
    strategy: str
    target: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"fingerprint": self.fingerprint, "path": str(self.path), "reproducible": self.reproducible,
                "strategy": self.strategy, "target": self.target}


# --------------------------------------------------------------------------------------
# reproduction derivation
# --------------------------------------------------------------------------------------
def resolve_module(filename: str, project_root: Path) -> tuple[str, Path] | None:
    """Map a (possibly foreign) frame filename onto a file under ``project_root``.

    Returns ``(dotted_module, import_root)`` where ``import_root`` is the directory that must be
    on ``sys.path`` (the first ancestor that is not a package).
    """
    parts = [p for p in re.split(r"[\\/]+", filename) if p and not re.match(r"^[A-Za-z]:$", p)]
    if not parts or not parts[-1].endswith(".py"):
        return None
    root = project_root.resolve()
    found: Path | None = None
    for k in range(len(parts), 0, -1):
        cand = root.joinpath(*parts[-k:])
        if cand.is_file():
            found = cand
            break
    if found is None:
        direct = Path(filename)
        if direct.is_file():
            found = direct.resolve()
        else:
            return None
    mod_parts = [found.stem] if found.stem != "__init__" else []
    d = found.parent
    while (d / "__init__.py").exists() and d.parent != d:
        mod_parts.insert(0, d.name)
        d = d.parent
    if not mod_parts or not all(_IDENT.match(p) for p in mod_parts):
        return None
    return ".".join(mod_parts), d


def _defines_toplevel(path: Path, func: str) -> bool:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (SyntaxError, OSError, ValueError):
        return False
    return any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == func for n in tree.body)


def literal_call_args(line: str, func: str) -> tuple[list[Any], dict[str, Any]] | None:
    """Extract literal arguments of a call to ``func`` from a source line, if all are literals."""
    src = line.strip()
    candidates = [src]
    if src.startswith(("return ", "yield ", "await ")):
        candidates.append(src.split(" ", 1)[1])
    if src.endswith(":"):
        candidates.append(src[:-1] + ": pass")
    for cand in candidates:
        try:
            tree = ast.parse(cand)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else None
            if name != func:
                continue
            if isinstance(fn, ast.Attribute) and not isinstance(fn.value, ast.Name):
                continue
            try:
                args = [ast.literal_eval(a) for a in node.args if not isinstance(a, ast.Starred)]
                if len(args) != len(node.args):
                    return None
                kwargs = {}
                for kw in node.keywords:
                    if kw.arg is None:
                        return None
                    kwargs[kw.arg] = ast.literal_eval(kw.value)
            except (ValueError, SyntaxError, TypeError):
                return None
            return args, kwargs
    return None


def derive_reproduction(event: ErrorEvent, project_root: Path | None = None,
                        tool_map: dict[str, str] | None = None) -> Reproduction | None:
    """Find a way to re-trigger the failure: explicit repro block, tool map, or frame literals."""
    root = project_root or Path.cwd()
    repro = event.context.get("repro")
    if isinstance(repro, dict) and isinstance(repro.get("callable"), str) and ":" in repro["callable"]:
        args = repro.get("args", [])
        kwargs = repro.get("kwargs", {})
        if isinstance(args, list) and isinstance(kwargs, dict):
            iroot = repro.get("import_root") or (str(root.resolve()) if project_root else None)
            return Reproduction(repro["callable"], list(args), dict(kwargs), "repro-block",
                                str(Path(iroot).resolve()) if iroot else None)
    tool = event.context.get("tool")
    if tool_map and tool and tool in tool_map:
        args = event.context.get("args", {})
        iroot = str(root.resolve()) if project_root else None
        if isinstance(args, dict):
            return Reproduction(tool_map[tool], [], dict(args), "tool-map", iroot)
        if isinstance(args, list):
            return Reproduction(tool_map[tool], list(args), {}, "tool-map", iroot)
        return Reproduction(tool_map[tool], [args], {}, "tool-map", iroot)
    frames = event.frames
    project_idx = [i for i, f in enumerate(frames) if not is_library_frame(f)]
    # innermost project frame whose caller line contains a literal call to it
    for idx in reversed(project_idx):
        callee = frames[idx]
        if idx == 0 or callee.function.startswith("<"):
            continue
        caller = frames[idx - 1]
        if not caller.line:
            continue
        lit = literal_call_args(caller.line, callee.function)
        if lit is None:
            continue
        resolved = resolve_module(callee.filename, root)
        if resolved is None:
            continue
        module, import_root = resolved
        mod_file = import_root.joinpath(*module.split(".")).with_suffix(".py")
        if not mod_file.exists():
            mod_file = import_root.joinpath(*module.split("."), "__init__.py")
        if not _defines_toplevel(mod_file, callee.function):
            continue
        return Reproduction(f"{module}:{callee.function}", lit[0], lit[1], "frame-literal-args", str(import_root))
    return None


# --------------------------------------------------------------------------------------
# rendering
# --------------------------------------------------------------------------------------
def _fmt_ts(ts: float | None) -> str:
    if ts is None:
        return "unknown"
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


def _lit(value: Any) -> str:
    return pprint.pformat(value, width=88, sort_dicts=True)


def _root_expr(import_root: str | None, out_dir: Path) -> str:
    if not import_root:
        return "Path(__file__).resolve().parent"
    try:
        rel = os.path.relpath(Path(import_root).resolve(), out_dir.resolve())
    except ValueError:  # different drives on Windows
        return f"Path({str(Path(import_root).resolve())!r})"
    rel = rel.replace("\\", "/")
    return f"(Path(__file__).resolve().parent / {rel!r}).resolve()"


def _header(cluster: Cluster, event: ErrorEvent, strategy: str) -> str:
    msg = event.message.splitlines()[0] if event.message else ""
    lines = [
        "Regression test generated by Exception Engine.",
        "",
        f"Cluster:      {cluster.fingerprint}",
        f"Failure:      {event.exc_type}: {msg[:160]}",
        f"Template:     {cluster.template[:160]}",
        f"Occurrences:  {cluster.count} (first seen {_fmt_ts(cluster.first_seen)}, last seen {_fmt_ts(cluster.last_seen)})",
        f"Reproduction: {strategy}",
    ]
    if event.frames:
        f = event.frames[-1]
        lines.append(f"Raised at:    {f.filename}:{f.lineno} in {f.function}")
    text = "\n".join(lines).replace("\\", "\\\\").replace('"""', "'''")
    return '"""' + text + '\n"""'


def render_reproduction_test(cluster: Cluster, event: ErrorEvent, repro: Reproduction, out_dir: Path) -> str:
    short = event.exception.short_type
    name = f"test_regression_{cluster.fingerprint}_{re.sub(r'[^0-9a-zA-Z_]', '_', short).lower()}"
    return f'''{_header(cluster, event, repro.strategy)}
from __future__ import annotations

import asyncio
import importlib
import inspect
import sys
from pathlib import Path

import pytest

IMPORT_ROOT = {_root_expr(repro.import_root, out_dir)}
if str(IMPORT_ROOT) not in sys.path:
    sys.path.insert(0, str(IMPORT_ROOT))

FINGERPRINT = {cluster.fingerprint!r}
TARGET = {repro.target!r}
ARGS = {_lit(list(repro.args))}
KWARGS = {_lit(dict(repro.kwargs))}
EXPECTED_FAILURE = {short!r}
RECORDED_MESSAGE = {event.message[:500]!r}


def _load(target: str):
    module_name, _, attr = target.partition(":")
    obj = importlib.import_module(module_name)
    for part in attr.split("."):
        obj = getattr(obj, part)
    return obj


def _is_recorded_failure(exc: BaseException) -> bool:
    return any(cls.__name__ == EXPECTED_FAILURE for cls in type(exc).__mro__)


def {name}():
    """Calling the target with the recorded inputs must no longer raise {short}."""
    func = _load(TARGET)
    try:
        result = func(*ARGS, **KWARGS)
        if inspect.isawaitable(result):
            asyncio.run(result)
    except Exception as exc:  # noqa: BLE001
        if _is_recorded_failure(exc):
            pytest.fail(f"regression {{FINGERPRINT}} still reproduces: {{type(exc).__name__}}: {{exc}}")
        raise
'''


def render_scaffold_test(cluster: Cluster, event: ErrorEvent, out_dir: Path, reason: str) -> str:
    short = event.exception.short_type
    name = f"test_regression_{cluster.fingerprint}_{re.sub(r'[^0-9a-zA-Z_]', '_', short).lower()}"
    frames = [(f.filename, f.lineno, f.function, f.line) for f in event.frames]
    ctx = {k: v for k, v in event.context.items() if k not in ("raw",)}
    hint_lines = []
    inner = next((f for f in reversed(event.frames) if not is_library_frame(f)), None)
    if inner is not None:
        hint_lines.append(f"    # Innermost project frame: {inner.function}() in {inner.filename}:{inner.lineno}")
        if inner.line:
            hint_lines.append(f"    #   {inner.line}")
    if event.context.get("tool"):
        hint_lines.append(f"    # Failing tool call: {event.context.get('tool')}(**CAPTURED_CONTEXT['args'])")
    hint_lines.append("    # 1. Import the code under test.")
    hint_lines.append("    # 2. Recreate the inputs from CAPTURED_CONTEXT / CAPTURED_FRAMES.")
    hint_lines.append(f"    # 3. Assert the operation no longer raises {short}; then drop the xfail marker.")
    hints = "\n".join(hint_lines)
    return f'''{_header(cluster, event, "scaffold (" + reason + ")")}
from __future__ import annotations

import pytest

FINGERPRINT = {cluster.fingerprint!r}
EXPECTED_FAILURE = {event.exc_type!r}
RECORDED_MESSAGE = {event.message[:2000]!r}
CAPTURED_FRAMES = {_lit(frames)}
CAPTURED_CONTEXT = {_lit(ctx)}
CAPTURED_CHAIN = {_lit([(c.exc_type, c.message[:500]) for c in event.chain])}
RAW = {event.raw[:4000]!r}


@pytest.mark.xfail(reason={"no automatic reproduction: " + reason!r}, strict=False)
def {name}():
    """Scaffold: fill in a reproduction for {short}, then remove the xfail marker."""
{hints}
    raise NotImplementedError("reproduce cluster " + FINGERPRINT + ": " + EXPECTED_FAILURE)
'''


def generate_test(cluster: Cluster, out_dir: str | Path, project_root: str | Path | None = None,
                  tool_map: dict[str, str] | None = None) -> GeneratedTest:
    """Write ``test_regression_<fingerprint>.py`` for a cluster and return its description."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    if not cluster.examples:
        raise ValueError(f"cluster {cluster.fingerprint} has no example occurrences")
    root = Path(project_root) if project_root else None
    repro = None
    chosen = cluster.examples[0]
    for ev in cluster.examples:
        repro = derive_reproduction(ev, root, tool_map)
        if repro is not None:
            chosen = ev
            break
    if repro is not None:
        src = render_reproduction_test(cluster, chosen, repro, out)
        reproducible, strategy, target = True, repro.strategy, repro.target
    else:
        if chosen.context.get("tool"):
            reason = f"tool {chosen.context['tool']!s} has no --tool-map entry"
        elif chosen.frames:
            reason = "no literal call arguments found in the frames"
        else:
            reason = "no frames or recorded inputs"
        src = render_scaffold_test(cluster, chosen, out, reason)
        reproducible, strategy, target = False, "scaffold", None
    path = out / f"test_regression_{cluster.fingerprint}.py"
    compile(src, str(path), "exec")  # generated tests must always be valid Python
    path.write_text(src, encoding="utf-8")
    return GeneratedTest(cluster.fingerprint, path, reproducible, strategy, target)


def parse_tool_map(items: list[str] | None) -> dict[str, str]:
    """Parse ``tool=module:function`` pairs."""
    out: dict[str, str] = {}
    for item in items or []:
        tool, sep, target = item.partition("=")
        if not sep or ":" not in target:
            raise ValueError(f"bad --tool-map entry {item!r}; expected tool=module:function")
        out[tool.strip()] = target.strip()
    return out
