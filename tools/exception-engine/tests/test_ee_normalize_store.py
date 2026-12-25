from __future__ import annotations

import re
from pathlib import Path

import pytest

from exception_engine.models import ErrorEvent, ExceptionInfo, Frame
from exception_engine.normalize import (
    annotate,
    normalize_path,
    stack_signature,
    template_message,
    template_to_regex,
)
from exception_engine.parsers import parse_file, parse_string
from exception_engine.store import Store, sparkline, trend_direction

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.mark.parametrize(
    "message, expected",
    [
        ("timeout after 30.5s connecting to 10.0.0.1:5432", "timeout after <NUM>s connecting to <IP>"),
        ("No such file: '/data/exports/2026-12-01/ledger.csv'", "No such file: '<PATH>'"),
        ("open C:\\Users\\bob\\in.txt failed", "open <PATH> failed"),
        ("user a.b@example.com id 4f1c2a9e-8b7d-4c1e-9a2b-0c3d4e5f6a7b", "user <EMAIL> id <UUID>"),
        ("at 2026-01-01T10:00:00Z and 12:30:01", "at <TS> and <TS>"),
        ("GET https://x.example.com/a?b=1 failed", "GET <URL> failed"),
        ("object at 0x7f3a2b1c", "object at <HEX>"),
        ("digest deadbeef12345678 mismatch", "digest <HEX> mismatch"),
        ("'utf-8' codec can't decode byte 0xe9 in position 12", "'utf-8' codec can't decode byte <HEX> in position <NUM>"),
        ("used 512MB (75%)", "used <NUM>MB (<NUM>%)"),
        ("KeyError 'customer_id'", "KeyError 'customer_id'"),
        ("  multiple   spaces\nnewline ", "multiple spaces newline"),
    ],
)
def test_template_message(message: str, expected: str) -> None:
    assert template_message(message) == expected


def test_template_regex_matches_original_messages() -> None:
    msgs = ["could not convert string to float: '1,234.50'", "could not convert string to float: '99'"]
    rx = template_to_regex(template_message(msgs[0]))
    assert all(re.search(rx, m) for m in msgs)
    assert not re.search(rx, "could not convert string to int: '99'")


def test_normalize_path_machine_independent() -> None:
    assert normalize_path("/home/a/proj/app/x.py") == normalize_path("C:\\work\\proj\\app\\x.py") == "app/x.py"
    assert normalize_path("/opt/venv/lib/python3.12/site-packages/requests/models.py") == "requests/models.py"
    assert normalize_path("/usr/lib/python3.12/json/decoder.py") == "<stdlib>/json/decoder.py"
    assert normalize_path("<frozen importlib._bootstrap>") == "<frozen importlib._bootstrap>"


def _ev(msg: str, frames: list[Frame], root: str | None = None) -> ErrorEvent:
    chain = [ExceptionInfo(root, "x")] if root else []
    return annotate(ErrorEvent(ExceptionInfo("ValueError", msg, frames), chain=chain))


def test_fingerprint_stable_across_machines_and_line_numbers() -> None:
    a = _ev("bad value 12", [Frame("/srv/a/app/m.py", 10, "f"), Frame("/srv/a/app/n.py", 3, "g")])
    b = _ev("bad value 99", [Frame("C:\\b\\app\\m.py", 14, "f"), Frame("C:\\b\\app\\n.py", 7, "g")])
    assert a.fingerprint == b.fingerprint
    assert a.stack_signature == "app.n:g | app.m:f"
    c = _ev("bad value 99", [Frame("/srv/a/app/m.py", 10, "f"), Frame("/srv/a/app/n.py", 3, "other")])
    assert c.fingerprint != a.fingerprint
    d = _ev("bad value 12", [Frame("/srv/a/app/m.py", 10, "f"), Frame("/srv/a/app/n.py", 3, "g")], root="KeyError")
    assert d.fingerprint != a.fingerprint
    assert len(a.fingerprint) == 16


