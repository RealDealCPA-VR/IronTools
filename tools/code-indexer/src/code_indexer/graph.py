"""Graph queries over the index: definitions, references, call graphs, dependencies, cycles, dead code."""
from __future__ import annotations

import json
import re
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

TEST_PATH_RE = re.compile(
    r"(^|/)(tests?|__tests__|spec)(/|$)|(^|/)test_[^/]*\.py$|_test\.(py|go)$|"
    r"\.(test|spec)\.[cm]?[jt]sx?$|Tests?\.(java|cs)$"
)
ENTRY_NAMES = {"main", "__main__", "setup", "cli", "run", "app", "init", "Main"}


@dataclass
class SymbolInfo:
    id: int
    name: str
    qualname: str
    kind: str
    repo: str
    path: str
    module: str
    line: int
    end_line: int
    signature: str = ""
    docstring: str = ""
    exported: bool = True

    @property
    def display(self) -> str:
        return self.qualname or self.module

    @property
    def location(self) -> str:
        return f"{self.repo}:{self.path}:{self.line}"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["display"] = self.display
        d["location"] = self.location
        return d


@dataclass
class ModuleInfo:
    file_id: int
    repo: str
    path: str
    module: str
    lang: str

    @property
    def label(self) -> str:
        return self.module

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Edge:
    src: int
    dst: int
    kind: str
    line: int = 0
    names: list[str] = field(default_factory=list)


_SYM_SQL = ("SELECT s.id, s.name, s.qualname, s.kind, s.line, s.end_line, s.signature, s.docstring, s.exported, "
            "f.path, f.module, r.name AS repo FROM symbol s JOIN file f ON f.id = s.file_id "
            "JOIN repo r ON r.id = f.repo_id")


def _sym(row) -> SymbolInfo:
    return SymbolInfo(id=row["id"], name=row["name"], qualname=row["qualname"], kind=row["kind"], repo=row["repo"],
                      path=row["path"], module=row["module"], line=row["line"], end_line=row["end_line"],
                      signature=row["signature"] or "", docstring=row["docstring"] or "", exported=bool(row["exported"]))


