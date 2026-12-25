"""Benchmark runner: concurrency, retries, timeouts, warmup, persistence and resume.

Models are evaluated one after another (so a model loading into VRAM never distorts another
model's latency); items of one model run concurrently up to ``concurrency``. Every result is
persisted on the coordinating thread as soon as it is scored, which makes resuming an
interrupted run exact.
"""
from __future__ import annotations

import time
import uuid
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from .providers import MockProfile, Provider, ProviderError, make_provider
from .scorers import ScoreContext, score
from .store import ItemResult, ResultStore, environment
from .suites import Item, Suite, builtin_suite, load_jsonl, wrong_answer

ProgressFn = Callable[[ItemResult, int, int], None]


@dataclass
class RunConfig:
    models: list[str]
    suites: list[str] = field(default_factory=list)  # built-in suite names; empty = all
    custom: list[str] = field(default_factory=list)  # JSONL paths
    limit: int | None = None  # max items per suite
    concurrency: int = 4
    retries: int = 2
    retry_backoff: float = 0.5
    timeout: float = 60.0
    warmup: int = 1
    seed: int = 0
    allow_exec: bool = True
    exec_timeout: float = 10.0
    max_tokens: int | None = 1024
    temperature: float = 0.0
    out: str | None = None
    run_id: str | None = None
    resume: bool = False
    max_calls: int | None = None  # stop after this many new results (budget / testing)
    mock_profiles: dict[str, dict[str, Any]] = field(default_factory=dict)
    ollama_url: str | None = None
    openai_url: str | None = None
    anthropic_url: str | None = None
    gemini_url: str | None = None
    api_key: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("api_key", None)  # never persist secrets
        return d


@dataclass
class RunSummary:
    run_id: str
    run_dir: Path
    results: list[ItemResult]
    new_results: int
    skipped: int
    status: str
    elapsed_s: float
    warmup_errors: dict[str, str] = field(default_factory=dict)


def collect_items(config: RunConfig) -> list[tuple[Suite, Item]]:
    """Resolve suites and apply the per-suite limit. Item ids must be unique across suites."""
    suites: list[Suite] = []
    names = list(config.suites)
    if not names and not config.custom:
        from .suites import GENERATORS
        names = list(GENERATORS)
    for name in names:
        suites.append(builtin_suite(name, config.seed))
    for path in config.custom:
        suites.append(load_jsonl(path))
    pairs: list[tuple[Suite, Item]] = []
    seen: set[str] = set()
    if config.limit is not None and config.limit < 0:
        raise ValueError("limit must be >= 0")
    for suite in suites:
        items = suite.items[: config.limit] if config.limit is not None else suite.items
        for item in items:
            if item.id in seen:
                raise ValueError(f"duplicate item id {item.id!r} across suites")
            seen.add(item.id)
            pairs.append((suite, item))
    return pairs


