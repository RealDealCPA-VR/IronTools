"""The generalized program model (serialised into ``skill.json``)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Union


@dataclass
class Parameter:
    name: str
    schema: dict[str, Any]
    required: bool = True
    default: Any = None
    origin: str = "input"  # input | promoted | condition
    examples: list[Any] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Parameter":
        return cls(**d)


@dataclass
class StepSpec:
    var: str
    tool: str
    args: dict[str, Any]  # arg name -> expression
    kind: str = "tool"  # tool | llm
    model: str | None = None
    optional: bool = False
    condition: dict[str, Any] | None = None
    presence: list[int] = field(default_factory=list)
    note: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["type"] = "step"
        return d


@dataclass
class LoopSpec:
    var: str
    over: dict[str, Any]
    body: list[StepSpec]
    optional: bool = False
    condition: dict[str, Any] | None = None
    presence: list[int] = field(default_factory=list)
    iterations: list[int] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": "loop",
            "var": self.var,
            "over": self.over,
            "body": [b.to_dict() for b in self.body],
            "optional": self.optional,
            "condition": self.condition,
            "presence": self.presence,
            "iterations": self.iterations,
        }


Spec = Union[StepSpec, LoopSpec]


def spec_from_dict(d: dict[str, Any]) -> Spec:
    if d.get("type") == "loop":
        return LoopSpec(d["var"], d["over"], [spec_from_dict(b) for b in d["body"]],  # type: ignore[misc]
                        d.get("optional", False), d.get("condition"), d.get("presence", []),
                        d.get("iterations", []))
    d = {k: v for k, v in d.items() if k != "type"}
    return StepSpec(**d)


@dataclass
class Program:
    name: str
    description: str
    goal: str
    parameters: list[Parameter]
    steps: list[Spec]
    returns: dict[str, Any] | None = None
    returns_complete: bool = True
    source_traces: list[str] = field(default_factory=list)
    version: str = "0.0.0"
    warnings: list[str] = field(default_factory=list)
    quality: dict[str, Any] = field(default_factory=dict)

    # ------------------------------------------------------------- helpers
    def walk(self):
        """Yield every StepSpec (loop bodies included) with its enclosing loop (or None)."""
        for s in self.steps:
            if isinstance(s, LoopSpec):
                for b in s.body:
                    yield b, s
            else:
                yield s, None

    @property
    def tools(self) -> list[str]:
        seen: list[str] = []
        for st, _ in self.walk():
            if st.tool not in seen:
                seen.append(st.tool)
        return seen

    def param(self, name: str) -> Parameter | None:
        return next((p for p in self.parameters if p.name == name), None)

    def json_schema(self) -> dict[str, Any]:
        props = {}
        for p in self.parameters:
            sch = dict(p.schema)
            if not p.required and p.default is not None:
                sch["default"] = p.default
            props[p.name] = sch
        return {
            "type": "object",
            "properties": props,
            "required": [p.name for p in self.parameters if p.required],
            "additionalProperties": True,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "goal": self.goal,
            "parameters": self.json_schema(),
            "parameter_details": [p.to_dict() for p in self.parameters],
            "tools": self.tools,
            "program": {"steps": [s.to_dict() for s in self.steps]},
            "returns": self.returns,
            "returns_complete": self.returns_complete,
            "source_traces": self.source_traces,
            "warnings": self.warnings,
            "quality": self.quality,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Program":
        return cls(
            name=d["name"],
            description=d.get("description", ""),
            goal=d.get("goal", ""),
            parameters=[Parameter.from_dict(p) for p in d.get("parameter_details", [])],
            steps=[spec_from_dict(s) for s in d.get("program", {}).get("steps", [])],
            returns=d.get("returns"),
            returns_complete=d.get("returns_complete", True),
            source_traces=list(d.get("source_traces", [])),
            version=d.get("version", "0.0.0"),
            warnings=list(d.get("warnings", [])),
            quality=dict(d.get("quality", {})),
        )