class Graph:
    """Read-only query layer over a :class:`~code_indexer.indexer.CodeIndex`."""

    def __init__(self, index):
        self.index = index
        self.c = index.conn

    # ------------------------------------------------------------------ lookup
    def symbol(self, sid: int) -> SymbolInfo | None:
        row = self.c.execute(_SYM_SQL + " WHERE s.id = ?", (sid,)).fetchone()
        return _sym(row) if row else None

    def symbols(self, ids: Iterable[int]) -> dict[int, SymbolInfo]:
        ids = list(dict.fromkeys(ids))
        out: dict[int, SymbolInfo] = {}
        for k in range(0, len(ids), 500):
            chunk = ids[k:k + 500]
            for row in self.c.execute(_SYM_SQL + f" WHERE s.id IN ({','.join('?' * len(chunk))})", chunk):
                out[row["id"]] = _sym(row)
        return out

    def find(self, spec: str, repo: str | None = None, kind: str | None = None) -> list[SymbolInfo]:
        """Resolve a user-supplied symbol spec.

        Accepted forms: ``qualname`` (``Cart.total``), bare ``name``, dotted Python path
        (``inventory.pricing.compute_order_total``), ``module:qualname`` / ``path:qualname``
        and ``repo:module:qualname``.
        """
        spec = spec.strip()
        cands: list[SymbolInfo] = []
        where, params = [], []
        if repo:
            where.append("r.name = ?")
            params.append(repo)
        if kind:
            where.append("s.kind = ?")
            params.append(kind)

        def run(cond: str, args: Sequence) -> list[SymbolInfo]:
            w = " AND ".join([cond] + where)
            rows = self.c.execute(_SYM_SQL + f" WHERE {w} ORDER BY r.name, f.path, s.line", (*args, *params)).fetchall()
            return [_sym(r) for r in rows]

        if ":" in spec:
            parts = spec.split(":")
            if len(parts) > 3:
                return []
            if len(parts) == 3:
                mid = parts[1].replace("\\", "/")
                cands = [s for s in run("s.qualname = ?", (parts[2],)) if s.repo == parts[0]
                         and mid in (s.module, s.path, _strip_ext(s.path))]
            else:
                left, right = parts[0].replace("\\", "/"), parts[1]
                if right == "":
                    cands = [s for s in run("s.kind = 'module'", ()) if left in (s.module, s.path, _strip_ext(s.path))]
                else:
                    cands = [s for s in run("s.qualname = ?", (right,)) if left in (s.module, s.path, _strip_ext(s.path), s.repo)]
            return cands
        norm_spec = spec.replace("\\", "/")
        cands = run("s.qualname = ? AND s.kind != 'module'", (spec,))
        if cands:
            return cands
        if "." in spec:
            pieces = spec.split(".")
            for k in range(len(pieces) - 1, 0, -1):
                mod, qual = ".".join(pieces[:k]), ".".join(pieces[k:])
                hits = [s for s in run("s.qualname = ?", (qual,)) if s.module == mod]
                if hits:
                    return hits
            hits = run("s.kind = 'module' AND f.module = ?", (spec,))
            if hits:
                return hits
        cands = run("s.name = ? AND s.kind != 'module'", (spec,))
        if cands:
            return cands
        return run("s.kind = 'module' AND (f.module = ? OR f.path = ?)", (norm_spec, norm_spec))

    # ------------------------------------------------------------------ definitions / references
    def definition(self, spec: str, repo: str | None = None) -> list[dict]:
        out = []
        for s in self.find(spec, repo):
            d = s.to_dict()
            d["bases"] = sorted(sym.display for (p,) in
                                self.c.execute("SELECT parent_id FROM inherit_edge WHERE child_id = ?", (s.id,))
                                if (sym := self.symbol(p)) is not None)
            d["subclasses"] = sorted(sym.display for (cid,) in
                                     self.c.execute("SELECT child_id FROM inherit_edge WHERE parent_id = ?", (s.id,))
                                     if (sym := self.symbol(cid)) is not None)
            d["members"] = [r["qualname"] for r in self.c.execute(
                "SELECT qualname FROM symbol s WHERE s.file_id = (SELECT file_id FROM symbol WHERE id = ?) "
                "AND s.parent = ? ORDER BY line", (s.id, s.qualname))] if s.kind in ("class", "struct", "interface", "trait", "enum") else []
            out.append(d)
        return out

    def references(self, sid: int) -> list[dict]:
        rows = self.c.execute(
            "SELECT r.name, r.kind, r.line, r.col, r.scope, r.confidence, f.path, rp.name AS repo FROM ref r "
            "JOIN file f ON f.id = r.file_id JOIN repo rp ON rp.id = f.repo_id WHERE r.target_id = ? "
            "ORDER BY rp.name, f.path, r.line, r.col", (sid,)).fetchall()
        out = [{"repo": r["repo"], "path": r["path"], "line": r["line"], "col": r["col"], "kind": r["kind"],
                "text": r["name"], "scope": r["scope"] or "<module>", "confidence": r["confidence"]} for r in rows]
        imps = self.c.execute(
            "SELECT i.line, i.raw, i.kind, i.alias, f.path, rp.name AS repo FROM import_edge i JOIN file f ON f.id = i.file_id "
            "JOIN repo rp ON rp.id = f.repo_id WHERE i.target_symbol_id = ? ORDER BY rp.name, f.path, i.line", (sid,)).fetchall()
        out += [{"repo": r["repo"], "path": r["path"], "line": r["line"], "col": 0, "kind": "import",
                 "text": f"{r['raw']} as {r['alias']}" if r["alias"] else r["raw"], "scope": "<module>", "confidence": 1.0}
                for r in imps]
        out.sort(key=lambda d: (d["repo"], d["path"], d["line"], d["col"]))
        return out

    # ------------------------------------------------------------------ call graph
    def _call_adj(self, reverse: bool) -> dict[int, list[tuple[int, int]]]:
        adj: dict[int, list[tuple[int, int]]] = {}
        for r in self.c.execute("SELECT caller_id, callee_id, line FROM call_edge WHERE callee_id IS NOT NULL "
                                "AND caller_id IS NOT NULL ORDER BY id"):
            a, b = (r["callee_id"], r["caller_id"]) if reverse else (r["caller_id"], r["callee_id"])
            adj.setdefault(a, []).append((b, r["line"]))
        return adj

    def _walk_calls(self, start: Sequence[int], depth: int, reverse: bool) -> list[dict]:
        adj = self._call_adj(reverse)
        seen = set(start)
        out = []
        frontier = deque((s, 0) for s in start)
        while frontier:
            node, d = frontier.popleft()
            if d >= depth:
                continue
            for nxt, line in adj.get(node, []):
                if nxt in seen:
                    continue
                seen.add(nxt)
                out.append({"id": nxt, "depth": d + 1, "via": node, "line": line})
                frontier.append((nxt, d + 1))
        infos = self.symbols([o["id"] for o in out] + [o["via"] for o in out])
        res = []
        for o in out:
            s = infos[o["id"]]
            v = infos.get(o["via"]) or self.symbol(o["via"])
            res.append({**s.to_dict(), "depth": o["depth"], "via": v.display if v else None, "call_line": o["line"]})
        return res

    def callers(self, ids: Sequence[int], depth: int = 1) -> list[dict]:
        return self._walk_calls(ids, depth, reverse=True)

    def callees(self, ids: Sequence[int], depth: int = 1, include_unresolved: bool = False) -> list[dict]:
        res = self._walk_calls(ids, depth, reverse=False)
        if include_unresolved and ids:
            q = ",".join("?" * len(ids))
            for r in self.c.execute(f"SELECT DISTINCT callee_name, line FROM call_edge WHERE callee_id IS NULL "
                                    f"AND caller_id IN ({q}) ORDER BY line", tuple(ids)):
                res.append({"display": r["callee_name"], "depth": 1, "unresolved": True, "call_line": r["line"],
                            "location": "", "kind": "external"})
        return res

    # ------------------------------------------------------------------ module graph
    def modules(self, repo: str | None = None) -> dict[int, ModuleInfo]:
        sql = "SELECT f.id, f.path, f.module, f.lang, r.name AS repo FROM file f JOIN repo r ON r.id = f.repo_id"
        args: tuple = ()
        if repo:
            sql += " WHERE r.name = ?"
            args = (repo,)
        return {r["id"]: ModuleInfo(r["id"], r["repo"], r["path"], r["module"], r["lang"])
                for r in self.c.execute(sql + " ORDER BY r.name, f.path", args)}

    def module_edges(self, repo: str | None = None, include_type_only: bool = True) -> dict[int, dict[int, Edge]]:
        mods = self.modules(repo)
        adj: dict[int, dict[int, Edge]] = {m: {} for m in mods}
        for r in self.c.execute("SELECT file_id, target_file_id, line, name, alias, kind FROM import_edge "
                                "WHERE target_file_id IS NOT NULL ORDER BY file_id, line"):
            a, b = r["file_id"], r["target_file_id"]
            if a == b or a not in mods or b not in mods:
                continue
            e = adj[a].get(b)
            if e is None:
                e = adj[a][b] = Edge(a, b, "import", r["line"])
            if r["name"] and r["name"] not in e.names:
                e.names.append(r["name"])
        return adj

    def find_module(self, spec: str, repo: str | None = None) -> list[ModuleInfo]:
        spec = spec.strip().replace("\\", "/")
        mods = self.modules(repo)
        r_spec = None
        if ":" in spec and spec.split(":", 1)[0] in {m.repo for m in mods.values()}:
            r_spec, spec = spec.split(":", 1)
        out = []
        for m in mods.values():
            if r_spec and m.repo != r_spec:
                continue
            if spec in (m.module, m.path, _strip_ext(m.path)):
                out.append(m)
        if not out:
            out = [m for m in mods.values() if (not r_spec or m.repo == r_spec) and
                   (m.module.endswith("." + spec) or _strip_ext(m.path).endswith("/" + spec))]
        return out

    def deps(self, file_ids: Sequence[int], depth: int = 1, reverse: bool = False, repo: str | None = None) -> list[dict]:
        adj = self.module_edges(repo)
        if reverse:
            radj: dict[int, dict[int, Edge]] = {m: {} for m in adj}
            for a, outs in adj.items():
                for b, e in outs.items():
                    radj.setdefault(b, {})[a] = e
            adj = radj
        mods = self.modules()
        seen = set(file_ids)
        out = []
        frontier = deque((f, 0) for f in file_ids)
        while frontier:
            node, d = frontier.popleft()
            if d >= depth:
                continue
            for nxt in sorted(adj.get(node, {}), key=lambda x: (mods[x].repo, mods[x].path)):
                if nxt in seen:
                    continue
                seen.add(nxt)
                e = adj[node][nxt]
                out.append({**mods[nxt].to_dict(), "depth": d + 1, "via": mods[node].module, "names": e.names,
                            "line": e.line})
                frontier.append((nxt, d + 1))
        return out

    def external_deps(self, file_ids: Sequence[int]) -> list[str]:
        if not file_ids:
            return []
        q = ",".join("?" * len(file_ids))
        rows = self.c.execute(f"SELECT DISTINCT module FROM import_edge WHERE external = 1 AND file_id IN ({q}) "
                              f"ORDER BY module", tuple(file_ids)).fetchall()
        return [r[0] for r in rows]

    def path(self, src: Sequence[int], dst: Sequence[int]) -> list[ModuleInfo] | None:
        """Shortest import path from any of ``src`` to any of ``dst`` (BFS)."""
        adj = self.module_edges()
        mods = self.modules()
        targets = set(dst)
        prev: dict[int, int | None] = {s: None for s in src}
        q = deque(src)
        while q:
            node = q.popleft()
            if node in targets:
                chain = []
                cur: int | None = node
                while cur is not None:
                    chain.append(mods[cur])
                    cur = prev[cur]
                return list(reversed(chain))
            for nxt in sorted(adj.get(node, {}), key=lambda x: (mods[x].repo, mods[x].path)):
                if nxt not in prev:
                    prev[nxt] = node
                    q.append(nxt)
        return None

    # ------------------------------------------------------------------ impact
    def impact(self, sym_ids: Sequence[int] = (), file_ids: Sequence[int] = (), depth: int = 5) -> dict:
        """What could break if these symbols/modules change: transitive callers, referencing
        symbols, subclasses and dependent modules."""
        affected_syms: dict[int, int] = {}
        frontier = deque((s, 0) for s in sym_ids)
        seen = set(sym_ids)
        # members of a changed class/struct/interface/trait count as changed
        for s in list(sym_ids):
            info = self.symbol(s)
            if info and info.kind in ("class", "struct", "interface", "trait"):
                for (mid,) in self.c.execute("SELECT id FROM symbol WHERE file_id = (SELECT file_id FROM symbol WHERE id = ?) "
                                             "AND parent = ?", (s, info.qualname)):
                    if mid not in seen:
                        seen.add(mid)
                        frontier.append((mid, 0))
        changed_files = set(file_ids)
        own_syms: set[int] = set()
        if file_ids:
            q = ",".join("?" * len(file_ids))
            for (sid,) in self.c.execute(f"SELECT id FROM symbol WHERE file_id IN ({q}) ORDER BY id", tuple(file_ids)):
                own_syms.add(sid)
                if sid not in seen:
                    seen.add(sid)
                    frontier.append((sid, 0))
        while frontier:
            node, d = frontier.popleft()
            if d >= depth:
                continue
            nexts = [r[0] for r in self.c.execute(
                "SELECT DISTINCT scope_id FROM ref WHERE target_id = ? AND scope_id IS NOT NULL", (node,))]
            nexts += [r[0] for r in self.c.execute("SELECT child_id FROM inherit_edge WHERE parent_id = ?", (node,))]
            for n in sorted(set(nexts)):
                if n not in seen:
                    seen.add(n)
                    affected_syms[n] = d + 1
                    frontier.append((n, d + 1))
        if own_syms:
            affected_syms = {k: v for k, v in affected_syms.items() if k not in own_syms}
        infos = self.symbols(affected_syms)
        sym_list = sorted(({**infos[s].to_dict(), "distance": d} for s, d in affected_syms.items() if s in infos),
                          key=lambda x: (x["distance"], x["repo"], x["path"], x["line"]))
        mod_ids = {self.c.execute("SELECT file_id FROM symbol WHERE id = ?", (s["id"],)).fetchone()[0] for s in sym_list}
        mods = self.modules()
        if changed_files:
            # a changed module affects every module that (transitively) imports it
            dependents = self.deps(sorted(changed_files), depth=depth, reverse=True)
        else:
            # a changed symbol affects the modules that import it or use it
            q = ",".join("?" * len(sym_ids)) if sym_ids else "NULL"
            importers = {r[0] for r in self.c.execute(
                f"SELECT DISTINCT file_id FROM import_edge WHERE target_symbol_id IN ({q})", tuple(sym_ids))}
            own = {r[0] for r in self.c.execute(f"SELECT file_id FROM symbol WHERE id IN ({q})", tuple(sym_ids))}
            dependents = [{**mods[f].to_dict(), "depth": 1} for f in sorted(importers | mod_ids) if f not in own]
        affected_modules = sorted({mods[m].module for m in mod_ids - changed_files} |
                                  {d["module"] for d in dependents})
        tests = sorted({mods[m].path for m in mod_ids | {d["file_id"] for d in dependents} if TEST_PATH_RE.search(mods[m].path)})
        return {"symbols": sym_list, "modules": affected_modules, "dependents": dependents, "tests": tests}

    # ------------------------------------------------------------------ cycles
    def cycles(self, repo: str | None = None) -> list[list[ModuleInfo]]:
        """Import cycles: strongly connected components (Tarjan) of size > 1 or with self-loops."""
        adj = self.module_edges(repo)
        mods = self.modules(repo)
        sccs = tarjan_scc({k: sorted(v) for k, v in adj.items()})
        out = []
        for comp in sccs:
            if len(comp) > 1 or (comp and comp[0] in adj.get(comp[0], {})):
                out.append(sorted((mods[i] for i in comp), key=lambda m: (m.repo, m.path)))
        out.sort(key=lambda c: (c[0].repo, c[0].path))
        return out

    def cycle_path(self, comp: Sequence[ModuleInfo]) -> list[ModuleInfo]:
        """A concrete cycle through the component, starting at its first member."""
        adj = self.module_edges()
        members = {m.file_id for m in comp}
        start = comp[0].file_id
        mods = {m.file_id: m for m in comp}
        prev: dict[int, int] = {}
        q = deque([start])
        while q:
            node = q.popleft()
            for nxt in sorted(adj.get(node, {})):
                if nxt not in members:
                    continue
                if nxt == start:
                    chain = [node]
                    while chain[-1] != start:
                        chain.append(prev[chain[-1]])
                    return [mods[i] for i in reversed(chain)] + [mods[start]]
                if nxt not in prev:
                    prev[nxt] = node
                    q.append(nxt)
        return list(comp)

    # ------------------------------------------------------------------ dead code
    def dead(self, repo: str | None = None, include_public: bool = False, include_tests: bool = False) -> list[SymbolInfo]:
        """Candidates for dead code: definitions nothing references.

        By default only *private* symbols are reported (Python ``_name`` that is not a dunder and
        not listed in ``__all__``; JS/TS top-level declarations that are not exported), because
        public API may be used from outside the indexed code.
        """
        referenced = {r[0] for r in self.c.execute(
            "SELECT DISTINCT r.target_id FROM ref r JOIN symbol s ON s.id = r.scope_id "
            "WHERE r.target_id IS NOT NULL AND (r.scope_id IS NULL OR r.scope_id != r.target_id)")}
        referenced |= {r[0] for r in self.c.execute(
            "SELECT DISTINCT target_id FROM ref WHERE target_id IS NOT NULL AND scope_id IS NULL")}
        referenced |= {r[0] for r in self.c.execute(
            "SELECT DISTINCT target_symbol_id FROM import_edge WHERE target_symbol_id IS NOT NULL")}
        referenced |= {r[0] for r in self.c.execute("SELECT parent_id FROM inherit_edge")}
        sql = _SYM_SQL.replace("SELECT s.id,", "SELECT s.decorators, s.parent, f.lang, f.all_names, s.id,")
        args: tuple = ()
        sql += " WHERE s.kind IN ('function', 'method', 'class', 'struct', 'variable')"
        if repo:
            sql += " AND r.name = ?"
            args = (repo,)
        out = []
        for row in self.c.execute(sql + " ORDER BY r.name, f.path, s.line", args):
            if row["id"] in referenced:
                continue
            if not include_tests and TEST_PATH_RE.search(row["path"]):
                continue
            name = row["name"]
            if name.startswith("__") and name.endswith("__"):
                continue
            if name == "constructor" and row["kind"] == "method" and row["lang"] != "python":
                continue
            if row["lang"] in ("java", "csharp") and row["kind"] == "method" and row["parent"] and name == row["parent"].split(".")[-1]:
                continue  # constructor
            if name in ENTRY_NAMES or name.startswith("test"):
                continue
            if json.loads(row["decorators"] or "[]"):
                continue  # registered via decorator (routes, fixtures, CLI commands ...)
            all_names = json.loads(row["all_names"]) if row["all_names"] else None
            if row["lang"] == "python":
                private = name.startswith("_") or (all_names is not None and row["parent"] is None and name not in all_names)
                if row["kind"] == "variable" and not private:
                    continue
                if row["kind"] == "method" and not name.startswith("_") and not include_public:
                    continue
            elif row["lang"] in ("javascript", "typescript"):
                if row["kind"] == "method":
                    private = name.startswith("#") or name.startswith("_")
                else:
                    private = not row["exported"] and row["parent"] is None
                if row["kind"] == "variable" and row["parent"] is not None:
                    continue
                if row["kind"] == "method" and not name.startswith(("_", "#")) and not include_public:
                    continue
            else:
                private = not row["exported"]
            if private or include_public:
                out.append(_sym(row))
        return out

    # ------------------------------------------------------------------ cross repo / stats
    def cross_repo(self) -> list[dict]:
        out = []
        for r in self.c.execute(
                "SELECT ra.name AS src_repo, fa.path AS src_path, i.line, i.raw, rb.name AS dst_repo, fb.path AS dst_path "
                "FROM import_edge i JOIN file fa ON fa.id = i.file_id JOIN repo ra ON ra.id = fa.repo_id "
                "JOIN file fb ON fb.id = i.target_file_id JOIN repo rb ON rb.id = fb.repo_id "
                "WHERE fa.repo_id != fb.repo_id ORDER BY ra.name, fa.path, i.line"):
            out.append({"kind": "import", **dict(r)})
        for r in self.c.execute(
                "SELECT ra.name AS src_repo, fa.path AS src_path, e.line, e.callee_name AS raw, rb.name AS dst_repo, "
                "fb.path AS dst_path FROM call_edge e JOIN file fa ON fa.id = e.file_id JOIN repo ra ON ra.id = fa.repo_id "
                "JOIN symbol s ON s.id = e.callee_id JOIN file fb ON fb.id = s.file_id JOIN repo rb ON rb.id = fb.repo_id "
                "WHERE fa.repo_id != fb.repo_id ORDER BY ra.name, fa.path, e.line"):
            out.append({"kind": "call", **dict(r)})
        return out

    def stats(self) -> dict:
        c = self.c
        one = lambda sql, *a: c.execute(sql, a).fetchone()[0]  # noqa: E731
        repos = []
        for r in c.execute("SELECT r.id, r.name, r.root, r.indexed_at, (SELECT count(*) FROM file f WHERE f.repo_id = r.id) AS files, "
                           "(SELECT count(*) FROM symbol s WHERE s.repo_id = r.id) AS symbols FROM repo r ORDER BY r.name"):
            repos.append({"name": r["name"], "root": r["root"], "files": r["files"], "symbols": r["symbols"]})
        refs_total = one("SELECT count(*) FROM ref")
        refs_resolved = one("SELECT count(*) FROM ref WHERE target_id IS NOT NULL")
        calls_total = one("SELECT count(*) FROM call_edge")
        calls_resolved = one("SELECT count(*) FROM call_edge WHERE callee_id IS NOT NULL")
        imports_total = one("SELECT count(*) FROM import_edge")
        imports_internal = one("SELECT count(*) FROM import_edge WHERE target_file_id IS NOT NULL")
        db_path = self.index.store.path
        db_bytes = 0
        if db_path != ":memory:" and not db_path.startswith("file:"):
            db = Path(db_path)
            if db.is_file():
                db_bytes = db.stat().st_size
            wal = Path(str(db_path) + "-wal")
            if wal.is_file():
                db_bytes += wal.stat().st_size
        return {
            "repos": repos,
            "files": one("SELECT count(*) FROM file"),
            "lines": one("SELECT coalesce(sum(lines), 0) FROM file"),
            "languages": {r[0]: r[1] for r in c.execute("SELECT lang, count(*) FROM file GROUP BY lang ORDER BY lang")},
            "symbols": one("SELECT count(*) FROM symbol"),
            "kinds": {r[0]: r[1] for r in c.execute("SELECT kind, count(*) FROM symbol GROUP BY kind ORDER BY kind")},
            "references": {"total": refs_total, "resolved": refs_resolved},
            "calls": {"total": calls_total, "resolved": calls_resolved},
            "imports": {"total": imports_total, "internal": imports_internal,
                        "external": one("SELECT count(*) FROM import_edge WHERE external = 1")},
            "inheritance_edges": one("SELECT count(*) FROM inherit_edge"),
            "parse_errors": [f"{r[0]}: {r[1]}" for r in c.execute("SELECT path, error FROM file WHERE error IS NOT NULL")],
            "fts5": bool(self.index.store.fts),
            "embedder": self.index.store.get_meta("embedder"),
            "db_bytes": db_bytes,
        }

    # ------------------------------------------------------------------ export
    def export(self, kind: str = "modules", fmt: str = "dot", repo: str | None = None, focus: Sequence[int] = (),
               depth: int = 2) -> str:
        nodes, edges = self.subgraph(kind, repo, focus, depth)
        if fmt == "json":
            return json.dumps({"kind": kind, "nodes": nodes, "edges": edges}, indent=2)
        if fmt == "mermaid":
            return to_mermaid(nodes, edges)
        if fmt == "dot":
            return to_dot(nodes, edges, name=kind)
        raise ValueError(f"unknown format {fmt!r} (dot, mermaid, json)")

    def subgraph(self, kind: str, repo: str | None, focus: Sequence[int], depth: int) -> tuple[list[dict], list[dict]]:
        if kind == "modules":
            mods = self.modules(repo)
            adj = self.module_edges(repo)
            keep = _neighbourhood(adj, focus, depth) if focus else set(mods)
            multi = len({m.repo for m in mods.values()}) > 1
            nodes = [{"id": f"m{m.file_id}", "label": f"{m.repo}:{m.module}" if multi else m.module, "repo": m.repo,
                      "group": m.repo, "path": m.path} for m in mods.values() if m.file_id in keep]
            edges = [{"src": f"m{a}", "dst": f"m{b}", "label": ", ".join(e.names[:3])}
                     for a in sorted(adj) if a in keep for b, e in sorted(adj[a].items()) if b in keep]
            return nodes, edges
        if kind == "calls":
            adj2: dict[int, dict[int, Edge]] = {}
            for r in self.c.execute("SELECT caller_id, callee_id, line FROM call_edge WHERE callee_id IS NOT NULL "
                                    "AND caller_id IS NOT NULL"):
                adj2.setdefault(r[0], {}).setdefault(r[1], Edge(r[0], r[1], "call", r[2]))
            ids = set(adj2) | {b for v in adj2.values() for b in v}
            keep = _neighbourhood(adj2, focus, depth) if focus else ids
            infos = self.symbols(sorted(keep))
            keep = {k for k in keep if k in infos}
            if repo:
                keep = {k for k in keep if infos[k].repo == repo}
            nodes = [{"id": f"s{i}", "label": infos[i].display, "repo": infos[i].repo, "group": infos[i].module,
                      "kind": infos[i].kind, "path": infos[i].path, "line": infos[i].line}
                     for i in sorted(keep, key=lambda x: (infos[x].repo, infos[x].path, infos[x].line))]
            edges = [{"src": f"s{a}", "dst": f"s{b}", "label": ""} for a in sorted(adj2) if a in keep
                     for b in sorted(adj2[a]) if b in keep and a != b]
            return nodes, edges
        if kind == "classes":
            pairs = [(r[0], r[1]) for r in self.c.execute("SELECT child_id, parent_id FROM inherit_edge")]
            ids = {i for p in pairs for i in p}
            if focus:
                adj3: dict[int, dict[int, Edge]] = {}
                for a, b in pairs:
                    adj3.setdefault(a, {})[b] = Edge(a, b, "inherits")
                    adj3.setdefault(b, {})[a] = Edge(b, a, "inherits")
                ids = _neighbourhood(adj3, focus, depth)
            infos = self.symbols(sorted(ids))
            if repo:
                ids = {i for i in ids if i in infos and infos[i].repo == repo}
            nodes = [{"id": f"s{i}", "label": infos[i].display, "repo": infos[i].repo, "group": infos[i].module,
                      "kind": infos[i].kind} for i in sorted(ids) if i in infos]
            edges = [{"src": f"s{a}", "dst": f"s{b}", "label": "extends"} for a, b in sorted(pairs) if a in ids and b in ids]
            return nodes, edges
        raise ValueError(f"unknown graph kind {kind!r} (modules, calls, classes)")


