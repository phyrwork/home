"""Compare forecast uncertainty and candidate-generation designs on the common replay clock."""

import argparse
from concurrent.futures import ProcessPoolExecutor
import json

from fractions import Fraction

from headroom_continuous import DispatchExperiment
from test_headroom_backtests import DATA, cases, replay


def compare(job):
    name, case, mode, probability = job
    ledger, times = replay(
        case, None, planner=DispatchExperiment(str(probability) if mode == "weighted" else mode)
    )
    return name, mode, str(probability), ledger[-1], sorted(times)[33], max(times)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--holdout", action="store_true")
    args = parser.parse_args()
    panel = cases(DATA.with_name("headroom_holdout.json")) if args.holdout else cases()
    if args.holdout:
        panel = {k: v for k, v in panel.items() if k.startswith("2026-")}
    jobs = [
        (name, case, mode, p)
        for name, case in panel.items()
        for mode in (
            "current",
            "opening",
            "peak-opening",
            "additional-export",
            "slope",
            "symmetric",
            "weighted",
        )
        for p in ((Fraction(1, 20), Fraction(1, 5)) if mode == "weighted" else (Fraction(0),))
    ]
    with ProcessPoolExecutor(4) as pool:
        for row in pool.map(compare, jobs):
            print(json.dumps(row), flush=True)
