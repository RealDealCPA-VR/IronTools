"""End-to-end demo of the Python API using deterministic mock models (no server needed).

    python examples/demo.py [output-dir]

Runs three mock models over every built-in suite, prints the per-category accuracy, compares
the two strongest models, builds a latency-aware routing table and writes reports.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))

from model_profiler import (  # noqa: E402
    CostModel,
    Weights,
    aggregate,
    build_routing_table,
    compare_models,
    register_scorer,
    run_benchmark,
)
from model_profiler.metrics import ALL  # noqa: E402
from model_profiler.report import render_html, render_markdown  # noqa: E402
from model_profiler.scorers import ScoreResult  # noqa: E402


@register_scorer("polite")
def polite(response, reference, spec, ctx):
    """A custom scorer registered from user code: rewards courteous replies."""
    hit = any(w in response.lower() for w in ("please", "thank", "sorry"))
    return ScoreResult(1.0 if hit else 0.0, hit)


def main() -> None:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="mp-demo-"))
    models = ["mock:swift-3b", "mock:atlas-8b", "mock:sage-14b"]
    summary = run_benchmark(models, out=str(out / "run"), seed=0, concurrency=8,
                            progress=lambda r, done, total: None)
    print(f"{summary.status}: {len(summary.results)} evaluations in {summary.elapsed_s:.1f}s -> {summary.run_dir}")

    metrics = aggregate(summary.results, cost_model=CostModel.load(str(HERE / "costs.json")))
    cats = sorted({c for _, c in metrics if c != ALL})
    print("\n" + f"{'category':<16}" + "".join(f"{m:>16}" for m in models))
    for c in cats + [ALL]:
        label = "overall" if c == ALL else c
        print(f"{label:<16}" + "".join(f"{metrics[(m, c)].accuracy:>16.0%}" for m in models))

    cmp = compare_models(summary.results, "mock:sage-14b", "mock:atlas-8b")
    print("\nsage-14b vs atlas-8b:")
    for c, r in cmp.items():
        c = "overall" if c == ALL else c
        print(f"  {c:<16} diff {r.diff:+.2f}  CI [{r.ci_low:+.2f}, {r.ci_high:+.2f}]  {r.verdict('sage', 'atlas')}")

    table = build_routing_table(metrics, weights=Weights(quality=1.0, latency=0.15), results=summary.results)
    print("\nrouting:")
    for c, r in sorted(table.routes.items()):
        print(f"  {c:<16} -> {r.model}")
    table.save_json(out / "routes.json")
    table.save_python(out / "route_table.py")
    (out / "report.md").write_text(render_markdown(metrics, summary.results, routing=table,
                                                   meta={"run_id": summary.run_id, "status": summary.status}),
                                   encoding="utf-8")
    (out / "report.html").write_text(render_html(metrics, summary.results, routing=table,
                                                 meta={"run_id": summary.run_id, "status": summary.status}),
                                     encoding="utf-8")
    print(f"\nwrote {out / 'report.html'}, {out / 'report.md'}, {out / 'routes.json'}, {out / 'route_table.py'}")


if __name__ == "__main__":
    main()
