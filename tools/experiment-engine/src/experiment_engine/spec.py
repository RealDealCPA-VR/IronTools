"""Experiment definitions: dataclasses, JSON/TOML loading, case materialisation and validation."""
from __future__ import annotations

import hashlib
import importlib
import json
import math
import os
import shlex
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

BUILTIN_METRICS: dict[str, str] = {
    "correctness": "max",
    "wall_time": "min",
    "cpu_time": "min",
    "peak_memory": "min",
    "output_size": "min",
}
COMPARE_MODES = ("exact", "text", "json", "float", "unordered", "none")
CALL_MODES = ("single", "args", "kwargs")
INPUT_MODES = ("stdin", "arg", "file", "none")
OUTPUT_MODES = ("stdout", "file")
PARSE_MODES = ("text", "json", "lines")
EXEC_MODES = ("process", "thread", "serial")
SELECT_MODES = ("lexicographic", "weighted")
_MISSING = object()


class SpecError(ValueError):
    """Raised for invalid experiment definitions."""


def _split_cmd(cmd: str) -> list[str]:
    if os.name == "nt":
        out: list[str] = []
        for tok in shlex.split(cmd, posix=False):
            if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ("'", '"'):
                inner = tok[1:-1]
                if tok[0] == '"':
                    inner = inner.replace('\\"', '"')
                out.append(inner)
            else:
                out.append(tok)
        return out
    return shlex.split(cmd, posix=True)


def _as_int(value: Any, what: str) -> int:
    if isinstance(value, bool):
        raise SpecError(f"{what} must be an integer, got {value!r}")
    try:
        return int(value)
    except (TypeError, ValueError):
        raise SpecError(f"{what} must be an integer, got {value!r}") from None


def _as_float(value: Any, what: str) -> float:
    if isinstance(value, bool):
        raise SpecError(f"{what} must be a number, got {value!r}")
    try:
        f = float(value)
    except (TypeError, ValueError):
        raise SpecError(f"{what} must be a number, got {value!r}") from None
    if not math.isfinite(f):
        raise SpecError(f"{what} must be a finite number, got {value!r}")
    return f


@dataclass
class CandidateSpec:
    name: str
    kind: str  # "python" | "command"
    target: str | None = None  # module:function for python candidates
    command: list[str] = field(default_factory=list)
    paths: list[str] = field(default_factory=list)
    call: str = "single"
    input: str = "stdin"
    output: str = "stdout"
    parse: str = "text"
    env: dict[str, str] = field(default_factory=dict)
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_any(cls, data: dict[str, Any], base_dir: Path) -> "CandidateSpec":
        if "name" not in data:
            raise SpecError(f"candidate without a name: {data}")
        paths = data.get("paths") or ([data["path"]] if data.get("path") else [])
        resolved = [str((base_dir / p).resolve()) for p in paths]
        if "callable" in data and "command" in data:
            raise SpecError(f"candidate {data['name']!r}: give either 'callable' or 'command', not both")
        if "callable" in data:
            return cls(name=str(data["name"]), kind="python", target=str(data["callable"]), paths=resolved or [str(base_dir)],
                       call=data.get("call", "single"), description=data.get("description", ""))
        if "command" in data:
            cmd = data["command"]
            if isinstance(cmd, str):
                cmd = _split_cmd(cmd)
            elif not isinstance(cmd, list):
                raise SpecError(f"candidate {data['name']!r}: command must be an argv list or string")
            return cls(name=str(data["name"]), kind="command", command=[str(c) for c in cmd],
                       paths=resolved or [str(base_dir)], input=data.get("input", "stdin"),
                       output=data.get("output", "stdout"), parse=data.get("parse", data.get("format", "text")),
                       env={str(k): str(v) for k, v in data.get("env", {}).items()},
                       description=data.get("description", ""))
        raise SpecError(f"candidate {data['name']!r} needs 'callable' (module:function) or 'command' (argv list)")


