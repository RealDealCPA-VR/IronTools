"""A tiny agent instrumented with the Flight Recorder SDK.

Run it:            python examples/demo_agent.py --out runs/weather.jsonl
Replay-check it:   python -m flight_recorder replay-check runs/weather.jsonl --agent examples/demo_agent.py:agent

(From the tool directory, with ``src`` on PYTHONPATH or the package installed.)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from flight_recorder import FakeClock, Recorder  # noqa: E402

FORECASTS = {"Paris": {"temp_c": 18, "sky": "cloudy"}, "Oslo": {"temp_c": 4, "sky": "snow"}}


def get_forecast(city: str) -> dict[str, Any]:
    if city not in FORECASTS:
        raise KeyError(f"unknown city {city}")
    return dict(FORECASTS[city])


def tiny_model(prompt: str) -> str:
    """Stand-in for an LLM: recommends a jacket below 10 °C."""
    temp = int(prompt.rsplit("temp_c=", 1)[1].split()[0])
    return "Take a warm jacket." if temp < 10 else "A light layer is enough."


def agent(rec: Recorder, inputs: dict[str, Any]) -> dict[str, Any]:
    forecast_tool = rec.tool(get_forecast, name="get_forecast")
    llm = rec.wrap_llm(tiny_model, model="tiny-model")
    advice = {}
    for city in inputs["cities"]:
        with rec.span("city", name=city):
            fc = forecast_tool(city)
            rec.decision(f"Forecast for {city} is {fc['sky']}", options=["advise", "skip"], chosen="advise")
            advice[city] = llm(f"Advise a traveller. city={city} temp_c={fc['temp_c']} sky={fc['sky']}")
            rec.state("advice", dict(advice))
    return advice


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="runs/weather.jsonl")
    ap.add_argument("--cities", nargs="+", default=["Paris", "Oslo"])
    args = ap.parse_args()
    with Recorder(goal="Packing advice for a trip", agent="weather-demo", inputs={"cities": args.cities},
                  path=args.out, clock=FakeClock(), deterministic=True) as rec:
        advice = agent(rec, rec.inputs)
        rec.set_outcome(advice)
    print(f"recorded {rec.run_id} -> {args.out}")
    for city, text in advice.items():
        print(f"  {city}: {text}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