# ----------------------------------------------------------------------------------------
# algorithms and renderers
# ----------------------------------------------------------------------------------------

def tarjan_scc(adj: dict[int, Sequence[int]]) -> list[list[int]]:
    """Iterative Tarjan strongly-connected components. Deterministic for sorted adjacency."""
    index_of: dict[int, int] = {}
    low: dict[int, int] = {}
    on_stack: set[int] = set()
    stack: list[int] = []
    result: list[list[int]] = []
    counter = 0
    nodes = sorted(set(adj) | {w for vs in adj.values() for w in vs})
    for root in nodes:
        if root in index_of:
            continue
        work: list[tuple[int, int]] = [(root, 0)]
        while work:
            v, i = work.pop()
            if i == 0:
                index_of[v] = low[v] = counter
                counter += 1
                stack.append(v)
                on_stack.add(v)
            succ = list(adj.get(v, ()))
            recurse = False
            while i < len(succ):
                w = succ[i]
                i += 1
                if w not in index_of:
                    work.append((v, i))
                    work.append((w, 0))
                    recurse = True
                    break
                if w in on_stack:
                    low[v] = min(low[v], index_of[w])
            if recurse:
                continue
            if low[v] == index_of[v]:
                comp = []
                while True:
                    w = stack.pop()
                    on_stack.discard(w)
                    comp.append(w)
                    if w == v:
                        break
                result.append(sorted(comp))
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[v])
    return result


