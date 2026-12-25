from __future__ import annotations

import json
from pathlib import Path

import pytest

from code_indexer import CodeIndex, Graph
from code_indexer.embeddings import HashedEmbedding, cosine, pack, unpack
from code_indexer.store import fts5_available

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def q(idx, sql, *args):
    return idx.conn.execute(sql, args).fetchall()


def target_of(idx, path, name):
    rows = q(idx, "SELECT s.qualname FROM ref r JOIN file f ON f.id = r.file_id LEFT JOIN symbol s ON s.id = r.target_id "
                  "WHERE f.path = ? AND r.name = ?", path, name)
    return [r[0] for r in rows]


def test_index_examples_counts_and_languages(example_index):
    st = Graph(example_index).stats()
    assert {r["name"] for r in st["repos"]} == {"inventory_py", "storefront_ts"}
    assert st["languages"] == {"javascript": 1, "python": 7, "typescript": 6}
    assert st["kinds"]["class"] >= 6 and st["kinds"]["interface"] == 1
    assert st["parse_errors"] == []
    assert st["references"]["resolved"] / st["references"]["total"] > 0.7


def test_import_resolution_python_and_js(example_index):
    rows = q(example_index, "SELECT f.path, i.module, i.name, tf.path AS tpath, s.qualname FROM import_edge i "
                            "JOIN file f ON f.id = i.file_id LEFT JOIN file tf ON tf.id = i.target_file_id "
                            "LEFT JOIN symbol s ON s.id = i.target_symbol_id")
    by = {(r["path"], r["name"]): (r["tpath"], r["qualname"]) for r in rows}
    assert by[("inventory/service.py", "compute_order_total")] == ("inventory/pricing.py", "compute_order_total")
    assert by[("inventory/models.py", "pricing")] == ("inventory/pricing.py", "")  # module import -> module symbol
    assert by[("src/format.js", "roundCents")] == ("src/pricing.ts", "roundCents")  # require() destructuring
    assert by[("src/index.ts", "calculateCartTotal")] == ("src/pricing.ts", "calculateCartTotal")  # re-export
    ext = {r["module"] for r in q(example_index, "SELECT module FROM import_edge WHERE external = 1")}
    assert ext == {"dataclasses"}


def test_reference_resolution_through_imports_self_super_and_types(example_index):
    assert target_of(example_index, "inventory/models.py", "pricing.round_cents") == ["round_cents"]
    assert "InventoryStore.get_item" in target_of(example_index, "inventory/storage.py", "self.get_item")
    assert target_of(example_index, "inventory/storage.py", "super.add_item") == ["InventoryStore.add_item"]
    assert target_of(example_index, "inventory/service.py", "InventoryStore.add_item") == ["InventoryStore.add_item"]
    assert target_of(example_index, "src/api.ts", "Cart.addItem") == ["Cart.addItem"]
    assert target_of(example_index, "src/wishlist.ts", "this.items") == ["Cart.items"]  # inherited member


def test_inheritance_edges(example_index):
    rows = q(example_index, "SELECT c.qualname, p.qualname FROM inherit_edge e JOIN symbol c ON c.id = e.child_id "
                            "JOIN symbol p ON p.id = e.parent_id ORDER BY 1")
    assert [tuple(r) for r in rows] == [("AuditedStore", "InventoryStore"), ("WishList", "Cart")]


def test_incremental_reindex_only_changed_files(examples_copy, workdir):
    py = examples_copy / "inventory_py"
    with CodeIndex(workdir / "i.db") as idx:
        first = idx.index([py])
        assert first.added == 7 and first.unchanged == 0
        again = idx.index([py])
        assert (again.added, again.updated, again.removed, again.unchanged) == (0, 0, 0, 7)

        (py / "inventory" / "util.py").write_text('def format_money(a):\n    """Changed."""\n    return str(a)\n',
                                                  encoding="utf-8")
        (py / "scripts" / "report.py").unlink()
        (py / "inventory" / "extra.py").write_text("from .util import format_money\n\n\ndef shout():\n"
                                                   "    return format_money(1)\n", encoding="utf-8")
        st = idx.index([py])
        assert (st.added, st.updated, st.removed, st.unchanged) == (1, 1, 1, 5)
        paths = {r[0] for r in q(idx, "SELECT path FROM file")}
        assert "scripts/report.py" not in paths and "inventory/extra.py" in paths
        # stale symbols of the deleted file are gone, references re-resolved
        assert not q(idx, "SELECT 1 FROM symbol WHERE qualname = 'main'")
        assert q(idx, "SELECT docstring FROM symbol WHERE qualname = 'format_money'")[0][0] == "Changed."
        assert target_of(idx, "inventory/extra.py", "format_money") == ["format_money"]
        # _unused_helper disappeared with the rewrite
        assert not q(idx, "SELECT 1 FROM symbol WHERE name = '_unused_helper'")
        full = idx.index([py], full=True)
        assert full.updated == 7


