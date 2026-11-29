"""Benchmark the three planners on the fixed unlimited-EV recorder scenarios."""

from __future__ import annotations

from decimal import Decimal
import json
import resource
import subprocess
import sys
from time import perf_counter

from custom_components.house_battery_control.planners import Energy, RelaxationPlanner, StateSpacePlanner
from planner_backtest import HOUSE
from recorder_comparison import FIXED
from recorder_history import load_history
from recorder_replay import run


def measure(window: str, name: str) -> dict:
    """Measure replay after ingestion and capture peak RSS for the whole worker."""
    history = load_history()
    start, end = FIXED[window]
    planners = {
        "legacy": "legacy",
        "heuristic": RelaxationPlanner(),
        "search": StateSpacePlanner(energy_step=Energy(HOUSE.battery_capacity / Decimal(100))),
    }
    clock = perf_counter()
    result = run(history, start, end, "infinite_ev", planner=planners[name], external_events_only=True)
    seconds = perf_counter() - clock
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {"net_gbp": result.net, "closing_kwh": result.closing_energy,
            "opening_kwh": result.opening_energy, "decisions": result.decisions,
            "ev_kwh": result.ev_consumption, "seconds": round(seconds, 3),
            "peak_rss_mib": round(rss / (2**20 if sys.platform == "darwin" else 1024), 2)}


def compare(window: str) -> dict:
    """Run planner workers serially and verify comparable input and event counts."""
    scores = {}
    for name in ("legacy", "heuristic", "search"):
        output = subprocess.check_output([sys.executable, __file__, window, name], text=True)
        scores[name] = json.loads(output)
    for key in ("opening_kwh", "decisions", "ev_kwh"):
        if len({Decimal(str(score[key])) for score in scores.values()}) != 1:
            raise ValueError(f"Mismatched {key} in {window}")
    start, end = FIXED[window]
    return {"window": window, "start": start, "end": end, "scores": scores}


if __name__ == "__main__":
    if len(sys.argv) == 3:
        print(json.dumps(measure(sys.argv[1], sys.argv[2]), default=str))
    else:
        for label in FIXED:
            print(json.dumps(compare(label), default=str), flush=True)
