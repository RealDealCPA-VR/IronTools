"""Repository walking, incremental indexing and cross-file name resolution."""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import posixpath
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

from .embeddings import EmbeddingProvider, HashedEmbedding, pack, symbol_text
from .jsparse import JS_EXTS, parse_js
from .model import FileIndex
from .pyparse import module_name_for, parse_python
from .store import Store
from .textutil import split_identifier, tokenize

SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", "env", ".tox", ".nox",
             ".mypy_cache", ".pytest_cache", ".ruff_cache", "dist", "build", ".next", ".cache", "coverage",
             ".idea", ".vscode", "site-packages", ".eggs"}
PY_EXTS = (".py",)
CALLABLE_KINDS = ("function", "method", "class")
# method names so common on builtin containers/strings/promises that a unique-name guess would mislead
COMMON_METHODS = frozenset("""
get set items keys values append extend pop push shift unshift map filter reduce find forEach some every join split
strip replace format startswith endswith lower upper add remove update copy clear sort reverse index count insert
then catch finally toString valueOf slice splice concat includes indexOf trim read write close open send emit on
length size has delete next apply call bind
""".split())
MAX_FILE_BYTES = 2_000_000
GLOBAL_HEADS = frozenset("""
Math JSON Object Array Promise console window document process Number String Boolean Date Reflect Symbol Error
Map Set WeakMap WeakSet Intl RegExp Buffer globalThis require module exports navigator localStorage
os sys re json math time datetime logging pathlib typing collections itertools functools subprocess shutil
str int float list dict set tuple bytes object type super
""".split())


@dataclass
class IndexStats:
    repos: list[str] = field(default_factory=list)
    added: int = 0
    updated: int = 0
    removed: int = 0
    unchanged: int = 0
    errors: list[str] = field(default_factory=list)
    symbols: int = 0
    seconds: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


def lang_for(path: str) -> str | None:
    if path.endswith(PY_EXTS):
        return "python"
    if path.endswith(JS_EXTS):
        return "typescript" if path.endswith((".ts", ".tsx", ".mts", ".cts")) else "javascript"
    return None


def iter_source_files(root: Path, excludes: Sequence[str] = ()) -> Iterable[Path]:
    norm_excludes = tuple(pat.replace("\\", "/") for pat in excludes)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")
                             and not d.endswith(".egg-info"))
        for fn in sorted(filenames):
            full = Path(dirpath) / fn
            rel = full.relative_to(root).as_posix()
            if lang_for(fn) is None or fn.endswith((".min.js",)):
                continue
            if any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(fn, pat) for pat in norm_excludes):
                continue
            yield full


def parse_source(text: str, rel: str) -> FileIndex:
    if rel.endswith(PY_EXTS):
        return parse_python(text, rel)
    return parse_js(text, rel)


def _search_fields(sym, path: str, module: str) -> tuple[str, str, str, str, str]:
    name_t = " ".join(tokenize(sym["name"]))
    qual_t = " ".join(tokenize(f"{sym['qualname']} {module} {path}"))
    sig_t = " ".join(tokenize(sym["signature"] or ""))
    doc_t = " ".join(tokenize(sym["docstring"] or ""))
    com_t = " ".join(tokenize(sym["comments"] or ""))
    return name_t, qual_t, sig_t, doc_t, com_t


