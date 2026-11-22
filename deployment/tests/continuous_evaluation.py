"""Run a continuous policy replay and emit cumulative half-hour checkpoints as CSV."""

import argparse
import csv
import gzip
import json
import sys
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from math import ceil

from recorder_history import FIXTURE, History, load_history
from recorder_replay import BIN, PEAK, Energy, ForecastInterval, HeuristicPlanner, Interval, Price, SearchPlanner, run


def physical_trace(history: History, start: datetime, end: datetime) -> dict[datetime, tuple[ForecastInterval, ...]]:
    """Combine timestamped charger watts, five-minute PV means and modelled household demand."""
    with gzip.open(FIXTURE.with_name("continuous-site.json.gz"), "rt") as source:
        data = json.load(source)
    streams = [{datetime.fromisoformat(t): Decimal(v) for t, v in data[key]} for key in ("ev_w", "pv_w")]
    output = {}
    if any(min(stream) > start for stream in streams):
        raise ValueError("missing initial site power")
    for at in range((end - start) // timedelta(minutes=5)):
        if start + at * timedelta(minutes=5) not in streams[1]:
            raise ValueError("missing five-minute PV settlement data")
    changes = sorted(set().union(*streams))
    indices = [sorted(stream) for stream in streams]
    at = start
    while at < end:
        stop = at + BIN
        rows = []
        for left, right in pairwise([at, *changes[bisect_right(changes, at):bisect_left(changes, stop)], stop]):
            ev, pv = (stream[times[bisect_right(times, left) - 1]] for stream, times in zip(streams, indices, strict=True))
            hours = Decimal((right - left) // timedelta(microseconds=1)) / 3_600_000_000
            row = history.rows[at]
            rows.append(ForecastInterval(Interval(left, right), Energy(pv * hours / 1000),
                                         Energy((row.load * 2 + ev / 1000) * hours),
                                         Price(row.buy), Price(row.sell), PEAK))
        output[at] = tuple(rows)
        at = stop
    return output


def main() -> None:
    """Write cumulative GBP flows and stored kWh on a common observation clock."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("planner", choices=("legacy", "heuristic", "search"))
    parser.add_argument("scheme", choices=("assumed_ev_soc", "infinite_ev"))
    parser.add_argument("start", type=datetime.fromisoformat)
    parser.add_argument("end", type=datetime.fromisoformat)
    args = parser.parse_args()
    history = load_history(FIXTURE.with_name("continuous.json.gz"))
    planners = {"legacy": "legacy", "heuristic": HeuristicPlanner(allow_uncertified=True),
                "search": SearchPlanner(energy_step=Energy(Decimal(".321536")))}
    writer = csv.writer(sys.stdout)
    writer.writerow(("at", "import_gbp", "export_gbp", "wear_gbp", "battery_kwh"))
    writer.writerow((args.start.isoformat(), 0, 0, 0, history.rows[args.start].opening))
    decision_times: list[float] = []
    run(history, args.start, args.end, args.scheme, planner=planners[args.planner],
        external_events_only=True, physical=physical_trace(history, args.start, args.end),
        checkpoint=lambda at, *values: writer.writerow((at.isoformat(), *values)),
        decision_times=decision_times, use_plan=True)
    p95 = sorted(decision_times)[ceil(len(decision_times) * .95) - 1]
    print(f"{len(decision_times)} decisions, p95 {p95:.3f}s, max {max(decision_times):.3f}s", file=sys.stderr)


if __name__ == "__main__":
    main()
