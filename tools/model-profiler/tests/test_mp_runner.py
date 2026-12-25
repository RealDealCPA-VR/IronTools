from __future__ import annotations

import json
import sqlite3

import pytest

from mp_fake_server import FakeLLMServer
from model_profiler import (
    FunctionProvider,
    ItemResult,
    MockProfile,
    MockProvider,
    ResultStore,
    RunConfig,
    Runner,
    load_results,
    run_benchmark,
)
from model_profiler.runner import collect_items

FAST = ["mock:swift-3b", "mock:sage-14b"]


def test_collect_items_limit_and_custom(tmp_path):
    cfg = RunConfig(models=FAST, suites=["math", "classification"], limit=3)
    pairs = collect_items(cfg)
    assert len(pairs) == 6
    custom = tmp_path / "c.jsonl"
    custom.write_text(json.dumps({"id": "math-00", "prompt": "dup", "reference": "1"}) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        collect_items(RunConfig(models=FAST, suites=["math"], custom=[str(custom)]))
    assert len(collect_items(RunConfig(models=FAST))) >= 8 * 15


def test_run_persists_jsonl_sqlite_and_meta(tmp_path):
    out = tmp_path / "run"
    summary = run_benchmark(FAST, suites=["math", "tool_call"], limit=5, out=str(out), seed=3)
    assert summary.status == "complete" and summary.new_results == 20 and len(summary.results) == 20
    lines = (out / "results.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 20
    con = sqlite3.connect(str(out / "results.db"))
    try:
        assert con.execute("SELECT COUNT(*) FROM results").fetchone()[0] == 20
        assert con.execute("SELECT COUNT(DISTINCT model) FROM results").fetchone()[0] == 2
    finally:
        con.close()
    meta = json.loads((out / "run.json").read_text(encoding="utf-8"))
    assert meta["status"] == "complete" and meta["models"] == FAST and "api_key" not in meta["config"]
    assert meta["environment"]["python"]
    r = summary.results[0]
    assert r.ok and r.latency_ms > 0 and r.tokens_out > 0 and r.run_id == summary.run_id


def test_run_is_deterministic(tmp_path):
    a = run_benchmark(FAST, suites=["reasoning"], limit=10, out=str(tmp_path / "a"), seed=5)
    b = run_benchmark(FAST, suites=["reasoning"], limit=10, out=str(tmp_path / "b"), seed=5)
    key = lambda rs: sorted((r.model, r.item_id, r.passed, round(r.latency_ms, 3)) for r in rs)  # noqa: E731
    assert key(a.results) == key(b.results)


def test_skill_profile_drives_accuracy(tmp_path):
    profiles = {"perfect": {"default_skill": 1.0}, "hopeless": {"default_skill": 0.0}}
    s = run_benchmark(["mock:perfect", "mock:hopeless"], suites=["math", "extraction", "instruction"], limit=6,
                      out=str(tmp_path / "r"), mock_profiles=profiles)
    by = {m: [r.passed for r in s.results if r.model == m] for m in ("mock:perfect", "mock:hopeless")}
    assert all(by["mock:perfect"]) and not any(by["mock:hopeless"])


def test_retries_recover_transient_failures(tmp_path):
    sleeps = []
    prov = MockProvider("flaky", MockProfile(default_skill=1.0, failure_rate=0.5), seed=1)
    cfg = RunConfig(models=["mock:flaky"], suites=["classification"], limit=12, retries=6, out=str(tmp_path / "r"),
                    mock_profiles={"flaky": {"failure_rate": 0.5}}, warmup=0)
    summary = Runner(cfg, providers={"mock:flaky": prov}, sleep=sleeps.append).run()
    assert all(r.ok for r in summary.results)
    assert any(r.attempts > 1 for r in summary.results)
    assert sleeps and sleeps[0] == pytest.approx(0.5)


def test_exhausted_retries_record_error(tmp_path):
    prov = MockProvider("dead", MockProfile(failure_rate=1.0))
    cfg = RunConfig(models=["mock:dead"], suites=["math"], limit=3, retries=1, out=str(tmp_path / "r"), warmup=1)
    summary = Runner(cfg, providers={"mock:dead": prov}, sleep=lambda s: None).run()
    assert all(not r.ok and not r.passed and "transient" in r.error for r in summary.results)
    assert all(r.attempts == 2 for r in summary.results)
    assert "mock:dead" in summary.warmup_errors


def test_resume_after_partial_run(tmp_path):
    out = tmp_path / "run"
    first = run_benchmark(FAST, suites=["math", "classification"], limit=5, out=str(out), max_calls=7)
    assert first.status == "partial" and first.new_results == 7
    with pytest.raises(FileExistsError):
        run_benchmark(FAST, suites=["math", "classification"], limit=5, out=str(out))
    calls = {}

    class Counting(MockProvider):
        def generate(self, prompt, **kw):
            calls[self.model] = calls.get(self.model, 0) + 1
            return super().generate(prompt, **kw)

    provs = {m: Counting(m.split(":")[1]) for m in FAST}
    second = Runner(RunConfig(models=FAST, suites=["math", "classification"], limit=5, out=str(out), resume=True,
                              warmup=0), providers=provs).run()
    assert second.status == "complete" and second.skipped == 7 and second.new_results == 13
    assert sum(calls.values()) == 13
    assert len(load_results(out)) == 20 and second.run_id == first.run_id
    # a fresh uninterrupted run gives the same verdicts
    full = run_benchmark(FAST, suites=["math", "classification"], limit=5, out=str(tmp_path / "full"))
    key = lambda rs: sorted((r.model, r.item_id, r.passed) for r in rs)  # noqa: E731
    assert key(second.results) == key(full.results)


def test_resume_retries_errored_items(tmp_path):
    out = tmp_path / "r"
    store = ResultStore(out)
    store.write_meta({"run_id": "old"})
    store.append(ItemResult(model="mock:swift-3b", item_id="math-00", category="math", ok=False, error="boom"))
    store.close()
    s = run_benchmark(["mock:swift-3b"], suites=["math"], limit=2, out=str(out), resume=True)
    assert s.new_results == 2 and all(r.ok for r in s.results) and s.run_id == "old"


def test_truncated_jsonl_line_is_ignored(tmp_path):
    out = tmp_path / "r"
    run_benchmark(["mock:swift-3b"], suites=["math"], limit=3, out=str(out))
    with open(out / "results.jsonl", "a", encoding="utf-8") as fh:
        fh.write('{"model": "mock:swift-3b", "item_id": "math-0')
    assert len(load_results(out)) == 3
    (out / "results.jsonl").unlink()
    assert len(load_results(out)) == 3  # falls back to SQLite
    with pytest.raises(FileNotFoundError):
        load_results(tmp_path / "nothing")


def test_dry_run_plan():
    plan = Runner(RunConfig(models=FAST, suites=["math", "code"], limit=4)).plan()
    assert plan == {"models": FAST, "items": 8, "calls": 16, "per_category": {"math": 4, "code": 4}}


def test_code_suite_with_exec_disabled(tmp_path):
    s = run_benchmark(["mock:sage-14b"], suites=["code"], limit=3, out=str(tmp_path / "r"), allow_exec=False)
    assert all(not r.passed and "disabled" in r.detail for r in s.results)


def test_runner_against_real_http_clients(tmp_path):
    with FakeLLMServer() as srv:
        srv.reply = "Answer: 7"
        srv.fail_next = 2  # first two generation calls fail (one is the warmup)
        cfg = RunConfig(models=[f"ollama:llama3.1:8b@{srv.url}", f"openai:local-model@{srv.url}"],
                        suites=["math"], limit=3, concurrency=2, retries=2, retry_backoff=0.0, out=str(tmp_path / "r"))
        summary = Runner(cfg).run()
    assert len(summary.results) == 6 and all(r.ok for r in summary.results)
    assert any(r.attempts > 1 for r in summary.results) or summary.warmup_errors
    assert all(r.response == "Answer: 7" for r in summary.results)


def test_custom_function_provider(tmp_path):
    prov = FunctionProvider("oracle", lambda p, s: "positive" if "love" in p or "great" in p else "neutral")
    cfg = RunConfig(models=["fn:oracle"], suites=["classification"], out=str(tmp_path / "r"), warmup=0)
    summary = Runner(cfg, providers={"fn:oracle": prov}).run()
    assert len(summary.results) == 20 and any(r.passed for r in summary.results)


def test_concurrency_bounds_progress(tmp_path):
    seen = []
    cfg = RunConfig(models=FAST, suites=["classification"], limit=8, concurrency=3, out=str(tmp_path / "r"))
    Runner(cfg, progress=lambda r, d, t: seen.append((d, t))).run()
    assert [d for d, _ in seen] == list(range(1, 17)) and seen[-1][1] == 16