class CodeIndex:
    """A multi-repository code index stored in one SQLite database."""

    def __init__(self, db_path: str | Path, embedder: EmbeddingProvider | None = None, use_fts: bool | None = None,
                 read_only: bool = False):
        self.store = Store(db_path, use_fts, read_only=read_only)
        self.embedder: EmbeddingProvider = embedder or HashedEmbedding()
        if not read_only:
            try:
                stored = self.store.get_meta("embedder")
                if stored and stored != self.embedder.name:
                    # a different provider invalidates stored vectors
                    self.store.conn.execute("DELETE FROM embedding")
                self.store.set_meta("embedder", self.embedder.name)
                self.store.commit()
            except Exception:
                self.store.close()
                raise

    @property
    def conn(self):
        return self.store.conn

    def close(self) -> None:
        self.store.close()

    def __enter__(self) -> "CodeIndex":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------------ indexing
    def index(self, roots: Sequence[str | Path | tuple[str | Path, str]], excludes: Sequence[str] = (),
              full: bool = False) -> IndexStats:
        """Index (or incrementally re-index) repositories. ``roots`` items are paths or (path, name)."""
        t0 = time.monotonic()
        stats = IndexStats()
        resolved: list[tuple[Path, str]] = []
        seen_names: dict[str, Path] = {}
        for item in roots:
            root, name = (item if isinstance(item, tuple) else (item, None))
            root = Path(root).resolve()
            if not root.is_dir():
                raise FileNotFoundError(f"not a directory: {root}")
            name = name or root.name
            if name in seen_names and seen_names[name] != root:
                raise ValueError(f"duplicate repo name {name!r}; specify explicit names with NAME=PATH")
            if name not in seen_names:
                seen_names[name] = root
                resolved.append((root, name))
        for root, name in resolved:
            stats.repos.append(name)
            self._index_repo(root, name, excludes, full, stats)
        self._backfill_embeddings()
        self.resolve()
        stats.symbols = int(self.conn.execute("SELECT count(*) FROM symbol").fetchone()[0])
        stats.seconds = round(time.monotonic() - t0, 3)
        return stats

    def _backfill_embeddings(self) -> None:
        rows = self.conn.execute(
            "SELECT s.id, s.name, s.qualname, f.module, s.signature, s.docstring, s.comments "
            "FROM symbol s JOIN file f ON f.id = s.file_id "
            "LEFT JOIN embedding e ON e.symbol_id = s.id WHERE e.symbol_id IS NULL"
        ).fetchall()
        if not rows:
            return
        ids = [int(r["id"]) for r in rows]
        texts = [symbol_text(r["name"], r["qualname"] or r["module"], r["signature"] or "",
                             r["docstring"] or "", r["comments"] or "") for r in rows]
        for sid, vec in zip(ids, self.embedder.embed(texts)):
            self.conn.execute("INSERT OR REPLACE INTO embedding(symbol_id, vec) VALUES (?, ?)", (sid, pack(vec)))
        self.store.commit()

    def _index_repo(self, root: Path, name: str, excludes: Sequence[str], full: bool, stats: IndexStats) -> None:
        package = None
        pj = root / "package.json"
        if pj.is_file():
            try:
                data = json.loads(pj.read_text(encoding="utf-8"))
                package = json.dumps({"name": data.get("name"), "main": data.get("main") or data.get("module")})
            except (ValueError, OSError):
                package = None
        repo_id = self.store.upsert_repo(name, str(root), package, time.time())
        existing = self.store.file_hashes(repo_id)
        seen: set[str] = set()
        for full_path in iter_source_files(root, excludes):
            rel = full_path.relative_to(root).as_posix()
            try:
                data = full_path.read_bytes()
            except OSError as e:
                stats.errors.append(f"{name}:{rel}: {e}")
                continue
            if len(data) > MAX_FILE_BYTES or b"\x00" in data[:8192]:
                continue
            seen.add(rel)
            digest = hashlib.sha256(data).hexdigest()
            old = existing.get(rel)
            if old and old[1] == digest and not full:
                stats.unchanged += 1
                continue
            if old:
                self.store.delete_file(old[0])
                stats.updated += 1
            else:
                stats.added += 1
            text = data.decode("utf-8-sig", errors="replace")
            fi = parse_source(text, rel)
            if fi.error:
                stats.errors.append(f"{name}:{rel}: {fi.error}")
            self._insert_file(repo_id, fi, digest, len(data))
        for rel, (fid, _) in existing.items():
            if rel not in seen:
                self.store.delete_file(fid)
                stats.removed += 1
        self.store.commit()

    def _insert_file(self, repo_id: int, fi: FileIndex, digest: str, size: int) -> None:
        c = self.conn
        cur = c.execute(
            "INSERT INTO file(repo_id, path, lang, module, sha256, size, lines, error, exports, all_names) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (repo_id, fi.path, fi.lang, fi.module, digest, size, fi.lines, fi.error, json.dumps(fi.exports),
             json.dumps(fi.all_names) if fi.all_names is not None else None))
        file_id = int(cur.lastrowid)
        sym_ids: dict[str, int] = {}
        texts: list[str] = []
        ids: list[int] = []
        for s in fi.symbols:
            cur = c.execute(
                "INSERT INTO symbol(file_id, repo_id, name, qualname, kind, line, end_line, col, signature, docstring, "
                "comments, decorators, bases, parent, exported, is_async) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (file_id, repo_id, s.name, s.qualname, s.kind, s.line, s.end_line, s.col, s.signature, s.docstring,
                 s.comments, json.dumps(s.decorators), json.dumps(s.bases), s.parent, int(s.exported), int(s.is_async)))
            sid = int(cur.lastrowid)
            sym_ids[s.qualname] = sid
            row = {"name": s.name, "qualname": s.qualname, "signature": s.signature, "docstring": s.docstring,
                   "comments": s.comments}
            fields_ = _search_fields(row, fi.path, fi.module)
            c.execute("INSERT INTO search_doc(symbol_id, name_t, qual_t, sig_t, doc_t, comment_t) VALUES (?,?,?,?,?,?)",
                      (sid, *fields_))
            if self.store.fts:
                c.execute("INSERT INTO symbol_fts(rowid, terms) VALUES (?, ?)", (sid, " ".join(f for f in fields_ if f)))
            texts.append(symbol_text(s.name, s.qualname or fi.module, s.signature, s.docstring, s.comments))
            ids.append(sid)
        if texts:
            for sid, vec in zip(ids, self.embedder.embed(texts)):
                c.execute("INSERT INTO embedding(symbol_id, vec) VALUES (?, ?)", (sid, pack(vec)))
        for r in fi.refs:
            c.execute("INSERT INTO ref(file_id, scope, scope_id, name, kind, line, col) VALUES (?,?,?,?,?,?,?)",
                      (file_id, r.scope, sym_ids.get(r.scope or ""), r.name, r.kind, r.line, r.col))
        for imp in fi.imports:
            c.execute("INSERT INTO import_edge(file_id, module, name, alias, kind, line, raw, level) VALUES (?,?,?,?,?,?,?,?)",
                      (file_id, imp.module, imp.name, imp.alias, imp.kind, imp.line, imp.raw, imp.level))

    def remove_repo(self, name: str) -> bool:
        ok = self.store.delete_repo(name)
        if ok:
            self.resolve()
        return ok

    # ------------------------------------------------------------------ resolution
    def resolve(self) -> None:
        Resolver(self.store).run()
        self._update_stats()
        gen = int(self.store.get_meta("generation") or 0) + 1
        self.store.set_meta("generation", str(gen))
        self.store.commit()

    def _update_stats(self) -> None:
        totals = [0, 0, 0, 0, 0]
        n = 0
        for row in self.conn.execute("SELECT name_t, qual_t, sig_t, doc_t, comment_t FROM search_doc"):
            n += 1
            for k in range(5):
                totals[k] += len((row[k] or "").split())
        avg = [t / n if n else 0.0 for t in totals]
        self.store.set_json("search_stats", {"n": n, "avg": avg})


