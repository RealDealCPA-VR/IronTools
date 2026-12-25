"""The unified UI model: :class:`Element`, :class:`Bounds` and :class:`UITree`."""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

SCHEMA = "irontools.gui-mapper/tree"
VERSION = 1

#: State keys every adapter tries to fill (others may appear, e.g. ``level``, ``multiline``).
STANDARD_STATES = (
    "enabled", "focused", "focusable", "checked", "selected", "expanded", "pressed",
    "offscreen", "readonly", "required", "invalid", "multiselectable", "modal",
)


@dataclass(frozen=True)
class Bounds:
    x: float
    y: float
    width: float
    height: float

    @property
    def center(self) -> tuple[float, float]:
        return (self.x + self.width / 2, self.y + self.height / 2)

    @property
    def empty(self) -> bool:
        return self.width <= 0 or self.height <= 0

    def contains(self, other: "Bounds") -> bool:
        return (self.x <= other.x and self.y <= other.y
                and other.x + other.width <= self.x + self.width and other.y + other.height <= self.y + self.height)

    def to_dict(self) -> dict[str, float]:
        return {"x": _num(self.x), "y": _num(self.y), "width": _num(self.width), "height": _num(self.height)}

    @classmethod
    def parse(cls, value: Any) -> "Bounds | None":
        """Accept ``{x,y,width,height}``, ``{left,top,right,bottom}``, ``[x,y,w,h]`` or ``"x,y,w,h"``."""
        if value is None or value == "" or value == []:
            return None
        try:
            if isinstance(value, Bounds):
                return value
            if isinstance(value, str):
                value = [float(p) for p in value.replace(";", ",").split(",")]
            if isinstance(value, (list, tuple)) and len(value) == 4:
                nums = tuple(float(v) for v in value)
                return cls(*nums) if all(math.isfinite(n) for n in nums) else None
            if isinstance(value, dict):
                low = {k.lower(): v for k, v in value.items()}
                if "width" in low or "w" in low:
                    nums = (float(low.get("x", low.get("left", 0))), float(low.get("y", low.get("top", 0))),
                            float(low.get("width", low.get("w", 0))), float(low.get("height", low.get("h", 0))))
                    return cls(*nums) if all(math.isfinite(n) for n in nums) else None
                if "right" in low:
                    left, top = float(low["left"]), float(low["top"])
                    nums = (left, top, float(low["right"]) - left, float(low["bottom"]) - top)
                    return cls(*nums) if all(math.isfinite(n) for n in nums) else None
        except (TypeError, ValueError, KeyError):
            return None
        return None


def _num(v: float) -> float | int:
    return int(v) if float(v).is_integer() else v


