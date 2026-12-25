from __future__ import annotations

import pytest

from context_optimizer import ContextOptimizer, Weights
from context_optimizer.dedup import MinHasher, clusters, jaccard, near_duplicates, shingles
from context_optimizer.model import FULL, SIGNATURES, SUMMARY
from context_optimizer.pack import manifest, pack_markdown
from context_optimizer.scoring import Scorer
from context_optimizer.sources import source_from_text

BUG = "Fix the bug where the coupon discount is applied after tax in Invoice.total"


# ---------------------------------------------------------------------------- scoring

def test_scores_have_breakdown_and_explicit_mentions_dominate(project_chunks):
    scores = Scorer(project_chunks).score("Update `tax_rate_for` in billing/tax.py")
    top = max(scores, key=lambda cid: scores[cid].total)
    assert top == "billing/tax.py#L17-22"
    sb = scores[top]
    assert sb.mentions == 1.0 and any("mentioned" in r for r in sb.reasons)
    assert sb.total == pytest.approx(sb.bm25 * 0.45 + sb.identifiers * 0.25 + sb.mentions * 0.6 + sb.recency * 0.05
                                     + sb.prior * 0.1 + sb.evidence * 0.25 + sb.dependency, abs=1e-9)


def test_dependency_closure_propagates_to_callees(project_chunks):
    scores = Scorer(project_chunks).score(BUG)
    dep = scores["billing/tax.py#L25-27"]
    assert dep.dependency > 0 and any("Invoice.total" in r for r in dep.reasons)
    no_dep = Scorer(project_chunks, Weights(dependency=0)).score(BUG)
    assert no_dep["billing/tax.py#L25-27"].total < dep.total


def test_problem_reports_boost_error_evidence(project_chunks):
    scores = Scorer(project_chunks).score("Reminders are failing with SMTP errors in the log")
    log = next(cid for cid in scores if cid.startswith("logs/app.log") and scores[cid].evidence > 0)
    assert "smtp" in project_chunks[[c.id for c in project_chunks].index(log)].text.lower()
    calm = Scorer(project_chunks).score("Describe the reminder schedule")
    assert all(s.evidence == 0 for s in calm.values())


def test_weights_parse():
    w = Weights.parse("bm25=0.7,prior.log=0.9,dependency_hops=1")
    assert w.bm25 == 0.7 and w.priors["log"] == 0.9 and w.dependency_hops == 1
    with pytest.raises(ValueError):
        Weights.parse("nonsense=1")


# ---------------------------------------------------------------------------- dedup

def test_minhash_estimates_jaccard_and_lsh_finds_near_duplicates():
    a = "the quick brown fox jumps over the lazy dog " * 4
    b = a.replace("lazy", "sleepy", 1)
    c = "completely different text about invoices taxes and coupons " * 4
    sa, sb, sc = shingles(a, 3), shingles(b, 3), shingles(c, 3)
    mh = MinHasher(128)
    est = mh.similarity(mh.signature(sa), mh.signature(sb))
    assert abs(est - jaccard(sa, sb)) < 0.15
    pairs = near_duplicates([("a", a), ("b", b), ("c", c)], threshold=0.6, k=3)
    assert [(x, y) for x, y, _ in pairs] == [("a", "b")]
    assert clusters(pairs) == [{"a", "b"}]


def test_exact_duplicates_of_short_texts():
    pairs = near_duplicates([("x", "a b"), ("y", "a   b"), ("z", "a c")])
    assert [(a, b, s) for a, b, s in pairs] == [("x", "y", 1.0)]


def test_optimizer_excludes_near_duplicates_with_reason(project_chunks):
    sel = ContextOptimizer().optimize("How is apply_tax computed?", project_chunks, 600)
    d = sel.decisions["billing/legacy_tax.py#L25-27"]
    assert not d.included and d.reason.startswith("near-duplicate of billing/tax.py#L25-27")
    assert "billing/tax.py#L25-27" in sel.included_ids


# ---------------------------------------------------------------------------- selection

@pytest.mark.parametrize("budget", [150, 300, 600, 900, 2000])
def test_selection_never_exceeds_budget(project_chunks, budget):
    co = ContextOptimizer()
    for mode in ("budget", "minimal"):
        sel = co.optimize(BUG, project_chunks, budget, mode=mode)
        assert sel.tokens_used <= budget
        assert sel.tokens_used == co.estimator.count(pack_markdown(sel, header=False)) or not sel.chunks


def test_selection_picks_the_needed_chunks_and_companions(project_chunks):
    sel = ContextOptimizer().optimize(BUG, project_chunks, 900)
    ids = sel.included_ids
    assert {"billing/invoice.py#L45-51", "billing/discounts.py#L20-23", "billing/tax.py#L25-27"} <= set(ids)
    # the method's class header is pulled in as a required companion, compressed
    header = "billing/invoice.py#L23-33"
    assert header in ids and sel.decisions[header].reason.startswith("required companion")
    assert sel.levels[header] != FULL or sel.decisions[header].tokens < 200


def test_minimal_mode_is_smaller_than_budget_mode(project_chunks):
    co = ContextOptimizer()
    full = co.optimize(BUG, project_chunks, 1500, mode="budget")
    small = co.optimize(BUG, project_chunks, 1500, mode="minimal")
    assert small.tokens_used < full.tokens_used
    assert len(small.chunks) < len(full.chunks)
    assert "billing/invoice.py#L45-51" in small.included_ids
    stopped = [d for d in small.decisions.values() if "minimum-sufficient" in d.reason or "below threshold" in d.reason]
    assert stopped