def test_named_repos_remove_and_excludes(examples_copy, workdir):
    with CodeIndex(workdir / "i.db") as idx:
        idx.index([(examples_copy / "inventory_py", "inv"), (examples_copy / "storefront_ts", "shop")],
                  excludes=["scripts/*"])
        repos = {r[0] for r in q(idx, "SELECT name FROM repo")}
        assert repos == {"inv", "shop"}
        assert not q(idx, "SELECT 1 FROM file WHERE path LIKE 'scripts/%'")
        assert idx.remove_repo("shop")
        assert not idx.remove_repo("shop")
        assert {r[0] for r in q(idx, "SELECT name FROM repo")} == {"inv"}
        assert not q(idx, "SELECT 1 FROM symbol WHERE name = 'Cart'")


def test_skips_vendor_dirs_and_missing_root(make_repo, workdir):
    root = make_repo("r", {"a.py": "def a():\n    pass\n", "node_modules/x/index.js": "function x() {}\n",
                           ".venv/lib/y.py": "def y(): pass\n", "build/z.py": "def z(): pass\n"})
    with CodeIndex(workdir / "i.db") as idx:
        idx.index([root])
        assert [r[0] for r in q(idx, "SELECT path FROM file")] == ["a.py"]
        with pytest.raises(FileNotFoundError):
            idx.index([workdir / "does-not-exist"])


def test_cross_repo_python_and_js_package_edges(make_repo, workdir):
    lib = make_repo("corelib", {"corelib/__init__.py": "", "corelib/money.py": "def to_cents(x):\n    return int(x * 100)\n"})
    app = make_repo("app", {"app/main.py": "from corelib.money import to_cents\n\n\ndef run():\n    return to_cents(1.5)\n"})
    ui = make_repo("ui-kit", {"package.json": json.dumps({"name": "@acme/ui-kit", "main": "src/index.js"}),
                              "src/index.js": "export function button(label) { return label; }\n"})
    web = make_repo("web", {"src/page.ts": "import { button } from '@acme/ui-kit';\nexport function page() { return button('ok'); }\n"})
    with CodeIndex(workdir / "i.db") as idx:
        idx.index([lib, app, ui, web])
        edges = Graph(idx).cross_repo()
        kinds = {(e["kind"], e["src_repo"], e["dst_repo"]) for e in edges}
        assert ("import", "app", "corelib") in kinds
        assert ("call", "app", "corelib") in kinds
        assert ("import", "web", "ui-kit") in kinds
        assert ("call", "web", "ui-kit") in kinds


def test_fts_fallback_gives_same_search_results(workdir):
    from code_indexer import Searcher

    roots = [EXAMPLES / "inventory_py", EXAMPLES / "storefront_ts"]
    with CodeIndex(workdir / "a.db", use_fts=False) as plain:
        plain.index(roots)
        assert plain.store.fts is False
        res_plain = [h.qualname for h in Searcher(plain).search("discount coupon", limit=5)]
    if fts5_available(__import__("sqlite3").connect(":memory:")):
        with CodeIndex(workdir / "b.db") as fts:
            fts.index(roots)
            assert fts.store.fts is True
            res_fts = [h.qualname for h in Searcher(fts).search("discount coupon", limit=5)]
        assert res_fts == res_plain
    assert res_plain[0] == "applyCoupon"


def test_embedding_provider_change_resets_vectors(workdir):
    class Tiny:
        name = "tiny-8"
        dim = 8

        def embed(self, texts):
            return [[float(len(t) % (i + 2)) for i in range(8)] for t in texts]

    with CodeIndex(workdir / "i.db") as idx:
        idx.index([EXAMPLES / "inventory_py"])
        n = q(idx, "SELECT count(*) FROM embedding")[0][0]
        assert n > 0
    with CodeIndex(workdir / "i.db", embedder=Tiny()) as idx:
        assert q(idx, "SELECT count(*) FROM embedding")[0][0] == 0
        idx.index([EXAMPLES / "inventory_py"], full=True)
        blob = q(idx, "SELECT vec FROM embedding LIMIT 1")[0][0]
        assert len(unpack(blob)) == 8
        assert idx.store.get_meta("embedder") == "tiny-8"


