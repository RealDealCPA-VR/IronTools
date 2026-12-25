"""Python extraction with the standard-library ``ast`` module."""
from __future__ import annotations

import ast
import builtins
import io
import tokenize as pytokenize
from pathlib import PurePosixPath

from .model import FileIndex, ImportRec, Ref, Symbol

BUILTIN_NAMES = frozenset(dir(builtins)) | {"__name__", "__file__", "__doc__", "__all__", "__spec__", "__package__"}


def module_name_for(path: str) -> tuple[str, bool]:
    """Repo-relative path -> (dotted module name, is_package). ``src/``/``lib/`` prefixes are dropped."""
    p = PurePosixPath(path.replace("\\", "/"))
    parts = list(p.with_suffix("").parts)
    if len(parts) > 1 and parts[0] in ("src", "lib"):
        parts = parts[1:]
    is_pkg = bool(parts) and parts[-1] == "__init__"
    if is_pkg:
        parts = parts[:-1]
    return ".".join(parts) or "__init__", is_pkg


def resolve_relative(module: str, is_package: bool, level: int, target: str | None) -> str:
    """Resolve ``from <level dots><target> import ...`` inside ``module`` to an absolute name."""
    if level == 0:
        return target or ""
    if is_package and module == "__init__":
        parts: list[str] = []
    else:
        parts = module.split(".") if module else []
    pkg = parts if is_package else parts[:-1]
    if level > 1:
        pkg = pkg[: max(0, len(pkg) - (level - 1))]
    base = ".".join(pkg)
    if target:
        return f"{base}.{target}" if base else target
    return base