def test_tight_budget_uses_compression(project_chunks):
    sel = ContextOptimizer().optimize(BUG, project_chunks, 220)
    assert sel.chunks and any(lv in (SIGNATURES, SUMMARY) or lv > FULL for lv in sel.levels.values())
    assert sel.tokens_used <= 220


def test_levels_restriction_and_dedup_toggle(project_chunks):
    co = ContextOptimizer()
    sel = co.optimize(BUG, project_chunks, 300, levels=[FULL])
    assert set(sel.levels.values()) == {FULL}
    nodedup = co.optimize("How is apply_tax computed?", project_chunks, 900, dedup=False)
    assert not any(d.reason.startswith("near-duplicate") for d in nodedup.decisions.values())


def test_selection_is_deterministic(project_chunks):
    co = ContextOptimizer()
    a = co.optimize(BUG, project_chunks, 700)
    b = ContextOptimizer().optimize(BUG, project_chunks, 700)
    assert a.included_ids == b.included_ids and a.levels == b.levels and a.tokens_used == b.tokens_used


def test_every_chunk_gets_a_decision_and_exclusions_are_explained(project_chunks):
    sel = ContextOptimizer().optimize(BUG, project_chunks, 600)
    assert set(sel.decisions) == {c.id for c in project_chunks}
    for d in sel.decisions.values():
        assert d.reason
    reasons = " ".join(d.reason for d in sel.decisions.values() if not d.included)
    assert "low relevance" in reasons and "over budget" in reasons


def test_baseline_strategies(project_chunks):
    co = ContextOptimizer(seed=3)
    bm = co.optimize(BUG, project_chunks, 600, strategy="bm25")
    rnd = co.optimize(BUG, project_chunks, 600, strategy="random")
    full = co.optimize(BUG, project_chunks, 600, strategy="full")
    assert bm.tokens_used <= 600 and rnd.tokens_used <= 600
    assert len(full.chunks) == len(project_chunks) and full.savings == pytest.approx(0.0, abs=1e-9)
    assert ContextOptimizer(seed=3).optimize(BUG, project_chunks, 600, strategy="random").included_ids == rnd.included_ids
    with pytest.raises(ValueError):
        co.optimize(BUG, project_chunks, 600, strategy="magic")
    with pytest.raises(ValueError):
        co.optimize(BUG, project_chunks, 0)


def test_pack_and_manifest(project_chunks):
    co = ContextOptimizer()
    sel = co.optimize(BUG, project_chunks, 900)
    md = co.pack(sel)
    assert md.startswith("# Context") and "> **Task:** Fix the bug" in md
    assert "## billing/invoice.py" in md and "### billing/invoice.py:L45-51" in md
    assert "from .tax import apply_tax" in md          # the imports the chunk needs are packed with it
    assert md.count("## billing/invoice.py\n") == 1      # chunks grouped per source
    m = co.manifest(sel)
    assert m["format"] == "context-optimizer/manifest" and m["version"] == 1
    assert m["tokens_used"] == sel.tokens_used and 0 < m["savings"] < 1
    inc = {i["id"]: i for i in m["included"]}
    assert inc["billing/invoice.py#L45-51"]["breakdown"]["total"] > 0
    assert inc["billing/invoice.py#L45-51"]["lines"] == [45, 51]
    assert len(m["included"]) + len(m["excluded"]) == len(project_chunks)
    assert "Included:" in co.explain(sel) and "Excluded" in co.explain(sel)


def test_in_memory_sources_and_paths(workdir):
    co = ContextOptimizer()
    (workdir / "a.py").write_text("def alpha():\n    return beta()\n\n\ndef beta():\n    return 1\n", encoding="utf-8")
    tool = source_from_text('{"tool": "run", "output": "alpha failed"}', "tool.json", order=5)
    chunks = co.chunk(co.load([workdir], base=workdir)) + co.chunk([tool])
    sel = co.optimize("why does alpha fail?", chunks, 400)
    assert "a.py#L1-2" in sel.included_ids
    sel2 = co.optimize("why does alpha fail?", [workdir / "a.py"], 400)
    assert sel2.chunks
    # single path (not wrapped in list) works too
    sel3 = co.optimize("why does alpha fail?", workdir / "a.py", 400)
    assert sel3.chunks


def test_validation_and_levels_respected(project_chunks):
    co = ContextOptimizer()
    with pytest.raises(ValueError):
        Weights.parse("parse=1")
    with pytest.raises(ValueError):
        Weights.parse("bm25")
    with pytest.raises(ValueError):
        Weights.parse("dependency_hops=-1")
    with pytest.raises(ValueError):
        co.optimize(BUG, project_chunks, 500, mode="invalid")
    with pytest.raises(ValueError):
        co.optimize(BUG, project_chunks, 500, levels=[])
    # restricting levels to SUMMARY only also applies to required companions
    sel = co.optimize(BUG, project_chunks, 400, levels=[SUMMARY])
    assert sel.chunks and set(sel.levels.values()) == {SUMMARY}
    # bands > num_perm does not crash or merge unrelated items
    pairs = near_duplicates([("a", "one two three four five six seven eight nine"),
                             ("b", "alpha beta gamma delta epsilon zeta eta theta iota")],
                            num_perm=4, bands=16)
    assert pairs == []
