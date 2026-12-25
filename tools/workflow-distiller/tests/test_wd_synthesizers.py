from __future__ import annotations

import importlib.util
import json
from datetime import date

import pytest

from workflow_distiller import analyze_examples, render_module
from workflow_distiller.planner import Settings
from workflow_distiller.synthesizers import SiteData, learn_decision_list, shape, synth_classify
from workflow_distiller.trace import LLMExample


def examples(pairs, model="m"):
    return [LLMExample(run_id=f"r{i}", seq=1, model=model, prompt=p, response=r, tokens_in=50, tokens_out=5,
                       latency_ms=400) for i, (p, r) in enumerate(pairs)]


def site_plan(pairs, **settings):
    plan = analyze_examples(examples(pairs), Settings(**settings))
    assert len(plan.sites) == 1, [s.template.display() for s in plan.sites]
    return plan, plan.sites[0]


def load_module(plan, tmp_path):
    path = tmp_path / "distilled_mod.py"
    path.write_text(render_module(plan, "distilled_mod"), encoding="utf-8")
    spec = importlib.util.spec_from_file_location("distilled_mod_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def assert_parity(plan, pairs, tmp_path, unseen=()):
    """Generated code answers exactly what the plan answers, on seen and unseen prompts."""
    mod = load_module(plan, tmp_path)
    for prompt, response in list(pairs) + list(unseen):
        _, expected = plan.route(prompt)
        got = mod.route(prompt).response
        assert got == expected
        if response is not None:
            assert got is not None and got.strip() == response.strip()


# ------------------------------------------------------------------ constant
def test_constant(tmp_path):
    pairs = [(f"Ready for job {i}? Reply OK when ready.", "OK") for i in (3, 17, 42)]
    plan, site = site_plan(pairs)
    assert site.replaced and site.best["kind"] == "constant"
    assert_parity(plan, pairs, tmp_path, unseen=[("Ready for job 99? Reply OK when ready.", "OK")])


def test_two_identical_examples_are_not_enough_confidence_for_lookup():
    pairs = [("Capital of France? One word.", "Paris"), ("Capital of Spain? One word.", "Madrid")]
    _, site = site_plan(pairs)
    assert not site.replaced


# -------------------------------------------------------------- arithmetic
def test_arithmetic_percent_with_learned_format(tmp_path):
    vals = [(150, 25), (80, 10), (1200, 5), (64.5, 50)]
    pairs = [(f"Order total: {t:,.2f} USD. Refund {p}% of it. Answer like $12.34.", f"${t * p / 100:,.2f}")
             for t, p in vals]
    plan, site = site_plan(pairs)
    assert site.replaced and site.best["kind"] == "arithmetic"
    assert site.best["spec"]["op"] == "percent_of"
    assert site.best["spec"]["fmt"]["prefix"] == "$"
    assert_parity(plan, pairs, tmp_path, unseen=[("Order total: 2,000.00 USD. Refund 30% of it. Answer like $12.34.",
                                                  "$600.00")])


def test_arithmetic_sum_and_difference():
    sums = [(f"Add these up: {', '.join(map(str, xs))}. Reply with the number.", str(sum(xs)))
            for xs in ([1, 2, 3], [10, 20], [5, 5, 5, 5], [7])]
    _, site = site_plan(sums)
    assert site.replaced and site.best["spec"]["op"] == "sum"
    diffs = [(f"Budget {a} spent {b}. How much is left? Number only.", str(a - b))
             for a, b in [(100, 30), (55, 5), (900, 899)]]
    _, site = site_plan(diffs)
    assert site.replaced and site.best["spec"]["op"] == "diff"


def test_arithmetic_explicit_operand_positions():
    pairs = [(f"Item {k} weighs {w} kg; box {b} weighs {bw} kg. Combined product of weights?", str(w * bw))
             for k, w, b, bw in [(1, 3, 9, 4), (2, 5, 8, 2), (3, 7, 7, 6), (4, 2, 3, 10)]]
    _, site = site_plan(pairs)
    assert site.replaced, site.reason
    assert site.best["kind"] == "arithmetic"


# --------------------------------------------------------------- extraction
def test_extraction_learns_regex(tmp_path):
    pairs = [("Find the invoice number in: 'Thanks for paying invoice INV-2041 on time.' Reply with it only.", "INV-2041"),
             ("Find the invoice number in: 'Invoice INV-77 is overdue, please check.' Reply with it only.", "INV-77"),
             ("Find the invoice number in: 'We received INV-90310, thank you!' Reply with it only.", "INV-90310")]
    plan, site = site_plan(pairs)
    assert site.replaced and site.best["kind"] == "extract"
    assert_parity(plan, pairs, tmp_path,
                  unseen=[("Find the invoice number in: 'Copy of INV-5 attached.' Reply with it only.", "INV-5")])


def test_extraction_with_context_anchor():
    pairs = [(f"Message from support:\nUser: {u}\nEmail: {e}\nPlan: {p}\nWhat is the email address?", e)
             for u, e, p in [("ann", "ann@example.com", "pro"), ("bo", "bo.k@example.org", "free"),
                             ("cy", "cy+x@example.net", "team")]]
    _, site = site_plan(pairs)
    assert site.replaced, site.reason
    assert site.best["kind"] in {"extract", "transform"}


def test_shape():
    assert shape("ORD-12345") == r"[A-Z]+\-\d+"
    assert shape("ab12") == r"[a-z]+\d+"


# --------------------------------------------------------------------- JSON
def test_json_projection(tmp_path):
    recs = [{"id": 1, "user": {"name": "Ann", "age": 30}, "plan": "pro"},
            {"id": 2, "user": {"name": "Bo", "age": 41}, "plan": "free"},
            {"id": 3, "user": {"name": "Cy", "age": 25}, "plan": "team"}]
    pairs = [("Return JSON with name and plan only.\n" + json.dumps(r),
              json.dumps({"name": r["user"]["name"], "plan": r["plan"]})) for r in recs]
    plan, site = site_plan(pairs)
    assert site.replaced and site.best["spec"]["op"] == "project"
    assert_parity(plan, pairs, tmp_path, unseen=[
        ("Return JSON with name and plan only.\n" + json.dumps({"id": 9, "user": {"name": "Di"}, "plan": "x"}),
         '{"name": "Di", "plan": "x"}')])


def test_json_get_and_pluck_and_reformat():
    docs = [{"order": {"status": s}, "lines": [{"sku": a}, {"sku": b}]} for s, a, b in
            [("paid", "A", "B"), ("open", "C", "D"), ("void", "E", "F")]]
    gets = [("What is the order status?\n" + json.dumps(d), d["order"]["status"]) for d in docs]
    _, site = site_plan(gets)
    assert site.replaced and site.best["spec"]["op"] == "get"
    plucks = [("List all SKUs as a JSON array.\n" + json.dumps(d), json.dumps([x["sku"] for x in d["lines"]]))
              for d in docs]
    _, site = site_plan(plucks)
    assert site.replaced and site.best["spec"]["op"] in ("pluck", "get")
    pretty = [("Pretty-print this JSON with 2-space indent and sorted keys.\n" + json.dumps(d),
               json.dumps(d, indent=2, sort_keys=True)) for d in docs]
    _, site = site_plan(pretty)
    assert site.replaced and site.best["spec"]["op"] == "reformat"
    assert site.best["spec"]["style"]["sort_keys"] is True


# ------------------------------------------------------------ classification
TICKETS = [("The website is down and nobody can log in", "high"), ("Site down again since 9am", "high"),
           ("Everything is down for our team", "high"), ("Please refund my last invoice", "medium"),
           ("I want a refund for the duplicate charge", "medium"), ("Refund the shipping fee please", "medium"),
           ("Question about changing my avatar", "low"), ("Quick question on dark mode", "low"),
           ("A question about export formats", "low")]


def test_classification_keyword_rules(tmp_path):
    pairs = [(f"Classify priority (low/medium/high).\nTicket: {t}\nPriority:", lab) for t, lab in TICKETS]
    plan, site = site_plan(pairs)
    assert site.replaced and site.best["kind"] == "classify", site.reason
    assert site.best["loo"] >= 0.8
    assert_parity(plan, pairs, tmp_path, unseen=[
        ("Classify priority (low/medium/high).\nTicket: Payments are down!\nPriority:", "high"),
        ("Classify priority (low/medium/high).\nTicket: question: can I rename my workspace\nPriority:", "low")])


def test_classification_without_signal_is_kept():
    import random
    rng = random.Random(7)
    words = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel", "india", "juliet"]
    pairs = [(f"Classify the mood of: {' '.join(rng.sample(words, 3))}", rng.choice(["happy", "sad"]))
             for _ in range(8)]
    _, site = site_plan(pairs)
    assert not site.replaced
    assert "confidence" in site.reason or "threshold" in site.reason or "no synthesizer" in site.reason


def test_decision_list_and_loo_reported():
    rules, default = learn_decision_list([t for t, _ in TICKETS], [lab for _, lab in TICKETS])
    assert default in {"high", "medium", "low"}
    assert {lab for _, lab in rules} | {default} == {"high", "medium", "low"}
    data = SiteData([(t, {"t": t}, lab) for t, lab in TICKETS], ["t"])
    cands = synth_classify(data)
    assert cands and cands[0].loo is not None


# ---------------------------------------------------------- template filling
def test_template_filling(tmp_path):
    people = [("ann lee", "T-1"), ("bo diaz", "T-22"), ("cy park", "T-333")]
    pairs = [(f"Write the subject line for ticket {t} from customer {n}.", f"Re: {t} - Request from {n.title()}")
             for n, t in people]
    plan, site = site_plan(pairs)
    assert site.replaced and site.best["kind"] == "fill", site.reason
    assert_parity(plan, pairs, tmp_path, unseen=[("Write the subject line for ticket T-9 from customer di an.",
                                                  "Re: T-9 - Request from Di An")])


# ------------------------------------------------------- case / format / dates
def test_case_transform(tmp_path):
    pairs = [(f"Convert this to snake_case: {x}", y) for x, y in
             [("Hello World", "hello_world"), ("fooBarBaz", "foo_bar_baz"), ("Make It So", "make_it_so")]]
    plan, site = site_plan(pairs)
    assert site.replaced and site.best["spec"]["op"] == "snake"
    assert_parity(plan, pairs, tmp_path, unseen=[("Convert this to snake_case: New Thing", "new_thing")])


@pytest.mark.parametrize("in_fmt,out_fmt", [("%B %d, %Y", "%Y-%m-%d"), ("%d/%m/%Y", "%B %-d, %Y"),
                                           ("%Y-%m-%d", "%d.%m.%Y")])
def test_date_reformatting(in_fmt, out_fmt):
    from workflow_distiller.runtime import format_date
    days = [date(2026, 3, 5), date(2025, 11, 23), date(2024, 1, 31), date(2026, 7, 4)]
    fmt_in = lambda d: format_date((d.year, d.month, d.day), in_fmt)  # noqa: E731
    pairs = [(f"Reformat the date {fmt_in(d)} please. Date only.", format_date((d.year, d.month, d.day), out_fmt))
             for d in days]
    _, site = site_plan(pairs)
    assert site.replaced and site.best["kind"] == "date", site.reason


def test_number_formatting():
    pairs = [(f"Format {x} with thousands separators and two decimals.", f"{x:,.2f}")
             for x in (1234.5, 98765.4321, 12.0, 1000000)]
    _, site = site_plan(pairs)
    assert site.replaced and site.best["kind"] == "arithmetic" and site.best["spec"]["op"] == "value"


# ------------------------------------------------------------- sort / dedupe
def test_sort_and_dedupe(tmp_path):
    lists = [["pear", "apple", "fig", "apple"], ["kiwi", "banana"], ["cherry", "date", "cherry", "apple"]]
    pairs = [(f"Sort these fruits and drop duplicates. Comma-separated.\nFruits: {', '.join(xs)}",
              ", ".join(sorted(set(xs)))) for xs in lists]
    plan, site = site_plan(pairs)
    assert site.replaced and site.best["kind"] == "sort"
    assert site.best["spec"]["dedupe"] is True and site.best["spec"]["order"] == "asc"
    assert_parity(plan, pairs, tmp_path, unseen=[
        ("Sort these fruits and drop duplicates. Comma-separated.\nFruits: b, a, b", "a, b")])


def test_numeric_json_sort_desc():
    lists = [[3, 10, 2], [7, 70, 700, 1], [5, 4]]
    pairs = [(f"Sort descending, JSON array: {json.dumps(xs)}", json.dumps(sorted(xs, reverse=True))) for xs in lists]
    _, site = site_plan(pairs)
    assert site.replaced and site.best["kind"] == "sort"


# ------------------------------------------------------------------ lookup
def test_lookup_table_needs_repeated_keys(tmp_path):
    teams = {"router": "Networking", "camera": "Imaging", "speaker": "Audio"}
    keys = ["router", "camera", "speaker", "router", "camera", "speaker", "router"]
    pairs = [(f"Which team owns '{k}'? Team name only.", teams[k]) for k in keys]
    plan, site = site_plan(pairs)
    assert site.replaced and site.best["kind"] == "lookup"
    mod = load_module(plan, tmp_path)
    assert mod.route("Which team owns 'camera'? Team name only.").response == "Imaging"
    routed = mod.route("Which team owns 'drone'? Team name only.")
    assert routed.site == site.name and routed.response is None  # unseen key: abstain -> LLM


# ------------------------------------------------------------- free text
def test_free_text_is_kept():
    pairs = [("Write a haiku about the sea at dawn.", "Grey waves fold in light / gulls stitch the horizon shut / "
                                                      "salt wakes on my lips"),
             ("Write a haiku about the city at night.", "Neon hums alone / taxis drag their gold rivers / "
                                                        "the moon pays no rent"),
             ("Write a haiku about a forest in spring.", "Moss drinks the thin rain / a fern unrolls its green fist / "
                                                         "birdsong fills the gaps")]
    _, site = site_plan(pairs)
    assert not site.replaced
    assert site.reason.startswith("free-form generation")


def test_only_restricts_synthesizers():
    pairs = [(f"Upper-case: {x}", x.upper()) for x in ("ab", "cd", "ef")]
    _, site = site_plan(pairs, synthesizers=["constant"])
    assert not site.replaced


def test_arithmetic_rounds_to_nearest_integer(tmp_path):
    pairs = [(f"Round {x}% to nearest whole percent.", f"{round(x)}%") for x in (12.6, 10.2, 5.8, 99.4)]
    plan, site = site_plan(pairs)
    assert site.replaced and site.best["kind"] == "arithmetic"
    assert site.best["spec"]["fmt"]["decimals"] == 0
    assert_parity(plan, pairs, tmp_path, unseen=[("Round 7.5% to nearest whole percent.", "8%")])


def test_json_bool_int_and_duplicate_value_disambiguation(tmp_path):
    docs = [
        {"active": True, "id": 1, "billing": "NY", "shipping": "NY"},
        {"active": False, "id": 2, "billing": "LA", "shipping": "SF"},
        {"active": True, "id": 3, "billing": "CHI", "shipping": "BOS"},
    ]
    pairs = [("Extract id and city:\n" + json.dumps(d), json.dumps({"id": d["id"], "city": d["shipping"]}))
             for d in docs]
    plan, site = site_plan(pairs)
    assert site.replaced and site.best["spec"]["op"] == "project"
    assert site.best["spec"]["fields"] == [["id", ["id"]], ["city", ["shipping"]]]
    assert_parity(plan, pairs, tmp_path, unseen=[
        ("Extract id and city:\n" + json.dumps({"active": False, "id": 9, "billing": "A", "shipping": "B"}),
         '{"id": 9, "city": "B"}')])


def test_json_pluck_with_empty_first_list_and_get_many_colliding_fields():
    pluck_pairs = [
        ("Pluck skus from this record:\n" + json.dumps({"items": []}), "[]"),
        ("Pluck skus from this record:\n" + json.dumps({"items": [{"sku": "A"}, {"sku": "B"}]}), '["A", "B"]'),
        ("Pluck skus from this record:\n" + json.dumps({"items": [{"sku": "C"}]}), '["C"]'),
    ]
    _, psite = site_plan(pluck_pairs)
    assert psite.replaced and psite.best["spec"]["op"] == "pluck"

    get_pairs = [
        ("Get target field:\n" + json.dumps({"a": "z", "b": "z", "c": "z", "d": "z", "e": "z", "target": "z"}), "z"),
        ("Get target field:\n" + json.dumps({"a": "1", "b": "2", "c": "3", "d": "4", "e": "5", "target": "hello"}), "hello"),
        ("Get target field:\n" + json.dumps({"a": "1", "b": "2", "c": "3", "d": "4", "e": "5", "target": "world"}), "world"),
    ]
    _, gsite = site_plan(get_pairs)
    assert gsite.replaced and gsite.best["kind"] == "json" and gsite.best["spec"]["path"] == ["target"]

    ascii_docs = [{"city": "Café"}, {"city": "München"}, {"city": "Zürich"}]
    ascii_pairs = [("Re-encode JSON as ASCII:\n" + json.dumps(d, ensure_ascii=False),
                    json.dumps(d, ensure_ascii=True)) for d in ascii_docs]
    _, asite = site_plan(ascii_pairs)
    assert asite.replaced and asite.best["spec"]["style"].get("ensure_ascii") is True


def test_sort_single_item_dedupe_and_newline_with_commas(tmp_path):
    pairs = [
        ("Sort and dedupe tags: b, a, b", "a, b"),
        ("Sort and dedupe tags: x, x", "x"),
        ("Sort and dedupe tags: d, c, a", "a, c, d"),
    ]
    plan, site = site_plan(pairs)
    assert site.replaced and site.best["kind"] == "sort"
    assert_parity(plan, pairs, tmp_path, unseen=[("Sort and dedupe tags: z, z", "z")])

    nl_pairs = [
        ("Sort lines:\nHotel, 2 nights\nFlight\nDinner, client", "Dinner, client\nFlight\nHotel, 2 nights"),
        ("Sort lines:\nTaxi\nCoffee, morning\nBus", "Bus\nCoffee, morning\nTaxi"),
        ("Sort lines:\nZebra\nApple, pie", "Apple, pie\nZebra"),
    ]
    _, nlsite = site_plan(nl_pairs)
    assert nlsite.replaced and nlsite.best["kind"] == "sort"


def test_fill_short_slots_and_unicode_classify():
    fill_pairs = [(f"Format grade {g} for student {s}.", f"{s}: Grade {g}")
                  for g, s in [("A", "Ann"), ("B", "Bob"), ("C", "Cy")]]
    _, fsite = site_plan(fill_pairs)
    assert fsite.replaced and fsite.best["kind"] == "fill"

    assert learn_decision_list([], []) == ([], "")
    fr_tickets = [
        ("Je veux un remboursement svp", "billing"), ("Demande de remboursement urgent", "billing"),
        ("Remboursement facture double", "billing"), ("Problème de connexion réseau", "tech"),
        ("Gros problème avec le serveur", "tech"), ("Problème technique ce matin", "tech"),
    ]
    _, csite = site_plan([(f"Classer le ticket:\n{t}", lab) for t, lab in fr_tickets])
    assert csite.replaced and csite.best["kind"] == "classify"