def dotted(node: ast.AST) -> str | None:
    """``a.b.c`` for Name/Attribute chains; ``None`` for anything else."""
    parts: list[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    if parts and isinstance(cur, ast.Call) and isinstance(cur.func, ast.Name) and cur.func.id == "super":
        parts.append("super")  # super().method -> "super.method"
        return ".".join(reversed(parts))
    return None


def _unparse(node: ast.AST | None) -> str:
    if node is None:
        return ""
    try:
        return ast.unparse(node)
    except Exception:  # pragma: no cover - defensive
        return ""


def _nested_defs(fn: ast.AST) -> set[str]:
    out: set[str] = set()
    stack = list(getattr(fn, "body", []))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(node.name)
            continue
        if isinstance(node, ast.Lambda):
            continue
        stack.extend(ast.iter_child_nodes(node))
    return out


def _type_name(node: ast.AST | None) -> str | None:
    """Class name from an annotation: ``Foo``, ``mod.Foo``, ``"Foo"``, ``Optional[Foo]``, ``Foo | None``."""
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            return _type_name(ast.parse(node.value, mode="eval").body)
        except SyntaxError:
            return None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        left, right = _type_name(node.left), _type_name(node.right)
        return left if right in (None, "None") else (right if left in (None, "None") else None)
    if isinstance(node, ast.Subscript) and dotted(node.value) in ("Optional", "typing.Optional"):
        return _type_name(node.slice)
    name = dotted(node)
    if name and name.split(".")[-1][:1].isupper() and name.split(".")[-1] not in _GENERIC_TYPES:
        return name
    return None


_GENERIC_TYPES = {"List", "Dict", "Set", "Tuple", "Optional", "Any", "Callable", "Iterable", "Iterator", "Sequence",
                  "Mapping", "Union", "Type", "None", "Path"}


def _local_types(fn: ast.AST) -> dict[str, str]:
    """Best-effort static types of parameters and locals (annotations and ``x = Cls(...)``)."""
    types: dict[str, str] = {}
    args = fn.args  # type: ignore[attr-defined]
    for a in args.posonlyargs + args.args + args.kwonlyargs:
        t = _type_name(a.annotation)
        if t:
            types[a.arg] = t
    stack = list(reversed(getattr(fn, "body", [])))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                and isinstance(node.value, ast.Call):
            t = dotted(node.value.func)
            if t and t.split(".")[-1][:1].isupper():
                types.setdefault(node.targets[0].id, t)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            t = _type_name(node.annotation)
            if not t and isinstance(node.value, ast.Call):
                cand = dotted(node.value.func)
                if cand and cand.split(".")[-1][:1].isupper():
                    t = cand
            if t:
                types.setdefault(node.target.id, t)
        elif isinstance(node, ast.withitem) and isinstance(node.optional_vars, ast.Name) \
                and isinstance(node.context_expr, ast.Call):
            t = dotted(node.context_expr.func)
            if t and t.split(".")[-1][:1].isupper():
                types.setdefault(node.optional_vars.id, t)
        stack.extend(reversed(list(ast.iter_child_nodes(node))))
    return types


def _assigned_names(fn: ast.AST) -> set[str]:
    names: set[str] = set()
    non_locals: set[str] = set()
    args = getattr(fn, "args", None)
    if isinstance(args, ast.arguments):
        for a in args.posonlyargs + args.args + args.kwonlyargs:
            names.add(a.arg)
        if args.vararg:
            names.add(args.vararg.arg)
        if args.kwarg:
            names.add(args.kwarg.arg)
    stack = list(getattr(fn, "body", []))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
            continue
        if isinstance(node, ast.Lambda):
            continue
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            # Comprehension targets live in their own scope in Python 3, but walrus (:=) binds enclosing scope.
            for sub in ast.walk(node):
                if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
                    names.add(sub.target.id)
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names.add(node.id)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            non_locals.update(node.names)
        elif hasattr(ast, "MatchAs") and isinstance(node, ast.MatchAs) and node.name:
            names.add(node.name)
        elif hasattr(ast, "MatchStar") and isinstance(node, ast.MatchStar) and node.name:
            names.add(node.name)
        elif hasattr(ast, "MatchMapping") and isinstance(node, ast.MatchMapping) and node.rest:
            names.add(node.rest)
        stack.extend(ast.iter_child_nodes(node))
    names -= non_locals
    return names


class _Visitor(ast.NodeVisitor):
    def __init__(self, module: str, is_package: bool):
        self.module = module
        self.is_package = is_package
        self.symbols: list[Symbol] = []
        self.imports: list[ImportRec] = []
        self.refs: list[Ref] = []
        self.all_names: list[str] | None = None
        # scope stack: (qualname, kind, local names)
        self.scope: list[tuple[str, str, set[str]]] = []
        self.nested_defs: dict[str, set[str]] = {}
        self.local_types: dict[str, dict[str, str]] = {}
        self._seen_quals: set[str] = set()

    # -- helpers ---------------------------------------------------------------------
    def _qual(self, name: str) -> str:
        return f"{self.scope[-1][0]}.{name}" if self.scope else name

    def _cur(self) -> str | None:
        return self.scope[-1][0] if self.scope else None

    def _in_class(self) -> bool:
        return bool(self.scope) and self.scope[-1][1] == "class"

    def _is_local(self, head: str) -> bool:
        for qual, kind, names in reversed(self.scope):
            if kind == "class":
                continue
            if head in names:
                return True
        return False

    def _visit_annotation(self, node: ast.AST | None) -> None:
        """Visit a type annotation, including string (forward-reference) annotations."""
        if node is None:
            return
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            try:
                expr = ast.parse(node.value.strip(), mode="eval").body
            except SyntaxError:
                return
            for sub in ast.walk(expr):
                if hasattr(sub, "lineno"):
                    sub.lineno = node.lineno  # type: ignore[attr-defined]
                    sub.col_offset = node.col_offset  # type: ignore[attr-defined]
            self.visit(expr)
            return
        self.visit(node)

    def _local_type(self, head: str) -> str | None:
        for qual, kind, names in reversed(self.scope):
            if kind == "class":
                continue
            if head in names:
                if kind == "function":
                    return self.local_types.get(qual, {}).get(head)
                return None
        return None

    def _nested_def(self, head: str) -> bool:
        for qual, kind, _names in reversed(self.scope):
            if kind == "function" and head in self.nested_defs.get(qual, ()):
                return True
        return False

    def _ref(self, name: str, kind: str, node: ast.AST) -> None:
        head = name.split(".", 1)[0]
        if head in ("self", "cls") or self._nested_def(head):
            pass
        elif self._is_local(head):
            if "." not in name:
                return  # local variable / parameter
            typ = self._local_type(head)
            name = (typ if typ else "?") + "." + name.split(".", 1)[1]
        elif "." not in name and head in BUILTIN_NAMES:
            return
        self.refs.append(Ref(name=name, kind=kind, line=getattr(node, "lineno", 0),
                             col=getattr(node, "col_offset", 0), scope=self._cur()))

    # -- definitions -----------------------------------------------------------------
    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for d in node.decorator_list:
            self.visit(d)
        bases = []
        for b in node.bases:
            name = dotted(b)
            if name:
                bases.append(name)
                self._ref(name, "inherit", b)
            else:
                self.visit(b)
        for kw in node.keywords:
            self.visit(kw.value)
        sig = f"class {node.name}" + (f"({', '.join(_unparse(b) for b in node.bases)})" if node.bases else "")
        self._seen_quals.add(self._qual(node.name))
        self.symbols.append(Symbol(
            name=node.name, qualname=self._qual(node.name), kind="class", line=node.lineno,
            end_line=getattr(node, "end_lineno", node.lineno) or node.lineno, col=node.col_offset, signature=sig,
            docstring=(ast.get_docstring(node) or "")[:2000], decorators=[_unparse(d) for d in node.decorator_list],
            bases=bases, parent=self._cur(), exported=not node.name.startswith("_"),
        ))
        self.scope.append((self._qual(node.name), "class", set()))
        for stmt in node.body:
            self.visit(stmt)
        self.scope.pop()

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for d in node.decorator_list:
            self.visit(d)
        for default in node.args.defaults + [d for d in node.args.kw_defaults if d is not None]:
            self.visit(default)
        is_async = isinstance(node, ast.AsyncFunctionDef)
        kind = "method" if self._in_class() else "function"
        sig = f"{'async ' if is_async else ''}def {node.name}({_unparse(node.args)})"
        if node.returns is not None:
            sig += f" -> {_unparse(node.returns)}"
        self._seen_quals.add(self._qual(node.name))
        self.symbols.append(Symbol(
            name=node.name, qualname=self._qual(node.name), kind=kind, line=node.lineno,
            end_line=getattr(node, "end_lineno", node.lineno) or node.lineno, col=node.col_offset, signature=sig,
            docstring=(ast.get_docstring(node) or "")[:2000], decorators=[_unparse(d) for d in node.decorator_list],
            parent=self._cur(), exported=not node.name.startswith("_") or (node.name.startswith("__") and node.name.endswith("__")),
            is_async=is_async,
        ))
        self.nested_defs[self._qual(node.name)] = _nested_defs(node)
        self.local_types[self._qual(node.name)] = _local_types(node)
        self.scope.append((self._qual(node.name), "function", _assigned_names(node)))
        all_args = node.args.posonlyargs + node.args.args + node.args.kwonlyargs + \
            [a for a in (node.args.vararg, node.args.kwarg) if a is not None]
        for a in all_args:
            self._visit_annotation(a.annotation)
        self._visit_annotation(node.returns)
        for stmt in node.body:
            self.visit(stmt)
        self.scope.pop()

    visit_FunctionDef = _function
    visit_AsyncFunctionDef = _function

    def visit_Assign(self, node: ast.Assign) -> None:
        if not self.scope or self._in_class():
            for t in node.targets:
                if isinstance(t, ast.Name):
                    if t.id == "__all__" and not self.scope and isinstance(node.value, (ast.List, ast.Tuple)):
                        self.all_names = [e.value for e in node.value.elts
                                          if isinstance(e, ast.Constant) and isinstance(e.value, str)]
                        continue
                    self._variable(t.id, node)
        self.visit(node.value)
        for t in node.targets:
            if not isinstance(t, ast.Name):
                self.visit(t)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if (not self.scope or self._in_class()) and isinstance(node.target, ast.Name):
            if node.target.id == "__all__" and not self.scope and isinstance(node.value, (ast.List, ast.Tuple)):
                self.all_names = [e.value for e in node.value.elts
                                  if isinstance(e, ast.Constant) and isinstance(e.value, str)]
            else:
                self._variable(node.target.id, node, _unparse(node.annotation))
        self._visit_annotation(node.annotation)
        if node.value is not None:
            self.visit(node.value)

    def _variable(self, name: str, node: ast.AST, annotation: str = "") -> None:
        qual = self._qual(name)
        if qual in self._seen_quals:
            return
        self._seen_quals.add(qual)
        value = getattr(node, "value", None)
        sig = f"{name}: {annotation}" if annotation else name
        if value is not None:
            text = _unparse(value)
            sig += " = " + (text if len(text) <= 60 else text[:57] + "...")
        self.symbols.append(Symbol(
            name=name, qualname=qual, kind="attribute" if self._in_class() else "variable",
            line=getattr(node, "lineno", 0), end_line=getattr(node, "end_lineno", 0) or getattr(node, "lineno", 0),
            col=getattr(node, "col_offset", 0), signature=sig, parent=self._cur(), exported=not name.startswith("_"),
        ))

    # -- imports ---------------------------------------------------------------------
    def visit_Import(self, node: ast.Import) -> None:
        for a in node.names:
            if a.asname:
                alias = a.asname
            else:
                alias = a.name.split(".")[0]
            self.imports.append(ImportRec(module=a.name, line=node.lineno, kind="import", name=None, alias=alias,
                                          raw=a.name))

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module == "__future__":
            return
        absolute = resolve_relative(self.module, self.is_package, node.level or 0, node.module)
        raw = "." * (node.level or 0) + (node.module or "")
        for a in node.names:
            if a.name == "*":
                self.imports.append(ImportRec(module=absolute, line=node.lineno, kind="from", name="*", alias=None,
                                              level=node.level or 0, raw=raw))
                continue
            self.imports.append(ImportRec(module=absolute, line=node.lineno, kind="from", name=a.name,
                                          alias=a.asname or a.name, level=node.level or 0, raw=raw))

    # -- references ------------------------------------------------------------------
    def visit_Call(self, node: ast.Call) -> None:
        name = dotted(node.func)
        if name:
            self._ref(name, "call", node.func)
        else:
            self.visit(node.func)
        for a in node.args:
            self.visit(a)
        for kw in node.keywords:
            self.visit(kw.value)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        name = dotted(node)
        if name and isinstance(node.ctx, ast.Load):
            self._ref(name, "attribute", node)
        elif name is None:
            self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            self._ref(node.id, "name", node)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        params = {a.arg for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs}
        if node.args.vararg:
            params.add(node.args.vararg.arg)
        if node.args.kwarg:
            params.add(node.args.kwarg.arg)
        self.scope.append((self._cur() or "", "lambda", params))
        self.visit(node.body)
        self.scope.pop()

    def _comprehension(self, node: ast.AST) -> None:
        names: set[str] = set()
        for gen in getattr(node, "generators", []):
            for n in ast.walk(gen.target):
                if isinstance(n, ast.Name):
                    names.add(n.id)
        self.scope.append((self._cur() or "", "comprehension", names))
        self.generic_visit(node)
        self.scope.pop()

    visit_ListComp = _comprehension
    visit_SetComp = _comprehension
    visit_DictComp = _comprehension
    visit_GeneratorExp = _comprehension


def _comments(source: str) -> dict[int, str]:
    out: dict[int, str] = {}
    try:
        for tok in pytokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type == pytokenize.COMMENT:
                text = tok.string.lstrip("#").strip()
                if text and not text.startswith(("noqa", "type:", "pragma")):
                    out[tok.start[0]] = text
    except (pytokenize.TokenError, IndentationError, SyntaxError):
        pass
    return out


def parse_python(source: str, path: str, module: str | None = None) -> FileIndex:
    norm_path = path.replace("\\", "/")
    if source.startswith("\ufeff"):
        source = source[1:]
    mod, is_pkg = module_name_for(norm_path)
    if module:
        mod = module
    fi = FileIndex(path=norm_path, lang="python", module=mod, lines=source.count("\n") + 1)
    try:
        tree = ast.parse(source, filename=norm_path)
    except (SyntaxError, ValueError, RecursionError) as e:
        fi.error = f"syntax error: {e}"
        fi.symbols = [Symbol(name=mod.rsplit(".", 1)[-1], qualname="", kind="module", line=1, end_line=fi.lines,
                             signature=f"module {mod}")]
        return fi
    v = _Visitor(mod, is_pkg)
    doc = ast.get_docstring(tree) or ""
    module_sym = Symbol(name=mod.rsplit(".", 1)[-1], qualname="", kind="module", line=1, end_line=fi.lines,
                        signature=f"module {mod}", docstring=doc[:2000])
    for stmt in tree.body:
        v.visit(stmt)
    fi.symbols = [module_sym] + v.symbols
    fi.imports = v.imports
    fi.refs = v.refs
    fi.all_names = v.all_names
    if fi.all_names is not None:
        allowed = set(fi.all_names)
        for s in fi.symbols:
            if s.parent is None and s.kind != "module":
                s.exported = s.name in allowed
    comments = _comments(source)
    if comments:
        ranked = sorted((s for s in fi.symbols if s.kind != "module"), key=lambda s: s.end_line - s.line)
        starts = {s.line: s for s in fi.symbols if s.kind != "module"}
        for line, text in comments.items():
            target = starts.get(line + 1)
            if target is None:
                target = next((s for s in ranked if s.line <= line <= s.end_line), None)
            if target is None:
                target = module_sym
            target.comments = (target.comments + " " + text).strip()[:2000]
    return fi
