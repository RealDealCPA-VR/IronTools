from __future__ import annotations

import json

import pytest

from code_indexer import Graph, Searcher, tarjan_scc
from code_indexer.graph import to_dot, to_mermaid


# ---------------------------------------------------------------------------- search

@pytest.mark.parametrize("query, expected", [
    ("compute order total", "compute_order_total"),
    ("price including tax", "Item.price_with_tax"),
    ("shopping basket", "Cart"),                       # synonym: basket -> cart
    ("remove product from cart", "Cart.removeItem"),
    ("low stock reorder threshold", "StockLevel.is_low"),
    ("coupon discount code", "applyCoupon"),
    ("fetch inventory over http", "fetchInventory"),
    ("calculating cart totals", "calculateCartTotal"),  # stemming + identifier splitting
    ("wish list move to cart", "WishList.moveToCart"),
])
def test_search_top_hit(example_index, query, expected):
    hits = Searcher(example_index).search(query, limit=3)
    assert hits and hits[0].qualname == expected, [h.qualname for h in hits]


def test_search_hits_have_snippets_locations_and_are_deterministic(example_index):
    s = Searcher(example_index)
    a = s.search("round money to cents", limit=5)
    b = s.search("round money to cents", limit=5)
    assert [h.to_dict() for h in a] == [h.to_dict() for h in b]
    top = a[0]
    assert top.name in ("round_cents", "roundCents")
    assert top.snippet and top.snippet[0][0] == top.line
    assert top.location.endswith(f":{top.line}")
    assert "cent" in top.matched
    assert top.score >= a[-1].score


def test_search_filters_kind_repo_lang(example_index):
    s = Searcher(example_index)
    hits = s.search("cart", kinds=["method"], limit=20)
    assert hits and all(h.kind == "method" for h in hits)
    hits = s.search("total", repo="inventory_py", limit=20)
    assert hits and all(h.repo == "inventory_py" for h in hits)
    hits = s.search("price", lang="javascript", limit=20)
    assert hits and all(h.path.endswith(".js") for h in hits)


def test_search_synonyms_toggle_and_lexical_only(example_index):
    s = Searcher(example_index)
    with_syn = [h.qualname for h in s.search("basket", limit=5, alpha=0)]
    assert "Cart" in with_syn
    assert s.search("basket", limit=5, alpha=0, use_synonyms=False)[0].qualname == "Cart"  # docstring says basket
    assert s.search("zzqx unknownword", alpha=0) == []


def test_vector_component_finds_paraphrase_without_lexical_overlap(example_index):
    hits = Searcher(example_index).search("calc_cart_totl", limit=5, alpha=1.0)
    assert "calculateCartTotal" in [h.qualname for h in hits]


def test_field_boosts_are_configurable(example_index):
    plain = Searcher(example_index).search("checkout", limit=5, alpha=0)
    doc_heavy = Searcher(example_index, boosts={"name_t": 0.1, "doc_t": 5.0}).search("checkout", limit=5, alpha=0)
    assert plain[0].qualname == "checkout"
    assert [h.qualname for h in plain] != [h.qualname for h in doc_heavy]


# ---------------------------------------------------------------------------- graph

def test_tarjan_scc_unit():
    adj = {1: [2], 2: [3], 3: [1, 4], 4: [5], 5: [4], 6: [6], 7: []}
    comps = sorted(tarjan_scc(adj))
    assert [1, 2, 3] in comps and [4, 5] in comps and [6] in comps and [7] in comps


def test_tarjan_scc_handles_deep_chains_without_recursion():
    n = 5000
    adj = {i: [i + 1] for i in range(n)}
    adj[n] = [0]
    comps = tarjan_scc(adj)
    assert len(comps) == 1 and len(comps[0]) == n + 1


