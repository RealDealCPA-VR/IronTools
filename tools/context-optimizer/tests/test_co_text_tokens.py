from __future__ import annotations

import pytest

from context_optimizer.textutil import expand, identifiers, mentions, split_identifier, stem, terms
from context_optimizer.tokens import CachedEstimator, CharEstimator, HeuristicEstimator, get_estimator


def test_split_and_terms_are_identifier_aware():
    assert split_identifier("formatCurrencyHTML2") == ("format", "currency", "html", "2")
    t = terms("send_overdue_reminders uses the SMTP cfg")
    assert {"send", "overdu", "reminder", "send_overdue_reminders", "smtp", "config"} <= set(t)
    assert "the" not in t


def test_stemming_and_synonyms():
    assert stem("calculating") == stem("calculated") == stem("calculate")
    assert terms("configure") == terms("configuration") == ["config"]
    assert stem("reminders") == stem("reminder")
    q = expand(terms("remove basket"))
    assert q["remov"] == 1.0 and q["cart"] == 0.5 and q["delet"] == 0.5


def test_mentions_extracts_paths_and_symbols():
    m = mentions("Fix `Invoice.total` in billing/invoice.py and update formatCurrency plus tax_rate_for(); see README.md")
    assert {"billing/invoice.py", "README.md"} <= m["paths"]
    assert {"Invoice", "total", "formatCurrency", "tax_rate_for"} <= m["symbols"]
    assert "Fix" not in m["symbols"]


def test_identifiers_lowercases_and_filters():
    assert identifiers("def apply_tax(amount): return x") == {"apply_tax", "amount"}


def test_heuristic_estimator_is_deterministic_and_reasonable():
    est = HeuristicEstimator()
    text = "def apply_tax(amount: float, region: str) -> float:\n    return round(amount * 1.07, 2)\n"
    n = est.count(text)
    assert n == est.count(text)
    assert 15 <= n <= 45
    assert est.count("") == 0 and est.count("a") == 1
    assert est.count("word " * 100) < est.count("x, " * 100)  # punctuation is expensive


def test_char_estimator_and_factory():
    assert CharEstimator(4).count("abcdefgh") == 2
    assert CharEstimator(4).count("abcdefghi") == 3
    assert get_estimator("chars:3").count("abcdef") == 2
    assert get_estimator("heuristic").name == "heuristic"
    with pytest.raises(ValueError):
        get_estimator("nope")


def test_cached_estimator_counts_once():
    calls = []

    class Spy:
        name = "spy"

        def count(self, text):
            calls.append(text)
            return len(text)

    c = CachedEstimator(Spy())
    assert c.count("abc") == 3 and c.count("abc") == 3
    assert calls == ["abc"]


def test_estimator_validation_and_fractional_chars():
    assert CharEstimator(3.5).count("abcdefg") == 2
    assert CharEstimator(0.5).count("ab") == 4
    assert get_estimator("chars:3.5").count("abcdefg") == 2
    assert get_estimator("chars").count("abcd") == 1
    for bad in ("chars_bogus", "chars:", "chars:0", "chars:-2", "chars:abc", "chars:nan", "chars:inf", "chars:-inf", "tiktoken:"):
        with pytest.raises(ValueError):
            get_estimator(bad)
    for cls in (HeuristicEstimator, CharEstimator):
        for bad_val in (0, -1.5, float("nan"), float("inf"), float("-inf")):
            with pytest.raises(ValueError):
                cls(bad_val)