@dataclass
class Case:
    id: str
    input: Any
    expected: Any = None
    has_expected: bool = False
    tags: list[str] = field(default_factory=list)

    @property
    def input_hash(self) -> str:
        return hash_value(self.input)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"id": self.id, "input": self.input}
        if self.has_expected:
            d["expected"] = self.expected
        if self.tags:
            d["tags"] = self.tags
        return d


@dataclass
class BenchmarkSpec:
    cases: list[Case] = field(default_factory=list)
    cases_file: str | None = None
    generator: str | None = None
    generator_args: dict[str, Any] = field(default_factory=dict)
    paths: list[str] = field(default_factory=list)
    compare: dict[str, Any] = field(default_factory=lambda: {"mode": "exact"})
    checker: str | None = None


@dataclass
class MetricSpec:
    name: str
    goal: str = "min"
    function: str | None = None  # custom metric module:function(input, output, expected) -> float
    paths: list[str] = field(default_factory=list)

    @property
    def builtin(self) -> bool:
        return self.function is None


@dataclass
class Objective:
    metric: str
    goal: str = "min"
    weight: float = 1.0


@dataclass
class SelectionSpec:
    correctness_threshold: float = 1.0
    mode: str = "lexicographic"
    objectives: list[Objective] = field(default_factory=lambda: [Objective("wall_time", "min", 1.0)])
    alpha: float = 0.05
    min_effect: float = 0.147  # |Cliff's delta| below this is "negligible"


@dataclass
class TournamentSpec:
    enabled: bool = False
    rounds: int = 3
    keep: float = 0.5
    min_survivors: int = 2


@dataclass
class ExecutionSpec:
    mode: str = "process"
    workers: int = 0  # 0 = auto
    measure_memory: bool = True
    keep_workdirs: bool = False
    grace: float = 10.0  # extra seconds per unit before the parent kills a worker


@dataclass
class Experiment:
    name: str
    candidates: list[CandidateSpec]
    benchmark: BenchmarkSpec
    metrics: list[MetricSpec] = field(default_factory=list)
    trials: int = 5
    warmup: int = 1
    timeout: float = 30.0
    seed: int = 0
    description: str = ""
    execution: ExecutionSpec = field(default_factory=ExecutionSpec)
    selection: SelectionSpec = field(default_factory=SelectionSpec)
    tournament: TournamentSpec = field(default_factory=TournamentSpec)
    base_dir: str = "."
    source: str | None = None

    def metric(self, name: str) -> MetricSpec | None:
        return next((m for m in self.metrics if m.name == name), None)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["benchmark"]["cases"] = [c.to_dict() for c in self.benchmark.cases]
        return d


# --------------------------------------------------------------------------- helpers


def hash_value(value: Any) -> str:
    """Canonical SHA-256 of a JSON-able value (dict keys sorted)."""
    blob = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=repr)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def load_callable(target: str, paths: list[str] | None = None) -> Callable[..., Any]:
    """Import ``module:function`` (dotted attribute paths allowed) with *paths* on sys.path."""
    if ":" not in target:
        raise SpecError(f"{target!r} must look like module:function")
    mod_name, attr = target.split(":", 1)
    for p in reversed(paths or []):
        if p not in sys.path:
            sys.path.insert(0, p)
    module = importlib.import_module(mod_name)
    obj: Any = module
    for part in attr.split("."):
        obj = getattr(obj, part)
    if not callable(obj):
        raise SpecError(f"{target} is not callable")
    return obj


def _resolve_paths(data: dict[str, Any], base_dir: Path) -> list[str]:
    paths = data.get("paths") or ([data["path"]] if data.get("path") else [])
    return [str((base_dir / p).resolve()) for p in paths] or [str(base_dir.resolve())]


def _case_from(data: Any, idx: int) -> Case:
    if not isinstance(data, dict) or "input" not in data:
        raise SpecError(f"case #{idx} must be an object with an 'input' field")
    has = "expected" in data
    return Case(id=str(data.get("id", f"case-{idx:03d}")), input=data["input"], expected=data.get("expected"),
                has_expected=has, tags=list(data.get("tags", [])))


