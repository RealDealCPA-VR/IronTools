"""Compiled model: parameters, steps, procedures, tool specs and bundles."""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

from .risk import max_level

BUNDLE_FORMAT = "knowledge-compiler/bundle"
BUNDLE_VERSION = 1


def _from_dict(cls, data: dict) -> Any:
    names = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in data.items() if k in names})


def stable_hash(obj: Any) -> str:
    blob = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


_VOLATILE = {"line", "source", "hash", "source_line"}


def _semantic(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _semantic(v) for k, v in obj.items() if k not in _VOLATILE}
    if isinstance(obj, list):
        return [_semantic(v) for v in obj]
    return obj


@dataclass
class Parameter:
    name: str
    type: str = "string"
    format: str | None = None
    description: str = ""
    default: Any = None
    required: bool = True
    enum: list[Any] | None = None
    secret: bool = False
    placeholders: list[str] = field(default_factory=list)
    location: str | None = None  # http: path | query | body | header ; cli: option | positional
    documented: bool = False

    def to_schema(self) -> dict[str, Any]:
        t = self.type
        schema: dict[str, Any] = {"type": t if t in ("string", "integer", "number", "boolean", "array", "object") else "string"}
        if t == "array":
            schema["items"] = {"type": "string"}
        if self.format and self.format != "path":
            schema["format"] = self.format
        desc = self.description or self.name.replace("_", " ")
        if self.format == "path":
            desc += " (file system path)"
        if self.secret:
            desc += " (secret)"
        schema["description"] = desc.strip()
        if self.default is not None:
            schema["default"] = self.default
        if self.enum:
            schema["enum"] = list(self.enum)
        return schema

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Parameter":
        return _from_dict(cls, d)


@dataclass
class Expectation:
    kind: str  # contains | regex | lines | exit_code | manual
    value: Any
    source_line: int = 0

    def describe(self) -> str:
        if self.kind == "exit_code":
            return f"exit code {self.value}"
        if self.kind == "lines":
            return "output contains lines " + " / ".join(repr(v) for v in self.value)
        if self.kind == "manual":
            return f"manual check: {self.value}"
        return f"output {self.kind} {self.value!r}"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Expectation":
        return _from_dict(cls, d)


@dataclass
class Command:
    kind: str  # shell | python | write_file
    code: str
    lang: str = ""
    line: int = 0
    path: str | None = None  # write_file target
    expect: list[Expectation] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Command":
        c = _from_dict(cls, d)
        c.expect = [Expectation.from_dict(e) for e in d.get("expect", [])]
        return c


@dataclass
class Step:
    index: int
    text: str
    commands: list[Command] = field(default_factory=list)
    expectations: list[Expectation] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    captures: str | None = None
    risk: str = "none"
    risk_findings: list[dict] = field(default_factory=list)
    line: int = 0

    @property
    def manual(self) -> bool:
        return not self.commands

    def all_expectations(self) -> list[Expectation]:
        out = list(self.expectations)
        for c in self.commands:
            out.extend(c.expect)
        return out

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Step":
        s = _from_dict(cls, d)
        s.commands = [Command.from_dict(c) for c in d.get("commands", [])]
        s.expectations = [Expectation.from_dict(e) for e in d.get("expectations", [])]
        return s


@dataclass
class Precondition:
    text: str
    kind: str = "text"  # text | command
    command: str | None = None
    line: int = 0

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Precondition":
        return _from_dict(cls, d)


@dataclass
class Procedure:
    id: str
    title: str
    description: str = ""
    source: str = ""
    line: int = 0
    section_path: list[str] = field(default_factory=list)
    parameters: list[Parameter] = field(default_factory=list)
    preconditions: list[Precondition] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)
    variables: list[str] = field(default_factory=list)  # produced internally (captures/assignments)
    risk: str = "none"
    confidence: float = 1.0
    hash: str = ""

    def param(self, name: str) -> Parameter | None:
        for p in self.parameters:
            if p.name == name:
                return p
        return None

    def recompute(self) -> None:
        self.risk = max_level([s.risk for s in self.steps] + ["none"])
        self.hash = stable_hash(_semantic(self.to_dict()))

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Procedure":
        p = _from_dict(cls, d)
        p.parameters = [Parameter.from_dict(x) for x in d.get("parameters", [])]
        p.preconditions = [Precondition.from_dict(x) for x in d.get("preconditions", [])]
        p.steps = [Step.from_dict(x) for x in d.get("steps", [])]
        return p


@dataclass
class ToolSpec:
    name: str
    description: str
    kind: str  # procedure | http | cli
    parameters: list[Parameter] = field(default_factory=list)
    source: str = ""
    line: int = 0
    risk: str = "none"
    procedure_id: str | None = None
    http: dict[str, Any] | None = None
    cli: dict[str, Any] | None = None
    hash: str = ""

    def input_schema(self) -> dict[str, Any]:
        props = {p.name: p.to_schema() for p in self.parameters}
        required = [p.name for p in self.parameters if p.required and p.default is None]
        schema: dict[str, Any] = {"type": "object", "properties": props, "additionalProperties": False}
        if required:
            schema["required"] = required
        return schema

    def recompute(self) -> None:
        self.hash = stable_hash(_semantic(self.to_dict()))

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "ToolSpec":
        t = _from_dict(cls, d)
        t.parameters = [Parameter.from_dict(x) for x in d.get("parameters", [])]
        return t


@dataclass
class Bundle:
    sources: list[dict[str, Any]] = field(default_factory=list)
    procedures: list[Procedure] = field(default_factory=list)
    tools: list[ToolSpec] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def procedure(self, ident: str) -> Procedure:
        for p in self.procedures:
            if p.id == ident:
                return p
        lowered = ident.lower()
        matches = [p for p in self.procedures if p.title.lower() == lowered or p.id.startswith(lowered)]
        if len(matches) == 1:
            return matches[0]
        raise KeyError(f"no procedure {ident!r}; available: {', '.join(p.id for p in self.procedures) or '(none)'}")

    def tool(self, name: str) -> ToolSpec:
        for t in self.tools:
            if t.name == name:
                return t
        raise KeyError(f"no tool {name!r}; available: {', '.join(t.name for t in self.tools) or '(none)'}")

    def to_dict(self) -> dict:
        return {
            "format": BUNDLE_FORMAT,
            "version": BUNDLE_VERSION,
            "sources": self.sources,
            "procedures": [p.to_dict() for p in self.procedures],
            "tools": [t.to_dict() for t in self.tools],
            "notes": self.notes,
        }

    def to_json(self, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False, default=str)

    def save(self, path: str | Path) -> None:
        Path(path).write_text(self.to_json(), encoding="utf-8")

    @classmethod
    def from_dict(cls, d: dict) -> "Bundle":
        if d.get("format") != BUNDLE_FORMAT:
            raise ValueError("not a knowledge-compiler bundle")
        return cls(
            sources=list(d.get("sources", [])),
            procedures=[Procedure.from_dict(p) for p in d.get("procedures", [])],
            tools=[ToolSpec.from_dict(t) for t in d.get("tools", [])],
            notes=list(d.get("notes", [])),
        )

    @classmethod
    def load(cls, path: str | Path) -> "Bundle":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    @staticmethod
    def is_bundle_file(path: str | Path) -> bool:
        p = Path(path)
        if p.suffix.lower() != ".json" or not p.is_file():
            return False
        try:
            head = p.read_text(encoding="utf-8")[:400]
        except OSError:
            return False
        return BUNDLE_FORMAT in head