# ----------------------------------------------------------------------------------------
# Resolver
# ----------------------------------------------------------------------------------------

class Resolver:
    """Resolves import edges to files/symbols and references to symbols across all repos."""

    def __init__(self, store: Store):
        self.store = store
        self.c = store.conn

    def run(self) -> None:
        self._load()
        self._resolve_imports()
        self._load_bindings()
        self._resolve_bases()
        self._resolve_refs()
        self._build_calls()

    # ------------------------------------------------------------------ loading
    def _load(self) -> None:
        self.files: dict[int, dict] = {}
        self.repo_files: dict[int, dict[str, int]] = {}
        self.py_modules: dict[str, list[int]] = {}
        for r in self.c.execute("SELECT id, repo_id, path, lang, module, exports, all_names FROM file"):
            d = dict(r)
            d["exports"] = json.loads(d["exports"] or "{}")
            self.files[d["id"]] = d
            self.repo_files.setdefault(d["repo_id"], {})[d["path"]] = d["id"]
            if d["lang"] == "python":
                self.py_modules.setdefault(d["module"], []).append(d["id"])
                # also register the literal path (``lib/x.py`` -> ``lib.x``) for repos without a src layout
                literal = d["path"][:-3].replace("/", ".")
                if literal.endswith(".__init__"):
                    literal = literal[: -len(".__init__")]
                if literal != d["module"]:
                    self.py_modules.setdefault(literal, []).append(d["id"])
        self.packages: dict[str, tuple[int, str | None]] = {}
        self.repo_roots: dict[int, str] = {}
        for r in self.c.execute("SELECT id, root, package FROM repo"):
            self.repo_roots[r["id"]] = r["root"]
            if r["package"]:
                pkg = json.loads(r["package"])
                if pkg.get("name"):
                    self.packages[pkg["name"]] = (r["id"], pkg.get("main"))
        self.symbols: dict[int, dict] = {}
        self.by_file: dict[int, dict[str, int]] = {}
        self.module_sym: dict[int, int] = {}
        self.methods_by_name: dict[str, list[int]] = {}
        self.members: dict[int, dict[str, int]] = {}
        for r in self.c.execute("SELECT id, file_id, name, qualname, kind, parent, bases FROM symbol"):
            d = dict(r)
            self.symbols[d["id"]] = d
            self.by_file.setdefault(d["file_id"], {})[d["qualname"]] = d["id"]
            if d["kind"] == "module":
                self.module_sym[d["file_id"]] = d["id"]
            if d["kind"] in ("method", "attribute"):
                self.methods_by_name.setdefault(d["name"], []).append(d["id"])
        for sid, d in self.symbols.items():
            if d["parent"]:
                pid = self.by_file.get(d["file_id"], {}).get(d["parent"])
                if pid is not None:
                    self.members.setdefault(pid, {})[d["name"]] = sid

    # ------------------------------------------------------------------ imports
    def _py_module_file(self, module: str, repo_id: int) -> int | None:
        ids = self.py_modules.get(module)
        if not ids:
            return None
        same = [i for i in ids if self.files[i]["repo_id"] == repo_id]
        return (same or ids)[0]

    def _js_file(self, spec: str, from_file: int) -> int | None:
        f = self.files[from_file]
        repo_id = f["repo_id"]
        paths = self.repo_files.get(repo_id, {})
        if spec.startswith("."):
            base = posixpath.normpath(posixpath.join(posixpath.dirname(f["path"]), spec))
            return self._probe(paths, base)
        if spec.startswith("/"):
            return None
        # bare specifier: a package indexed as a repo?
        name = spec
        sub = ""
        parts = spec.split("/")
        if spec.startswith("@") and len(parts) >= 2:
            name, sub = "/".join(parts[:2]), "/".join(parts[2:])
        else:
            name, sub = parts[0], "/".join(parts[1:])
        if name in self.packages:
            rid, main = self.packages[name]
            rpaths = self.repo_files.get(rid, {})
            if sub:
                return self._probe(rpaths, sub) or self._probe(rpaths, "src/" + sub)
            if main:
                hit = self._probe(rpaths, posixpath.normpath(main))
                if hit:
                    return hit
            return self._probe(rpaths, "index") or self._probe(rpaths, "src/index")
        return None

    @staticmethod
    def _probe(paths: dict[str, int], base: str) -> int | None:
        base = base[2:] if base.startswith("./") else base
        if base in (".", ""):
            for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
                p = f"index{ext}"
                if p in paths:
                    return paths[p]
            return None
        if base in paths:
            return paths[base]
        stem = base
        for ext in (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"):
            if stem.endswith(ext):
                stem = stem[: -len(ext)]
                break
        for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".d.ts"):
            if stem + ext in paths:
                return paths[stem + ext]
        for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
            p = f"{stem}/index{ext}"
            if p in paths:
                return paths[p]
        return None

    def _export_symbol(self, file_id: int, name: str, depth: int = 0) -> int | None:
        """Symbol exported from ``file_id`` under ``name`` (follows re-exports)."""
        if depth > 6:
            return None
        f = self.files[file_id]
        syms = self.by_file.get(file_id, {})
        if f["lang"] == "python":
            if name in syms:
                return syms[name]
            for imp in self.imports_by_file.get(file_id, []):
                if imp["alias"] == name and imp["target_symbol_id"]:
                    return imp["target_symbol_id"]
                if imp["alias"] == name and imp["target_file_id"]:
                    return self.module_sym.get(imp["target_file_id"])
            return None
        local = f["exports"].get(name)
        if local and local in syms:
            return syms[local]
        if name in syms and name != "default" and not f["exports"]:
            return syms[name]
        for imp in self.imports_by_file.get(file_id, []):
            if imp["kind"] == "reexport" and imp["alias"] == name and imp["target_file_id"]:
                return self._export_symbol(imp["target_file_id"], imp["name"], depth + 1)
            if imp["kind"] == "export_all" and imp["alias"] is None and imp["target_file_id"]:
                hit = self._export_symbol(imp["target_file_id"], name, depth + 1)
                if hit:
                    return hit
            if local and imp["alias"] == local and imp["target_symbol_id"]:
                return imp["target_symbol_id"]
        return None

    def _resolve_imports(self) -> None:
        rows = [dict(r) for r in self.c.execute("SELECT * FROM import_edge ORDER BY file_id, id")]
        self.imports_by_file: dict[int, list[dict]] = {}
        for r in rows:
            self.imports_by_file.setdefault(r["file_id"], []).append(r)
        # iterate until convergence (capped at 6 passes) so multi-hop re-exports resolve
        for _ in range(6):
            changed = False
            for r in rows:
                f = self.files[r["file_id"]]
                tfile = tsym = None
                external = 0
                if f["lang"] == "python":
                    mod = r["module"]
                    if r["name"] and r["name"] != "*":
                        sub = self._py_module_file(f"{mod}.{r['name']}", f["repo_id"]) if mod else \
                            self._py_module_file(r["name"], f["repo_id"])
                        if sub is not None:
                            tfile, tsym = sub, self.module_sym.get(sub)
                        else:
                            tfile = self._py_module_file(mod, f["repo_id"])
                            if tfile is not None:
                                tsym = self._export_symbol(tfile, r["name"])
                    else:
                        tfile = self._py_module_file(mod, f["repo_id"])
                        if tfile is None and r["kind"] == "import":
                            # `import a.b.c` where only a.b is indexed
                            parts = mod.split(".")
                            while parts and tfile is None:
                                parts.pop()
                                tfile = self._py_module_file(".".join(parts), f["repo_id"]) if parts else None
                        if tfile is not None:
                            tsym = self.module_sym.get(tfile)
                    external = int(tfile is None and r["level"] == 0)
                else:
                    tfile = self._js_file(r["module"], r["file_id"])
                    if tfile is not None:
                        if r["name"] in (None, "*") or r["kind"] in ("export_all",):
                            tsym = self.module_sym.get(tfile)
                        else:
                            tsym = self._export_symbol(tfile, r["name"])
                    external = int(tfile is None and not r["module"].startswith("."))
                if (r["target_file_id"], r["target_symbol_id"], r["external"]) != (tfile, tsym, external):
                    changed = True
                r["target_file_id"], r["target_symbol_id"], r["external"] = tfile, tsym, external
            if not changed:
                break
        self.c.executemany("UPDATE import_edge SET target_file_id = ?, target_symbol_id = ?, external = ? WHERE id = ?",
                           [(r["target_file_id"], r["target_symbol_id"], r["external"], r["id"]) for r in rows])

    def _load_bindings(self) -> None:
        """Per file: local name -> ('symbol', id) | ('file', id) | ('external', dotted)."""
        self.bindings: dict[int, dict[str, tuple[str, object]]] = {}
        for fid, imps in self.imports_by_file.items():
            b: dict[str, tuple[str, object]] = {}
            lang = self.files[fid]["lang"]
            for r in imps:
                if not r["alias"] or r["kind"] in ("reexport", "export_all"):
                    continue
                if r["target_symbol_id"] and not (lang == "python" and r["kind"] == "import"):
                    sym = self.symbols.get(r["target_symbol_id"])
                    if sym and sym["kind"] == "module":
                        b[r["alias"]] = ("file", sym["file_id"])
                    else:
                        b[r["alias"]] = ("symbol", r["target_symbol_id"])
                elif lang == "python" and r["kind"] == "import":
                    # `import a.b` binds `a`; `import a.b as c` binds c -> a.b
                    head = r["module"].split(".")[0]
                    b[r["alias"]] = ("pymodule", r["alias"] if r["alias"] == head else r["module"])
                elif r["target_file_id"]:
                    b[r["alias"]] = ("file", r["target_file_id"])
                else:
                    b[r["alias"]] = ("external", f"{r['module']}.{r['name']}" if r["name"] else r["module"])
            self.bindings[fid] = b

    # ------------------------------------------------------------------ names
    def _class_member(self, cls_id: int, member: str, depth: int = 0) -> int | None:
        if depth > 8:
            return None
        hit = self.members.get(cls_id, {}).get(member)
        if hit is not None:
            return hit
        for base in self.bases.get(cls_id, []):
            hit = self._class_member(base, member, depth + 1)
            if hit is not None:
                return hit
        return None

    def _walk(self, start: int, rest: list[str]) -> tuple[int | None, float]:
        """Follow attribute parts from a symbol through class members / module namespaces."""
        cur = start
        conf = 1.0
        for part in rest:
            sym = self.symbols.get(cur)
            if sym is None:
                return None, 0.0
            if sym["kind"] == "module":
                nxt = self.by_file.get(sym["file_id"], {}).get(part)
                if nxt is None:
                    f = self.files[sym["file_id"]]
                    if f["lang"] == "python":
                        sub = self._py_module_file(f"{f['module']}.{part}", f["repo_id"])
                        if sub is not None:
                            nxt = self.module_sym.get(sub)
                    else:
                        nxt = self._export_symbol(sym["file_id"], part)
                if nxt is None:
                    return cur, conf * 0.6  # resolved the namespace, not the member
            elif sym["kind"] in ("class", "interface"):
                nxt = self._class_member(cur, part)
                if nxt is None:
                    return cur, conf * 0.6
            else:
                return cur, conf * 0.6
            cur = nxt
        return cur, conf

    def _scope_class(self, file_id: int, scope: str | None) -> int | None:
        if not scope:
            return None
        syms = self.by_file.get(file_id, {})
        parts = scope.split(".")
        while parts:
            q = ".".join(parts)
            sid = syms.get(q)
            if sid is not None and self.symbols[sid]["kind"] == "class":
                return sid
            parts.pop()
        return None

    def resolve_name(self, file_id: int, scope: str | None, name: str) -> tuple[int | None, float]:
        parts = name.split(".")
        head, rest = parts[0], parts[1:]
        syms = self.by_file.get(file_id, {})
        if head == "super":
            cls = self._scope_class(file_id, scope)
            if cls is None or not rest:
                return None, 0.0
            for base in self.bases.get(cls, []):
                member = self._class_member(base, rest[0])
                if member is not None:
                    return self._walk(member, rest[1:])[0], 0.9
            return None, 0.0
        if head in ("self", "cls", "this"):
            cls = self._scope_class(file_id, scope)
            if cls is None or not rest:
                return None, 0.0
            member = self._class_member(cls, rest[0])
            if member is None:
                return None, 0.0
            return self._walk(member, rest[1:])[0], 0.9
        if head == "?":
            return self._unique_method(file_id, parts[-1], 0.5)
        # enclosing scopes (nested definitions), innermost first
        if scope:
            sp = scope.split(".")
            while sp:
                q = ".".join(sp) + "." + head
                if q in syms and self.symbols[syms[q]]["kind"] in ("function", "class"):
                    return self._walk(syms[q], rest)
                sp.pop()
        if head in syms:
            return self._walk(syms[head], rest)
        b = self.bindings.get(file_id, {}).get(head)
        if b is not None:
            kind, target = b
            if kind == "symbol":
                return self._walk(int(target), rest)  # type: ignore[arg-type]
            if kind == "file":
                ms = self.module_sym.get(int(target))  # type: ignore[arg-type]
                return self._walk(ms, rest) if ms else (None, 0.0)
            if kind == "pymodule":
                repo = self.files[file_id]["repo_id"]
                full = str(target).split(".") + rest
                # longest module prefix
                best = None
                for k in range(len(full), 0, -1):
                    fid = self._py_module_file(".".join(full[:k]), repo)
                    if fid is not None:
                        best = (fid, full[k:])
                        break
                if best is None:
                    return None, 0.0
                ms = self.module_sym.get(best[0])
                return self._walk(ms, best[1]) if ms else (None, 0.0)
            return None, 0.0
        if rest and len(rest) == 1 and head not in GLOBAL_HEADS:
            # unknown receiver (local variable / parameter): unique method name heuristic
            return self._unique_method(file_id, rest[0], 0.4)
        return None, 0.0

    def _unique_method(self, file_id: int, name: str, conf: float) -> tuple[int | None, float]:
        if name in COMMON_METHODS:
            return None, 0.0
        is_py = self.files[file_id]["lang"] == "python"
        cands = [c for c in self.methods_by_name.get(name, [])
                 if (self.files[self.symbols[c]["file_id"]]["lang"] == "python") == is_py]
        if len(cands) == 1:
            return cands[0], conf
        repo = self.files[file_id]["repo_id"]
        same_repo = [c for c in cands if self.files[self.symbols[c]["file_id"]]["repo_id"] == repo]
        if len(same_repo) == 1:
            return same_repo[0], conf * 0.8
        return None, 0.0

    def _resolve_bases(self) -> None:
        self.bases: dict[int, list[int]] = {}
        for sid, sym in self.symbols.items():
            if sym["kind"] != "class":
                continue
            names = json.loads(sym["bases"] or "[]")
            out = []
            for bname in names:
                tid, _ = self.resolve_name(sym["file_id"], sym["parent"], bname)
                if tid is not None and tid != sid and self.symbols[tid]["kind"] in ("class", "interface"):
                    out.append(tid)
            if out:
                self.bases[sid] = out
        self.c.execute("DELETE FROM inherit_edge")
        self.c.executemany("INSERT OR IGNORE INTO inherit_edge(child_id, parent_id) VALUES (?, ?)",
                           [(c, p) for c, ps in sorted(self.bases.items()) for p in ps])

    def _resolve_refs(self) -> None:
        updates = []
        for r in self.c.execute("SELECT id, file_id, scope, name FROM ref"):
            tid, conf = self.resolve_name(r["file_id"], r["scope"], r["name"])
            updates.append((tid, conf if tid else None, r["id"]))
        self.c.executemany("UPDATE ref SET target_id = ?, confidence = ? WHERE id = ?", updates)

    def _build_calls(self) -> None:
        self.c.execute("DELETE FROM call_edge")
        rows = self.c.execute("SELECT file_id, scope, scope_id, name, kind, line, target_id, confidence FROM ref "
                              "WHERE kind IN ('call', 'new')").fetchall()
        out = []
        for r in rows:
            caller = r["scope_id"]
            if caller is None and r["scope"]:
                caller = self.by_file.get(r["file_id"], {}).get(r["scope"])
            if caller is None:
                caller = self.module_sym.get(r["file_id"])
            callee = r["target_id"]
            if callee is not None and self.symbols.get(callee, {}).get("kind") not in CALLABLE_KINDS:
                callee = None  # e.g. `PATTERN.test()` resolves the variable, not a callable
            out.append((r["file_id"], caller, callee, r["name"], r["kind"], r["line"],
                        r["confidence"] if callee is not None else None))
        self.c.executemany("INSERT INTO call_edge(file_id, caller_id, callee_id, callee_name, kind, line, confidence) "
                           "VALUES (?,?,?,?,?,?,?)", out)
        # refresh scope ids for all refs (they may have been inserted before their scope symbol existed)
        fix = []
        for r in self.c.execute("SELECT id, file_id, scope FROM ref WHERE scope IS NOT NULL AND scope_id IS NULL"):
            sid = self.by_file.get(r["file_id"], {}).get(r["scope"])
            if sid is not None:
                fix.append((sid, r["id"]))
        if fix:
            self.c.executemany("UPDATE ref SET scope_id = ? WHERE id = ?", fix)


def default_repo_name(root: str | Path) -> str:
    return Path(root).resolve().name


def identifier_terms(name: str) -> list[str]:
    return list(split_identifier(name))


__all__ = ["CodeIndex", "IndexStats", "Resolver", "iter_source_files", "module_name_for", "lang_for"]