@dataclass
class Element:
    role: str
    name: str = ""
    automation_id: str = ""
    class_name: str = ""
    value: str | None = None
    bounds: Bounds | None = None
    states: dict[str, Any] = field(default_factory=dict)
    actions: list[str] = field(default_factory=list)
    children: list["Element"] = field(default_factory=list)
    source_role: str = ""
    attrs: dict[str, Any] = field(default_factory=dict)
    description: str = ""

    # ------------------------------------------------------------------ traversal

    def walk(self, path: tuple[int, ...] = ()) -> Iterator[tuple[tuple[int, ...], "Element"]]:
        """Depth-first pre-order traversal yielding ``(index_path, element)``."""
        yield path, self
        for i, child in enumerate(self.children):
            yield from child.walk(path + (i,))

    def iter(self) -> Iterator["Element"]:
        for _, el in self.walk():
            yield el

    def find_all(self, pred: Callable[["Element"], bool]) -> list["Element"]:
        return [el for el in self.iter() if pred(el)]

    def find(self, role: str | None = None, name: str | None = None) -> "Element | None":
        for el in self.iter():
            if (role is None or el.role == role) and (name is None or el.name == name):
                return el
        return None

    @property
    def enabled(self) -> bool:
        return bool(self.states.get("enabled", True))

    @property
    def visible(self) -> bool:
        return not self.states.get("offscreen", False)

    def text(self) -> str:
        """All names in this subtree, joined (useful for matching)."""
        return " ".join(el.name for el in self.iter() if el.name).strip()

    # ------------------------------------------------------------------ serialisation

    def to_dict(self, compact: bool = True) -> dict[str, Any]:
        d: dict[str, Any] = {"role": self.role}
        for key in ("name", "automation_id", "class_name", "description", "source_role"):
            v = getattr(self, key)
            if v or not compact:
                d[key] = v
        if self.value is not None or not compact:
            d["value"] = self.value
        if self.bounds is not None:
            d["bounds"] = self.bounds.to_dict()
        elif not compact:
            d["bounds"] = None
        if self.states or not compact:
            d["states"] = dict(sorted(self.states.items()))
        if self.actions or not compact:
            d["actions"] = list(self.actions)
        if self.attrs or not compact:
            d["attrs"] = dict(sorted(self.attrs.items()))
        if self.children or not compact:
            d["children"] = [c.to_dict(compact) for c in self.children]
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Element":
        if not isinstance(d, dict):
            raise ValueError("element must be a JSON object")
        raw_states = d.get("states")
        raw_attrs = d.get("attrs")
        raw_actions = d.get("actions")
        raw_children = d.get("children")
        return cls(
            role=str(d.get("role") or "unknown"),
            name=str(d.get("name") or ""),
            automation_id=str(d.get("automation_id") or ""),
            class_name=str(d.get("class_name") or ""),
            value=None if d.get("value") is None else str(d["value"]),
            bounds=Bounds.parse(d.get("bounds")),
            states=dict(raw_states) if isinstance(raw_states, dict) else {},
            actions=[str(a) for a in raw_actions] if isinstance(raw_actions, (list, tuple)) else [],
            children=[cls.from_dict(c) for c in raw_children if isinstance(c, dict)] if isinstance(raw_children, list) else [],
            source_role=str(d.get("source_role") or ""),
            attrs=dict(raw_attrs) if isinstance(raw_attrs, dict) else {},
            description=str(d.get("description") or ""),
        )

    def label(self) -> str:
        """Short one-line description: ``button "Save" #save``."""
        out = self.role
        if self.name:
            out += f' "{self.name}"'
        if self.automation_id:
            out += f" #{self.automation_id}"
        return out


@dataclass
class UITree:
    root: Element
    platform: str = "generic"
    source: str = ""
    title: str = ""
    meta: dict[str, Any] = field(default_factory=dict)

    def walk(self) -> Iterator[tuple[tuple[int, ...], Element]]:
        return self.root.walk()

    def iter(self) -> Iterator[Element]:
        return self.root.iter()

    def element_at(self, path: tuple[int, ...] | list[int]) -> Element | None:
        el = self.root
        for i in path:
            if i < 0 or i >= len(el.children):
                return None
            el = el.children[i]
        return el

    def parents(self) -> dict[int, Element]:
        """Map ``id(element)`` → parent element."""
        out: dict[int, Element] = {}
        for el in self.iter():
            for c in el.children:
                out[id(c)] = el
        return out

    def path_of(self, target: Element) -> tuple[int, ...] | None:
        for path, el in self.walk():
            if el is target:
                return path
        return None

    def ancestors(self, path: tuple[int, ...]) -> list[Element]:
        """Ancestors of the element at *path*, nearest first (excludes the element itself)."""
        if not path:
            return []
        chain = [self.root]
        el = self.root
        for i in path[:-1]:
            if i < 0 or i >= len(el.children):
                return []
            el = el.children[i]
            chain.append(el)
        last = path[-1]
        if last < 0 or last >= len(el.children):
            return []
        return list(reversed(chain))

    def count(self) -> int:
        return sum(1 for _ in self.iter())

    def to_dict(self) -> dict[str, Any]:
        return {"schema": SCHEMA, "version": VERSION, "platform": self.platform, "source": self.source,
                "title": self.title or self.root.name, "meta": self.meta, "root": self.root.to_dict()}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "UITree":
        if not isinstance(d, dict):
            raise ValueError("tree document must be a JSON object")
        if d.get("schema") not in (None, SCHEMA):
            raise ValueError(f"not a gui-mapper tree: schema {d.get('schema')!r}")
        if not isinstance(d.get("root"), dict):
            raise ValueError("tree document has no 'root' object")
        raw_meta = d.get("meta")
        return cls(root=Element.from_dict(d["root"]), platform=str(d.get("platform") or "generic"), source=str(d.get("source") or ""),
                   title=str(d.get("title") or ""), meta=dict(raw_meta) if isinstance(raw_meta, dict) else {})

    def save(self, path: str | os.PathLike[str]) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return p


def norm_space(text: str | None) -> str:
    return " ".join((text or "").split())