# --------------------------------------------------------------------------- loading


def parse_experiment(data: dict[str, Any], base_dir: str | Path = ".", source: str | None = None) -> Experiment:
    base = Path(base_dir).resolve()
    if not isinstance(data, dict):
        raise SpecError("experiment must be a JSON/TOML object")
    raw_cands = data.get("candidates", [])
    if not isinstance(raw_cands, list):
        raise SpecError("candidates must be a list")
    cands = [CandidateSpec.from_any(c, base) for c in raw_cands]
    b = data.get("benchmark", {})
    if isinstance(b, list):
        b = {"cases": b}
    if not isinstance(b, dict):
        raise SpecError("benchmark must be an object or list of cases")
    compare = b.get("compare", "exact")
    if isinstance(compare, str):
        compare = {"mode": compare}
    bench = BenchmarkSpec(
        cases=[_case_from(c, i) for i, c in enumerate(b.get("cases", []))],
        cases_file=str((base / b["cases_file"]).resolve()) if b.get("cases_file") else None,
        generator=b.get("generator"), generator_args=dict(b.get("generator_args", {})),
        paths=_resolve_paths(b, base), compare=dict(compare), checker=b.get("checker"))
    metrics: list[MetricSpec] = []
    raw_metrics = data.get("metrics", ["correctness", "wall_time", "cpu_time", "peak_memory", "output_size"])
    if not isinstance(raw_metrics, list):
        raise SpecError("metrics must be a list")
    for m in raw_metrics:
        if isinstance(m, str):
            metrics.append(MetricSpec(m, BUILTIN_METRICS.get(m, "min")))
        elif isinstance(m, dict):
            metrics.append(MetricSpec(str(m.get("name")), m.get("goal", BUILTIN_METRICS.get(str(m.get("name")), "min")),
                                      m.get("function"), _resolve_paths(m, base) if m.get("function") else []))
        else:
            raise SpecError(f"metric entry must be a string or object, got {type(m).__name__}")
    if not any(m.name == "correctness" for m in metrics):
        metrics.insert(0, MetricSpec("correctness", "max"))
    sel_d = data.get("selection", {})
    if not isinstance(sel_d, dict):
        raise SpecError("selection must be an object")
    objectives = []
    for o in sel_d.get("objectives", [{"metric": "wall_time"}]):
        if isinstance(o, str):
            o = {"metric": o}
        if not isinstance(o, dict):
            raise SpecError("selection objective must be a string or object")
        metric = str(o.get("metric"))
        default_goal = BUILTIN_METRICS.get(metric) or next((m.goal for m in metrics if m.name == metric), "min")
        objectives.append(Objective(metric, o.get("goal", default_goal), _as_float(o.get("weight", 1.0), "objective.weight")))
    sel = SelectionSpec(correctness_threshold=_as_float(sel_d.get("correctness_threshold", 1.0), "selection.correctness_threshold"),
                        mode=sel_d.get("mode", "lexicographic"), objectives=objectives,
                        alpha=_as_float(sel_d.get("alpha", 0.05), "selection.alpha"),
                        min_effect=_as_float(sel_d.get("min_effect", 0.147), "selection.min_effect"))
    t = data.get("tournament", {})
    if not isinstance(t, dict):
        raise SpecError("tournament must be an object")
    tour = TournamentSpec(enabled=bool(t.get("enabled", False)), rounds=_as_int(t.get("rounds", 3), "tournament.rounds"),
                          keep=_as_float(t.get("keep", 0.5), "tournament.keep"),
                          min_survivors=_as_int(t.get("min_survivors", 2), "tournament.min_survivors"))
    e = data.get("execution", {})
    if not isinstance(e, dict):
        raise SpecError("execution must be an object")
    exe = ExecutionSpec(mode=e.get("mode", "process"), workers=_as_int(e.get("workers", 0), "execution.workers"),
                        measure_memory=bool(e.get("measure_memory", True)), keep_workdirs=bool(e.get("keep_workdirs", False)),
                        grace=_as_float(e.get("grace", 10.0), "execution.grace"))
    return Experiment(name=str(data.get("name", "experiment")), candidates=cands, benchmark=bench, metrics=metrics,
                      trials=_as_int(data.get("trials", 5), "trials"), warmup=_as_int(data.get("warmup", 1), "warmup"),
                      timeout=_as_float(data.get("timeout", 30.0), "timeout"), seed=_as_int(data.get("seed", 0), "seed"),
                      description=str(data.get("description", "")), execution=exe, selection=sel, tournament=tour,
                      base_dir=str(base), source=source)