def test_find_symbol_spec_forms(example_index):
    g = Graph(example_index)
    assert [s.qualname for s in g.find("Cart.total")] == ["Cart.total"]
    assert [s.qualname for s in g.find("inventory.pricing.round_cents")] == ["round_cents"]
    assert [s.qualname for s in g.find("src/cart:Cart")] == ["Cart"]
    assert [s.qualname for s in g.find("inventory_py:inventory.storage:InventoryStore")] == ["InventoryStore"]
    assert [s.kind for s in g.find("inventory.pricing")] == ["module"]
    assert {s.qualname for s in g.find("add_item")} == {"InventoryStore.add_item", "AuditedStore.add_item"}
    assert g.find("add_item", repo="storefront_ts") == []
    assert g.find("nope_nothing") == []


def test_definition_details(example_index):
    d = Graph(example_index).definition("InventoryStore")[0]
    assert d["kind"] == "class" and d["subclasses"] == ["AuditedStore"]
    assert "InventoryStore.add_item" in d["members"]
    d = Graph(example_index).definition("WishList")[0]
    assert d["bases"] == ["Cart"]


def test_references_include_imports_and_calls(example_index):
    g = Graph(example_index)
    refs = g.references(g.find("compute_order_total")[0].id)
    kinds = {(r["path"], r["kind"]) for r in refs}
    assert ("inventory/service.py", "import") in kinds
    assert ("inventory/service.py", "call") in kinds
    assert ("inventory/__init__.py", "import") in kinds


def test_callers_and_callees_transitive(example_index):
    g = Graph(example_index)
    rc = [s.id for s in g.find("round_cents")]
    d1 = {c["display"] for c in g.callers(rc, 1)}
    assert d1 == {"Item.price_with_tax", "apply_discount", "compute_order_total"}
    d3 = {c["display"]: c["depth"] for c in g.callers(rc, 3)}
    assert d3["checkout"] == 2
    callees = g.callees([s.id for s in g.find("Cart.total")], 2, include_unresolved=False)
    names = {c["display"]: c["depth"] for c in callees}
    assert names == {"calculateCartTotal": 1, "applyCoupon": 1, "roundCents": 2}
    unresolved = g.callees([s.id for s in g.find("checkout")], 1, include_unresolved=True)
    assert any(c.get("unresolved") and c["display"] == "?.append" for c in unresolved)


def test_deps_reverse_deps_path_and_externals(example_index):
    g = Graph(example_index)
    report = [m.file_id for m in g.find_module("scripts.report")]
    direct = {d["module"] for d in g.deps(report, 1)}
    assert direct == {"inventory.models", "inventory.service", "inventory.storage", "inventory.util"}
    deep = {d["module"]: d["depth"] for d in g.deps(report, 3)}
    assert deep["inventory.pricing"] == 2
    pricing = [m.file_id for m in g.find_module("src/pricing")]
    assert {d["module"] for d in g.deps(pricing, 1, reverse=True)} == {"src", "src/cart", "src/discounts", "src/format"}
    chain = g.path([m.file_id for m in g.find_module("src/api")], pricing)
    assert [m.module for m in chain] == ["src/api", "src/cart", "src/pricing"]
    assert g.path(pricing, [m.file_id for m in g.find_module("src/api")]) is None
    assert g.external_deps([m.file_id for m in g.find_module("inventory.models")]) == ["dataclasses"]
    assert [m.module for m in g.find_module("pricing")] == ["inventory.pricing", "src/pricing"]


def test_cycles_detect_planted_cycles(example_index):
    g = Graph(example_index)
    cycles = g.cycles()
    assert [[m.module for m in c] for c in cycles] == [["inventory.models", "inventory.pricing"],
                                                       ["src/cart", "src/discounts"]]
    assert [m.module for m in g.cycle_path(cycles[1])] == ["src/cart", "src/discounts", "src/cart"]
    assert g.cycles(repo="storefront_ts")[0][0].repo == "storefront_ts"