class Runner:
    def __init__(self, config: RunConfig, *, providers: dict[str, Provider] | None = None,
                 progress: ProgressFn | None = None, sleep: Callable[[float], None] = time.sleep) -> None:
        if config.concurrency < 1:
            raise ValueError("concurrency must be >= 1")
        if config.retries < 0:
            raise ValueError("retries must be >= 0")
        if config.timeout <= 0:
            raise ValueError("timeout must be > 0")
        self.config = config
        self.progress = progress
        self._sleep = sleep
        profiles = {k: MockProfile.from_dict(v) for k, v in config.mock_profiles.items()}
        kwargs: dict[str, Any] = {"seed": config.seed, "mock_profiles": profiles, "api_key": config.api_key}
        if config.ollama_url:
            kwargs["ollama_url"] = config.ollama_url
        if config.openai_url:
            kwargs["openai_url"] = config.openai_url
        if config.anthropic_url:
            kwargs["anthropic_url"] = config.anthropic_url
        if config.gemini_url:
            kwargs["gemini_url"] = config.gemini_url
        self.providers: dict[str, Provider] = dict(providers or {})
        for spec in config.models:
            if spec not in self.providers:
                self.providers[spec] = make_provider(spec, **kwargs)
        self.score_ctx = ScoreContext(allow_exec=config.allow_exec, exec_timeout=config.exec_timeout)

    # ------------------------------------------------------------------ planning
    def plan(self) -> dict[str, Any]:
        pairs = collect_items(self.config)
        by_cat: dict[str, int] = {}
        for _, item in pairs:
            by_cat[item.category] = by_cat.get(item.category, 0) + 1
        return {"models": list(self.config.models), "items": len(pairs), "calls": len(pairs) * len(self.config.models),
                "per_category": by_cat}

    # ------------------------------------------------------------------ one call
    def evaluate(self, model: str, provider: Provider, suite: Suite, item: Item) -> ItemResult:
        """Call the provider (with retries) and score the response."""
        cfg = self.config
        context = {"item_id": item.id, "category": item.category, "reference": item.reference_text(),
                   "wrong": wrong_answer(item)}
        last_error = ""
        for attempt in range(cfg.retries + 1):
            try:
                gen = provider.generate(item.prompt, system=item.system, timeout=cfg.timeout,
                                        max_tokens=cfg.max_tokens, temperature=cfg.temperature, context=context)
            except ProviderError as exc:
                last_error = str(exc)
                if not exc.retryable or attempt == cfg.retries:
                    break
                self._sleep(cfg.retry_backoff * (2 ** attempt))
                continue
            except Exception as exc:  # misbehaving custom provider
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt == cfg.retries:
                    break
                self._sleep(cfg.retry_backoff * (2 ** attempt))
                continue
            sr = score(gen.text, item.reference, item.scorer, self.score_ctx)
            return ItemResult(model=model, item_id=item.id, category=item.category, suite=suite.name, ok=True,
                              score=sr.score, passed=sr.passed, latency_ms=round(gen.latency_ms, 3),
                              tokens_in=gen.tokens_in, tokens_out=gen.tokens_out,
                              tokens_per_sec=round(gen.tokens_per_sec, 3), attempts=attempt + 1,
                              detail=sr.detail, response=gen.text[:4000])
        return ItemResult(model=model, item_id=item.id, category=item.category, suite=suite.name, ok=False,
                          score=0.0, passed=False, attempts=min(attempt + 1, cfg.retries + 1), error=last_error)

    def warmup(self, provider: Provider) -> str | None:
        for _ in range(max(0, self.config.warmup)):
            try:
                provider.generate("Reply with the single word OK.", timeout=self.config.timeout, max_tokens=8)
            except Exception as exc:  # noqa: BLE001 - warmup failure is reported, not fatal
                return str(exc)
        return None

    # ------------------------------------------------------------------ full run
    def run(self) -> RunSummary:
        cfg = self.config
        start = time.perf_counter()
        run_id = cfg.run_id or time.strftime("run-%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        run_dir = Path(cfg.out) if cfg.out else Path("runs") / run_id
        pairs = collect_items(cfg)
        store = ResultStore(run_dir)
        done: set[tuple[str, str]] = set()
        meta = store.read_meta()
        if meta and not cfg.resume and (run_dir / "results.jsonl").exists():
            store.close()
            raise FileExistsError(f"{run_dir} already holds a run; pass resume=True (--resume) or a new --out")
        if cfg.resume and meta:
            run_id = meta.get("run_id", run_id)
            done = store.completed_keys()
        store.write_meta({**meta, "run_id": run_id, "config": cfg.to_dict(), "environment": environment(),
                          "started": meta.get("started", time.time()), "status": "running",
                          "items": len(pairs), "models": list(cfg.models),
                          "categories": sorted({i.category for _, i in pairs})})
        total = len(pairs) * len(cfg.models)
        planned = {(m, i.id) for m in cfg.models for _, i in pairs}
        skipped = len(done & planned)
        new = 0
        status = "complete"
        warmup_errors: dict[str, str] = {}
        try:
            for model in cfg.models:
                provider = self.providers[model]
                todo = [(s, i) for s, i in pairs if (model, i.id) not in done]
                if not todo:
                    continue
                if cfg.max_calls is not None and new >= cfg.max_calls:
                    status = "partial"
                    break
                err = self.warmup(provider)
                if err:
                    warmup_errors[model] = err
                with ThreadPoolExecutor(max_workers=max(1, cfg.concurrency)) as pool:
                    pending: set[Future[ItemResult]] = set()
                    queue = list(todo)
                    stop = False
                    while queue or pending:
                        while queue and len(pending) < max(1, cfg.concurrency) and not stop:
                            if cfg.max_calls is not None and new + len(pending) >= cfg.max_calls:
                                stop = True
                                break
                            s, it = queue.pop(0)
                            pending.add(pool.submit(self.evaluate, model, provider, s, it))
                        if not pending:
                            break
                        finished, pending = wait(pending, return_when=FIRST_COMPLETED)
                        for fut in finished:
                            res = fut.result()
                            res.run_id = run_id
                            store.append(res)
                            done.add(res.key)
                            new += 1
                            if self.progress:
                                self.progress(res, len(done & planned), total)
                    if stop:
                        status = "partial"
                        break
        except KeyboardInterrupt:
            status = "interrupted"
            raise
        finally:
            results = store.load() if store.jsonl_path.exists() else []
            store.update_meta(status=status, finished=time.time(), warmup_errors=warmup_errors,
                              completed=len([r for r in results if r.ok]))
            store.close()
        return RunSummary(run_id=run_id, run_dir=run_dir, results=results, new_results=new,
                          skipped=skipped, status=status,
                          elapsed_s=time.perf_counter() - start, warmup_errors=warmup_errors)


def run_benchmark(models: list[str], **kwargs: Any) -> RunSummary:
    """Convenience wrapper: ``run_benchmark(["mock:atlas-8b"], suites=["math"], out="runs/x")``."""
    providers = kwargs.pop("providers", None)
    progress = kwargs.pop("progress", None)
    return Runner(RunConfig(models=models, **kwargs), providers=providers, progress=progress).run()