def _neighbourhood(adj: dict[int, dict[int, Edge]], focus: Sequence[int], depth: int) -> set[int]:
    radj: dict[int, set[int]] = {}
    for a, outs in adj.items():
        for b in outs:
            radj.setdefault(b, set()).add(a)
    keep = set(focus)
    frontier = list(focus)
    for _ in range(depth):
        nxt = []
        for n in frontier:
            for m in list(adj.get(n, {})) + sorted(radj.get(n, ())):
                if m not in keep:
                    keep.add(m)
                    nxt.append(m)
        frontier = nxt
    return keep


def _dot_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "").replace("\n", "\\n")


def to_dot(nodes: list[dict], edges: list[dict], name: str = "G") -> str:
    lines = [f'digraph "{_dot_escape(name)}" {{', "  rankdir=LR;", '  node [shape=box, fontname="Helvetica"];']
    groups: dict[str, list[dict]] = {}
    for n in nodes:
        groups.setdefault(n.get("repo") or "", []).append(n)
    multi = len(groups) > 1
    for gi, (g, members) in enumerate(sorted(groups.items())):
        indent = "  "
        if multi:
            lines.append(f'  subgraph "cluster_{gi}" {{')
            lines.append(f'    label="{_dot_escape(g)}";')
            indent = "    "
        for n in members:
            lines.append(f'{indent}"{n["id"]}" [label="{_dot_escape(n["label"])}"];')
        if multi:
            lines.append("  }")
    for e in edges:
        label = f' [label="{_dot_escape(e["label"])}"]' if e.get("label") else ""
        lines.append(f'  "{e["src"]}" -> "{e["dst"]}"{label};')
    lines.append("}")
    return "\n".join(lines) + "\n"


