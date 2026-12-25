"""Language-neutral extraction records produced by the parsers."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Symbol:
    name: str
    qualname: str  # dotted path inside the module, e.g. "Cart.add_item"
    kind: str  # module | class | function | method | variable | interface | type | enum
    line: int
    end_line: int
    col: int = 0
    signature: str = ""
    docstring: str = ""
    decorators: list[str] = field(default_factory=list)
    bases: list[str] = field(default_factory=list)
    parent: str | None = None  # qualname of the enclosing class/function
    exported: bool = True
    comments: str = ""
    is_async: bool = False


@dataclass
class ImportRec:
    """One imported binding (or a side-effect import when ``alias`` is None)."""

    module: str  # module spec; Python: absolute dotted (relative already resolved); JS: as written
    line: int
    kind: str  # import | from | esm | require | reexport | export_all | dynamic
    name: str | None = None  # imported member ("default" for JS default imports, None for whole module)
    alias: str | None = None  # local binding name
    level: int = 0  # Python relative import level
    raw: str = ""  # module text as written


@dataclass
class Ref:
    name: str  # dotted, as written: "os.path.join", "self.save", "this.render", "helper"
    kind: str  # call | new | attribute | name | inherit
    line: int
    col: int = 0
    scope: str | None = None  # qualname of the enclosing symbol, None at module level


@dataclass
class FileIndex:
    path: str  # repo-relative POSIX path
    lang: str  # python | javascript | typescript
    module: str  # dotted (python) or path-like (js) module name
    symbols: list[Symbol] = field(default_factory=list)
    imports: list[ImportRec] = field(default_factory=list)
    refs: list[Ref] = field(default_factory=list)
    exports: dict[str, str] = field(default_factory=dict)  # exported name -> local name (JS)
    all_names: list[str] | None = None  # Python __all__
    error: str | None = None
    lines: int = 0
