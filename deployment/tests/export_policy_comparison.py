"""Compare equal-cost export timing and reserve refill authority on two nine-day recorder panels."""

from planner_experiments.planner import ExperimentalPlanner

from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import gzip
import json
from itertools import product

from recorder_history import FIXTURE, load_history
from recorder_replay import BIN, PEAK, Energy, ForecastInterval, Interval, Price, RelaxationPlanner, run


def compare(job: tuple[int, str, bool, bool]) -> dict:
    """Settle one policy against five-minute measured site flows on the common recorder clock."""
    day, scheme, early, firm = job
    path = FIXTURE.with_name(f"policy-{day}.json.gz")
    history = load_history(path)
    with gzip.open(path, "rt") as source:
        measurements = json.load(source)["site_w"]
    start = datetime(2026, 11, day, tzinfo=UTC)
    cutoff = start + timedelta(days=9)
    end = cutoff + (timedelta(hours=7) if day == 21 else timedelta())
    physical = {}
    step = timedelta(minutes=5)
    assert len(measurements) == (end - start) // step
    for index, (pv, ev) in enumerate(measurements):
        at = start + index * step
        half = start + (index // 6) * BIN
        row = history.rows[half]
        physical.setdefault(half, []).append(ForecastInterval(
            Interval(at, at + step), Energy(Decimal(pv) / 12000), Energy(row.load / 6 + Decimal(ev) / 12000),
            Price(row.buy), Price(row.sell), PEAK))
    daily = []
    continuation = []
    def checkpoint(at, imports, exports, wear, energy):
        if at > cutoff:
            continuation.append([at.isoformat(), float((imports - exports + wear) * 100), float(energy)])
        elif at.hour == at.minute == 0:
            daily.append([at.isoformat(), float((imports - exports + wear) * 100), float(energy)])
    planner = (ExperimentalPlanner(prefer_earlier_export=early, confirmed_refills_only=firm)
               if early or firm else RelaxationPlanner())
    result = run(history, start, end, scheme, planner=planner, use_plan=True, external_events_only=True,
                 physical={at: tuple(rows) for at, rows in physical.items()}, checkpoint=checkpoint)
    return dict(start=day, scheme=scheme, early=early, firm=firm, daily=daily, continuation=continuation, decisions=result.decisions,
                imports=float(result.imports), revenue=float(result.revenue), wear=float(result.wear))


if __name__ == "__main__":
    with ProcessPoolExecutor(4) as workers:
        for record in workers.map(compare, product((12, 21), ("infinite_ev", "assumed_ev_soc"),
                                                   (False, True), (False, True))):
            print(json.dumps(record), flush=True)