def test_dead_code_candidates(example_index):
    g = Graph(example_index)
    dead = {s.qualname for s in g.dead()}
    assert dead == {"_legacy_price", "_unused_helper", "unusedHelper"}
    public = {s.qualname for s in g.dead(include_public=True)}
    assert dead < public
    assert "fetchInventory" in public  # exported but unused inside the index
    assert "checkout" not in public    # referenced from __init__ import
    assert {s.qualname for s in g.dead(repo="storefront_ts")} == {"unusedHelper"}


def test_dead_code_respects_decorators_dunder_all_and_tests(make_repo, workdir):
    from code_indexer import CodeIndex

    root = make_repo("r", {
        "pkg/__init__.py": "",
        "pkg/mod.py": ("__all__ = ['api']\n\n\ndef api():\n    pass\n\n\ndef not_exported():\n    pass\n\n\n"
                       "@register\ndef _hook():\n    pass\n\n\ndef _recursive(n):\n    return _recursive(n - 1) if n else 0\n"),
        "tests/test_mod.py": "def _helper_in_tests():\n    pass\n",
    })
    with CodeIndex(workdir / "i.db") as idx:
        idx.index([root])
        g = Graph(idx)
        dead = {s.qualname for s in g.dead()}
        assert dead == {"not_exported", "_recursive"}
        assert "_helper_in_tests" in {s.qualname for s in g.dead(include_tests=True)}


def test_impact_of_symbol_and_module(example_index):
    g = Graph(example_index)
    res = g.impact([s.id for s in g.find("calculateCartTotal")])
    assert [(s["display"], s["distance"]) for s in res["symbols"]] == [("Cart.total", 1), ("quickCheckout", 2)]
    assert set(res["modules"]) == {"src", "src/api", "src/cart"}
    res = g.impact([s.id for s in g.find("InventoryStore.add_item")])
    assert {"restock", "AuditedStore.add_item", "main"} <= {s["display"] for s in res["symbols"]}
    res = g.impact(file_ids=[m.file_id for m in g.find_module("src/pricing")])
    assert "src/wishlist" in res["modules"]  # transitively, via src/cart
    assert all(not s["path"].endswith("pricing.ts") for s in res["symbols"])


def test_impact_lists_affected_tests(make_repo, workdir):
    from code_indexer import CodeIndex

    root = make_repo("r", {"lib/core.py": "def f():\n    return 1\n",
                           "tests/test_core.py": "from lib.core import f\n\n\ndef test_f():\n    assert f() == 1\n"})
    with CodeIndex(workdir / "i.db") as idx:
        idx.index([root])
        g = Graph(idx)
        assert g.impact([s.id for s in g.find("f")])["tests"] == ["tests/test_core.py"]


def test_export_formats(example_index):
    g = Graph(example_index)
    dot = g.export("modules", "dot")
    assert dot.startswith('digraph "modules"') and "cluster_" in dot and "->" in dot
    mer = g.export("modules", "mermaid", repo="storefront_ts")
    assert mer.startswith("graph LR") and "subgraph" not in mer and '"src/cart"' in mer
    data = json.loads(g.export("calls", "json", focus=[s.id for s in g.find("Cart.total")], depth=1))
    labels = {n["label"] for n in data["nodes"]}
    assert labels == {"Cart.total", "calculateCartTotal", "applyCoupon", "quickCheckout"}
    assert len(data["edges"]) == 3
    cls = json.loads(g.export("classes", "json"))
    assert {e["label"] for e in cls["edges"]} == {"extends"} and len(cls["edges"]) == 2
    with pytest.raises(ValueError):
        g.export("modules", "svg")
    with pytest.raises(ValueError):
        g.export("nonsense", "dot")


def test_renderers_escape_labels():
    nodes = [{"id": "a", "label": 'say "hi" <x>', "repo": "r"}, {"id": "b", "label": "b\\c", "repo": "r"}]
    edges = [{"src": "a", "dst": "b", "label": 'q"'}]
    dot = to_dot(nodes, edges)
    assert 'label="say \\"hi\\" <x>"' in dot and 'label="b\\\\c"' in dot
    mer = to_mermaid(nodes, edges)
    assert "&lt;x&gt;" in mer and '"' not in mer.split("[", 1)[1].split("]")[0].strip('"')