def load_experiment(path: str | Path) -> Experiment:
    """Load an experiment from ``.json`` or ``.toml`` (TOML needs Python 3.11+ ``tomllib``)."""
    path = Path(path)
    if not path.exists():
        raise SpecError(f"experiment file not found: {path}")
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".toml":
        try:
            import tomllib  # type: ignore[import-not-found]
        except ModuleNotFoundError as exc:  # pragma: no cover - Python 3.10
            raise SpecError("TOML experiments need Python 3.11+ (tomllib); use JSON instead") from exc
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            raise SpecError(f"{path}: invalid TOML: {exc}") from exc
    else:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise SpecError(f"{path}: invalid JSON: {exc}") from exc
    return parse_experiment(data, path.parent, str(path))


def materialize_cases(exp: Experiment) -> list[Case]:
    """Inline cases + cases_file (JSONL or JSON list) + generator(seed, **args) output."""
    cases = list(exp.benchmark.cases)
    if exp.benchmark.cases_file:
        p = Path(exp.benchmark.cases_file)
        if not p.exists():
            raise SpecError(f"cases_file not found: {p}")
        text = p.read_text(encoding="utf-8-sig")
        if text.lstrip().startswith("["):
            try:
                rows = json.loads(text)
            except json.JSONDecodeError as exc:
                raise SpecError(f"{p.name}: invalid JSON ({exc.msg})") from exc
        else:
            rows = []
            for lineno, ln in enumerate(text.splitlines(), 1):
                if ln.strip() and not ln.lstrip().startswith("#"):
                    try:
                        rows.append(json.loads(ln))
                    except json.JSONDecodeError as exc:
                        raise SpecError(f"{p.name}:{lineno}: invalid JSON ({exc.msg})") from exc
        cases += [_case_from(r, len(cases) + i) for i, r in enumerate(rows)]
    if exp.benchmark.generator:
        gen = load_callable(exp.benchmark.generator, exp.benchmark.paths)
        rows = list(gen(exp.seed, **exp.benchmark.generator_args))
        cases += [_case_from(r, len(cases) + i) for i, r in enumerate(rows)]
    seen: set[str] = set()
    for c in cases:
        if c.id in seen:
            raise SpecError(f"duplicate case id {c.id!r}")
        seen.add(c.id)
    return cases