def test_hashed_embedding_is_deterministic_and_semantic():
    e = HashedEmbedding(128)
    a, b, c = e.embed(["calculateCartTotal total price", "calculate_cart_total", "open socket connection"])
    assert e.embed(["calculateCartTotal total price"])[0] == a
    assert abs(sum(x * x for x in a) - 1.0) < 1e-9
    assert cosine(a, b) > cosine(a, c)
    assert unpack(pack(a)) == pytest.approx(a, abs=1e-6)
    assert cosine([1.0, 0.0], [1.0, 0.0, 0.0]) == 0.0


def test_empty_repo_bom_binary_and_windows_excludes(make_repo, examples_copy, workdir):
    empty = workdir / "empty_repo"
    empty.mkdir()
    with CodeIndex(workdir / "empty.db") as idx:
        st = idx.index([empty])
        assert st.added == 0 and st.symbols == 0
        assert Graph(idx).cycles() == [] and Graph(idx).dead() == []
        assert Graph(idx).stats()["files"] == 0

    mixed = workdir / "mixed"
    mixed.mkdir()
    (mixed / "bom.py").write_bytes(b"\xef\xbb\xbfdef greet():\n    return 'hi'\n")
    (mixed / "binary.js").write_bytes(b"\x00\x01\x02PNG\x00data" * 50)
    with CodeIndex(workdir / "mixed.db") as idx:
        st = idx.index([mixed])
        assert st.errors == []
        assert [r[0] for r in q(idx, "SELECT path FROM file")] == ["bom.py"]

    with CodeIndex(workdir / "excl.db") as idx:
        idx.index([examples_copy / "inventory_py"], excludes=[r"scripts\*"])
        assert not q(idx, "SELECT 1 FROM file WHERE path LIKE 'scripts/%'")


def test_js_root_dot_import_and_multihop_reexport(make_repo, workdir):
    root = make_repo("jsmod", {
        "index.ts": "export function rootFn() { return 1; }\n",
        "use_root.ts": "import { rootFn } from '.';\nexport function run() { return rootFn(); }\n",
        "a.ts": "export function origin() { return 42; }\n",
        "b.ts": "import { origin } from './a';\nexport { origin };\n",
        "c.ts": "import { origin } from './b';\nexport { origin };\n",
        "d.ts": "import { origin } from './c';\nexport function leaf() { return origin(); }\n",
    })
    with CodeIndex(workdir / "i.db") as idx:
        idx.index([root])
        assert target_of(idx, "use_root.ts", "rootFn") == ["rootFn"]
        assert target_of(idx, "d.ts", "origin") == ["origin"]


def test_incremental_backfills_embeddings_double_close_and_strict_cleanup(workdir):
    import shutil
    import tempfile

    class Tiny:
        name = "tiny-6"
        dim = 6

        def embed(self, texts):
            return [[float((len(t) + i) % 5) for i in range(6)] for t in texts]

    td = Path(tempfile.mkdtemp(prefix="ci-strict-"))
    db = td / "i.db"
    idx = CodeIndex(db)
    idx.index([EXAMPLES / "inventory_py"])
    idx.close()
    idx.close()  # idempotent

    with CodeIndex(db, embedder=Tiny()) as idx2:
        assert q(idx2, "SELECT count(*) FROM embedding")[0][0] == 0
        # incremental re-index (full=False) still backfills embeddings for unchanged files
        st = idx2.index([EXAMPLES / "inventory_py"], full=False)
        assert st.unchanged == 7
        assert q(idx2, "SELECT count(*) FROM embedding")[0][0] == st.symbols
        assert len(unpack(q(idx2, "SELECT vec FROM embedding LIMIT 1")[0][0])) == 6

    with CodeIndex(db, read_only=True) as ro:
        assert ro.store.get_meta("embedder") == "tiny-6"
        assert q(ro, "SELECT count(*) FROM embedding")[0][0] > 0

    # strict removal fails on Windows if any SQLite handle leaked
    shutil.rmtree(td, ignore_errors=False)


def test_index_validates_roots_atomically_rejects_duplicate_names_and_supports_memory(make_repo, workdir):
    a = make_repo("a/app", {"x.py": "def x():\n    pass\n"})
    b = make_repo("b/app", {"y.py": "def y():\n    pass\n"})
    with CodeIndex(workdir / "i.db") as idx:
        with pytest.raises(FileNotFoundError):
            idx.index([a, workdir / "does-not-exist"])
        assert q(idx, "SELECT count(*) FROM repo")[0][0] == 0
        with pytest.raises(ValueError):
            idx.index([a, b])

    with CodeIndex(":memory:") as mem:
        mem.index([a])
        st = Graph(mem).stats()
        assert st["files"] == 1 and st["db_bytes"] == 0