def _mermaid_label(s: str) -> str:
    return s.replace('"', "'").replace("<", "&lt;").replace(">", "&gt;").replace("\r", "").replace("\n", " ")


def to_mermaid(nodes: list[dict], edges: list[dict]) -> str:
    lines = ["graph LR"]
    groups: dict[str, list[dict]] = {}
    for n in nodes:
        groups.setdefault(n.get("repo") or "", []).append(n)
    multi = len(groups) > 1
    for gi, (g, members) in enumerate(sorted(groups.items())):
        indent = "  "
        if multi:
            lines.append(f'  subgraph g{gi}["{_mermaid_label(g)}"]')
            indent = "    "
        for n in members:
            lines.append(f'{indent}{n["id"]}["{_mermaid_label(n["label"])}"]')
        if multi:
            lines.append("  end")
    for e in edges:
        if e.get("label"):
            lines.append(f'  {e["src"]} -->|"{_mermaid_label(e["label"])}"| {e["dst"]}')
        else:
            lines.append(f'  {e["src"]} --> {e["dst"]}')
    return "\n".join(lines) + "\n"


def _strip_ext(path: str) -> str:
    for ext in (".d.ts", ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".go", ".rs", ".java", ".cs"):
        if path.endswith(ext):
            return path[: -len(ext)]
    return path