def validate(exp: Experiment, *, deep: bool = False) -> list[str]:
    """Return a list of problems (empty = valid). ``deep`` imports callables and builds cases."""
    errors: list[str] = []
    if not exp.candidates:
        errors.append("no candidates defined")
    names = [c.name for c in exp.candidates]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        errors.append(f"duplicate candidate names: {', '.join(dupes)}")
    for c in exp.candidates:
        where = f"candidate {c.name!r}"
        if c.kind == "python":
            if not c.target or ":" not in c.target:
                errors.append(f"{where}: callable must look like module:function")
            if c.call not in CALL_MODES:
                errors.append(f"{where}: call must be one of {CALL_MODES}")
        elif c.kind == "command":
            if not c.command:
                errors.append(f"{where}: empty command")
            if c.input not in INPUT_MODES:
                errors.append(f"{where}: input must be one of {INPUT_MODES}")
            if c.output not in OUTPUT_MODES:
                errors.append(f"{where}: output must be one of {OUTPUT_MODES}")
            if c.parse not in PARSE_MODES:
                errors.append(f"{where}: parse must be one of {PARSE_MODES}")
            if c.output == "file" and not any("{output_file}" in a for a in c.command):
                errors.append(f"{where}: output=file needs an {{output_file}} placeholder in the command")
        else:
            errors.append(f"{where}: unknown kind {c.kind!r}")
        for p in c.paths:
            if not Path(p).exists():
                errors.append(f"{where}: path does not exist: {p}")
    b = exp.benchmark
    if not b.cases and not b.cases_file and not b.generator:
        errors.append("benchmark has no cases, cases_file or generator")
    if b.cases_file and not Path(b.cases_file).exists():
        errors.append(f"cases_file not found: {b.cases_file}")
    if b.compare.get("mode", "exact") not in COMPARE_MODES:
        errors.append(f"compare mode must be one of {COMPARE_MODES}")
    metric_names = {m.name for m in exp.metrics}
    for m in exp.metrics:
        if m.builtin and m.name not in BUILTIN_METRICS:
            errors.append(f"unknown metric {m.name!r}; custom metrics need a 'function'")
        if m.goal not in ("min", "max"):
            errors.append(f"metric {m.name!r}: goal must be min or max")
    sel = exp.selection
    if sel.mode not in SELECT_MODES:
        errors.append(f"selection mode must be one of {SELECT_MODES}")
    if not 0.0 <= sel.correctness_threshold <= 1.0:
        errors.append("correctness_threshold must be within [0, 1]")
    if not 0.0 < sel.alpha < 1.0:
        errors.append("alpha must be within (0, 1)")
    if not 0.0 <= sel.min_effect <= 1.0:
        errors.append("min_effect must be within [0, 1]")
    if not sel.objectives:
        errors.append("selection needs at least one objective")
    for o in sel.objectives:
        if o.metric not in metric_names:
            errors.append(f"objective metric {o.metric!r} is not in metrics")
        if o.goal not in ("min", "max"):
            errors.append(f"objective {o.metric!r}: goal must be min or max")
        if o.weight < 0:
            errors.append(f"objective {o.metric!r}: weight must be >= 0")
    if exp.trials < 1:
        errors.append("trials must be >= 1")
    if exp.warmup < 0:
        errors.append("warmup must be >= 0")
    if exp.timeout <= 0:
        errors.append("timeout must be > 0")
    if exp.execution.mode not in EXEC_MODES:
        errors.append(f"execution mode must be one of {EXEC_MODES}")
    if exp.execution.workers < 0:
        errors.append("execution.workers must be >= 0")
    if exp.execution.grace < 0:
        errors.append("execution.grace must be >= 0")
    if exp.tournament.enabled and not (0 < exp.tournament.keep < 1):
        errors.append("tournament.keep must be within (0, 1)")
    if exp.tournament.enabled and exp.tournament.rounds < 1:
        errors.append("tournament.rounds must be >= 1")
    if exp.tournament.enabled and exp.tournament.min_survivors < 1:
        errors.append("tournament.min_survivors must be >= 1")
    if deep and not errors:
        for c in exp.candidates:
            if c.kind == "python":
                try:
                    load_callable(c.target or "", c.paths)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"candidate {c.name!r}: cannot import {c.target}: {type(exc).__name__}: {exc}")
        for target, paths in [(b.checker, b.paths)] + [(m.function, m.paths) for m in exp.metrics if m.function]:
            if target:
                try:
                    load_callable(target, paths)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"cannot import {target}: {type(exc).__name__}: {exc}")
        try:
            if not materialize_cases(exp):
                errors.append("benchmark produced no cases")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"cannot build cases: {type(exc).__name__}: {exc}")
    return errors