def test_signature_depth() -> None:
    frames = [Frame(f"/p/pkg/m{i}.py", i, f"f{i}") for i in range(10)]
    assert stack_signature(frames, depth=2) == "pkg.m9:f9 | pkg.m8:f8"
    assert stack_signature(frames, depth=0).count("|") == 9


def test_frameless_events_use_context_hint() -> None:
    ev = annotate(ErrorEvent(ExceptionInfo("ToolError", "x"), context={"tool": "read_file"}))
    assert ev.stack_signature == "<read_file>"


def test_store_ingest_idempotent_and_clusters(tmp_path: Path) -> None:
    db = tmp_path / "f.db"
    events = parse_file(EXAMPLES / "app.log")
    with Store(db) as store:
        r1 = store.add(events)
        assert r1.added == 15 and r1.duplicates == 0
        r2 = store.add(parse_file(EXAMPLES / "app.log"))
        assert r2.added == 0 and r2.duplicates == 15 and r2.new_clusters == 0
        clusters = store.clusters()
        assert sum(c.count for c in clusters) == 15
        top = clusters[0]
        assert top.exc_type == "ValueError" and top.count == 3
        assert top.first_seen < top.last_seen
        assert store.stats()["occurrences"] == 15
    # persisted
    with Store(db) as store:
        assert len(store.clusters()) == len(clusters)


def test_store_resolve_prefix_and_errors(tmp_path: Path) -> None:
    with Store(tmp_path / "x.db") as store:
        store.add(parse_file(EXAMPLES / "app.log"))
        fp = store.clusters()[0].fingerprint
        assert store.resolve(fp[:6]) == fp
        assert store.cluster(fp[:8], examples=2).count == 3
        with pytest.raises(KeyError):
            store.resolve("zzzz")
        with pytest.raises(KeyError):
            store.resolve("")  # ambiguous
        with pytest.raises(ValueError):
            store.clusters(sort="bogus")


def test_store_trend_and_related(tmp_path: Path) -> None:
    with Store() as store:
        def ev(msg: str, ts: float) -> ErrorEvent:
            return annotate(ErrorEvent(ExceptionInfo("KeyError", msg, [Frame("/a/b.py", 1, "f")]), ts=ts,
                                       location=f"x:{ts}"))
        day = 86400.0
        store.add([ev("'a'", 0), ev("'a'", 2 * day), ev("'a'", 3 * day), ev("'a'", 3 * day + 5), ev("'b'", day)])
        fp = store.clusters()[0].fingerprint
        tr = store.trend(fp)
        assert tr["series"] == [1, 0, 1, 2]
        assert tr["direction"] == "rising"
        related = store.related(fp)
        assert len(related) == 1 and related[0].template == "'b'"


def test_trend_direction_and_sparkline() -> None:
    assert trend_direction([]) == "unknown"
    assert trend_direction([4]) == "single"
    assert trend_direction([0, 0, 3, 4]) == "new"
    assert trend_direction([5, 5, 1, 0]) == "falling"
    assert trend_direction([1, 1, 1]) == "steady"
    assert sparkline([0, 1, 8]) == "·▂█"
    assert sparkline([0, 0]) == "··"


def test_artifacts(tmp_path: Path) -> None:
    with Store(tmp_path / "a.db") as store:
        store.record_artifact("test", "abc", "t.py", {"reproducible": True})
        store.record_artifact("rules", None, "r.json")
        assert [a["kind"] for a in store.artifacts()] == ["test", "rules"]
        assert store.artifacts("test")[0]["detail"] == {"reproducible": True}


def test_occurrence_key_distinguishes_locations() -> None:
    text = "ERROR: boom\nERROR: boom\n"
    with Store() as store:
        res = store.add(parse_string(text))
        assert res.added == 2 and res.new_clusters == 1