def test_stats(example_index):
    st = Graph(example_index).stats()
    assert st["files"] == 14 and st["symbols"] > 50
    assert st["imports"]["internal"] > 20 and st["inheritance_edges"] == 2
    assert st["embedder"] == "hashed-256" and st["db_bytes"] > 0


def test_search_empty_stopword_validation_and_fts_exact_parity(make_repo, workdir):
    from code_indexer import CodeIndex

    root = make_repo("r", {"a.py": 'def foo_bar():\n    pass\n\ndef other():\n    """foo bar"""\n    pass\n'})
    with CodeIndex(workdir / "fts.db", use_fts=True) as fts, CodeIndex(workdir / "plain.db", use_fts=False) as plain:
        fts.index([root])
        plain.index([root])
        sf, sp = Searcher(fts), Searcher(plain)
        assert sf.search("") == []
        assert sf.search("the and of") == []
        assert sf.search("foo", limit=0) == []
        with pytest.raises(ValueError):
            sf.search("foo", alpha=1.5)
        with pytest.raises(ValueError):
            sf.search("foo", alpha=-0.1)
        rf = [(h.qualname, h.score, h.lexical) for h in sf.search("foo_bar", alpha=0)]
        rp = [(h.qualname, h.score, h.lexical) for h in sp.search("foo_bar", alpha=0)]
        assert rf == rp and rf[0][0] == "foo_bar"


def test_search_filters_apply_before_candidate_truncation(make_repo, workdir):
    from code_indexer import CodeIndex

    big = make_repo("bigrepo", {"many.py": "\n".join(f"def item_{i}():\n    '''item item'''\n    return {i}\n"
                                                     for i in range(340))})
    small = make_repo("smallrepo", {"one.py": "def handle():\n    '''handles an item'''\n    return 1\n"})
    with CodeIndex(workdir / "i.db") as idx:
        idx.index([big, small])
        hits = Searcher(idx).search("item", repo="smallrepo", alpha=0, limit=5)
        assert [h.qualname for h in hits] == ["handle"]


def test_dead_code_js_hash_private_and_constructor(make_repo, workdir):
    from code_indexer import CodeIndex

    root = make_repo("jsdead", {
        "a.js": "export class C {\n  constructor() {}\n  #unused() { return 1; }\n  run() { return 2; }\n}\n",
    })
    with CodeIndex(workdir / "i.db") as idx:
        idx.index([root])
        g = Graph(idx)
        assert [s.qualname for s in g.dead()] == ["C.#unused"]
        assert "C.constructor" not in [s.qualname for s in g.dead(include_public=True)]


def test_module_impact_transitive_windows_specs_and_subgraph_edge_cases(example_index):
    g = Graph(example_index)
    res = g.impact(file_ids=[m.file_id for m in g.find_module("src/pricing")])
    by_sym = {s["display"]: s["distance"] for s in res["symbols"]}
    assert by_sym["Cart.total"] == 1 and by_sym["quickCheckout"] == 2
    assert g.subgraph("calls", None, [999999], 1) == ([], [])
    assert [s.qualname for s in g.find(r"src\cart:Cart")] == ["Cart"]
    assert [m.module for m in g.find_module(r"src\pricing")] == ["src/pricing"]
    assert g.callees([], include_unresolved=True) == []
    assert g.external_deps([]) == []
    dot = to_dot([{"id": "a", "label": "line1\nline2", "repo": "r"}], [])
    assert "\\n" in dot and "line1\nline2" not in dot
    mer = to_mermaid([{"id": "a", "label": "line1\nline2", "repo": "r"}], [])
    assert 'a["line1 line2"]' in mer