def test_normalize_path_windows_stdlib_and_drive() -> None:
    from exception_engine.normalize import is_library_frame

    win_stdlib = r"C:\Users\VR\AppData\Local\Programs\Python\Python313\Lib\json\decoder.py"
    win_stdlib2 = r"C:\Python312\Lib\subprocess.py"
    lin_stdlib = "/usr/lib/python3.12/json/decoder.py"
    assert normalize_path(win_stdlib) == "<stdlib>/json/decoder.py" == normalize_path(lin_stdlib)
    assert normalize_path(win_stdlib2) == "<stdlib>/subprocess.py"
    assert is_library_frame(Frame(win_stdlib, 10, "decode")) is True
    assert is_library_frame(Frame(win_stdlib2, 10, "run")) is True
    # site-packages under Windows Python\Lib must still normalize to package path, not <stdlib>
    win_site = r"C:\Python312\Lib\site-packages\requests\models.py"
    assert normalize_path(win_site) == "requests/models.py"
    assert normalize_path(r"C:\foo.py") == normalize_path("/foo.py") == "foo.py"

    a = _ev("boom", [Frame(win_stdlib2, 10, "run")])
    b = _ev("boom", [Frame("/usr/lib/python3.12/subprocess.py", 99, "run")])
    assert a.fingerprint == b.fingerprint


def test_template_truncation_placeholder_and_whitespace_regex() -> None:
    # Placeholder straddling char 500 must not be sliced in half
    msg = "a" * 498 + " 12345"
    tpl = template_message(msg)
    assert tpl.endswith("<NUM>")
    assert re.search(template_to_regex(tpl), msg)

    # Literal uppercase angle-bracket token that is not a placeholder must stay literal
    rx = template_to_regex("<EOF>")
    assert re.search(rx, "<EOF>")
    assert not re.search(rx, "anything else")

    # Leading/trailing whitespace in raw message must still match template_to_regex
    padded = "  bad value 42  \n"
    assert re.search(template_to_regex(template_message(padded)), padded)


def test_store_hardening_resolve_limits_trend_and_corrupt_cleanup(tmp_path: Path) -> None:
    import sqlite3

    with Store() as store:
        ev = annotate(ErrorEvent(ExceptionInfo("KeyError", "'k'"), ts=0.0, location="a:1"))
        store.add([ev])
        # Empty prefix and LIKE wildcards must not match even with a single cluster
        for bad in ("", "%", "_", "________________"):
            with pytest.raises(KeyError):
                store.resolve(bad)
        assert store.clusters(limit=0) == []
        assert store.occurrences(limit=0) == []
        with pytest.raises(ValueError):
            store.clusters(limit=-1)
        with pytest.raises(ValueError):
            store.clusters(examples=-1)
        with pytest.raises(ValueError):
            store.clusters(min_count=-1)
        with pytest.raises(ValueError):
            store.occurrences(limit=-1)
        with pytest.raises(ValueError):
            store.timeline(bucket_seconds=0)
        # Remediation backfilled when a later occurrence classifies the cluster
        ev2 = annotate(ErrorEvent(ExceptionInfo("KeyError", "'k'"), ts=10.0, location="a:2"))
        store.add([ev2], remediation_for=lambda _e: "schema_drift")
        assert store.cluster(ev.fingerprint).remediation == "schema_drift"

    # Trend across > 400 buckets must keep the most recent 400 buckets (not drop recent spikes)
    with Store() as store:
        day = 86400.0
        e1 = annotate(ErrorEvent(ExceptionInfo("KeyError", "'a'"), ts=0.0, location="a:1"))
        e2 = annotate(ErrorEvent(ExceptionInfo("KeyError", "'a'"), ts=500 * day, location="a:2"))
        e3 = annotate(ErrorEvent(ExceptionInfo("KeyError", "'a'"), ts=500 * day + 1, location="a:3"))
        store.add([e1, e2, e3])
        tr = store.trend(e1.fingerprint)
        assert len(tr["series"]) == 400
        assert tr["buckets"][-1] == 500 * day
        assert tr["series"][-1] == 2
        assert tr["direction"] == "new"

    # Corrupt DB must close SQLite handle on init failure so Windows cleanup can unlink it
    bad_db = tmp_path / "corrupt.db"
    bad_db.write_text("not a sqlite database", encoding="utf-8")
    with pytest.raises(sqlite3.DatabaseError):
        Store(bad_db)
    bad_db.unlink()  # fails with PermissionError on Windows if conn leaked
    assert not bad_db.exists()
