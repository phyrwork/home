"""Run paired planner comparisons over fixed or randomly sampled recorder windows."""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
import multiprocessing
from pathlib import Path
import random
import secrets
import subprocess
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from recorder_history import History, Row

STEP = timedelta(minutes=30)
TAIL = timedelta(hours=12)
SCHEMES = ("legacy", "assumed_ev_soc", "infinite_ev")
BANDS = ((12, 47), (48, 95), (96, 144))  # Half-hour counts, with disjoint endpoints.


def november(day: int, hour: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, tzinfo=UTC)


FIXED = {
    "split_12": (november(12, 16), november(13, 16)),
    "split_13": (november(13, 12), november(14, 12)),
    "late_15": (november(15, 16), november(16, 16)),
    "unusual_19": (november(19, 5) + STEP, november(20, 5) + STEP),
    "continuous_72h": (november(12), november(15)),
}


@dataclass(frozen=True)
class Window:
    """Scored half-open interval and its sampling stratum."""

    label: str
    start: datetime
    end: datetime


def random_windows(rows: dict[datetime, Row], seed: int, count: int) -> list[Window]:
    """Sample paired windows in balanced, shuffled duration bands."""
    rng = random.Random(seed)
    # Count consecutive usable half-hours backwards, including the forecast tail.
    coverage: dict[datetime, int] = {}
    for at in sorted(rows, reverse=True):
        coverage[at] = 1 + coverage.get(at + STEP, 0)
    tail_slots = TAIL // STEP
    bands = []
    windows = []
    longest = max(coverage.values(), default=0)
    for _ in range(count):
        if not bands:
            bands = list(BANDS)
            rng.shuffle(bands)
        lo, hi = bands.pop()
        possible = [n for n in range(lo, hi + 1) if longest >= n + tail_slots]
        if not possible:
            raise ValueError(f"No complete window in duration band {lo / 2}–{hi / 2} hours")
        n = rng.choice(possible)
        starts = sorted(at for at, available in coverage.items()
                        if available >= n + tail_slots and rows[at].opening is not None)
        if not starts:
            raise ValueError(f"No observed opening energy for {n / 2} hour window")
        start = rng.choice(starts)
        windows.append(Window(f"random_{lo // 2}h_band", start, start + n * STEP))
    return windows


def evening_windows(rows: dict[datetime, Row], seed: int) -> list[Window]:
    """Draw one complete 24-hour replay per realised pre-static cheap-period count."""
    rng = random.Random(seed)
    groups: dict[int, list[datetime]] = {}
    for start in sorted(rows):
        if (start.hour, start.minute) != (12, 0):
            continue
        if rows[start].opening is None or any(start + i * STEP not in rows for i in range(72)):
            continue
        cheap = [rows[start + i * STEP].buy < Decimal(".21447") for i in range(23)]
        periods = sum(value and (i == 0 or not cheap[i - 1]) for i, value in enumerate(cheap))
        groups.setdefault(periods, []).append(start)
    windows = []
    for periods, starts in sorted(groups.items()):
        start = rng.choice(starts)
        windows.append(Window(f"evening_{periods}_cheap_periods", start, start + timedelta(days=1)))
    return windows


def first_difference(left, right):
    """Find the earliest differing installed control, ignoring equivalent replans."""
    i = j = 0
    while i < len(left) and j < len(right):
        a, b = left[i], right[j]
        if a[2:] != b[2:]:
            return {"at": max(a[0], b[0]), "legacy_power_target": a[2:], "search_power_target": b[2:]}
        if a[1] <= b[1]:
            i += 1
        if b[1] <= a[1]:
            j += 1
    return None


def compare(job: tuple[Window, History]) -> dict:
    """Evaluate all three planners against the same physical window."""
    from recorder_replay import run

    window, history = job
    i = window.start
    fallbacks = 0
    while i < window.end:
        fallbacks += history.rows[i].ev_meter_fallback
        i += STEP
    scores = {scheme: asdict(run(history, window.start, window.end, scheme, external_events_only=True)) for scheme in SCHEMES}
    controls = {s: scores[s].pop("controls") for s in SCHEMES}
    differences = {s: first_difference(controls["legacy"], controls[s]) for s in SCHEMES[1:]}
    if len({scores[s]["ev_consumption"] for s in SCHEMES}) != 1:
        raise ValueError(f"Different realised charger consumption in {window}")
    hours = Decimal((window.end - window.start) // STEP) / 2
    delta = {scheme: (scores[scheme]["net"] - scores["legacy"]["net"]) * 2400 / hours
             for scheme in SCHEMES[1:]}
    return {**asdict(window), "hours": hours, "scores": scores, "difference_pence_per_day": delta,
            "first_difference": differences, "charger_meter_fallback_bins": fallbacks}


def summarize(windows: list[dict]) -> dict:
    """Return duration-weighted cost per day and mean paired saving per sampled window."""
    if not windows:
        return {}
    days = sum(w["hours"] for w in windows) / 24
    return {
        "windows": len(windows),
        "sampled_days_including_overlap": days,
        "gbp_per_day": {s: sum(w["scores"][s]["net"] for w in windows) / days for s in SCHEMES},
        "mean_saving_gbp_per_window": {
            s: sum(w["scores"]["legacy"]["net"] - w["scores"][s]["net"] for w in windows) / len(windows)
            for s in SCHEMES[1:]},
    }


def fuzz_history(snapshot: Path | None) -> tuple[History, str]:
    """Load retained recorder data for a fuzz run, then discard any temporary export."""
    from recorder_history import FIXTURE, load_snapshot

    with TemporaryDirectory(prefix="planner-fuzz-") as directory:
        if snapshot is None:
            snapshot = Path(directory) / "recorder.jsonl.gz"
            with FIXTURE.with_name("export.sql").open("rb") as query, snapshot.open("wb") as output:
                subprocess.run(
                    ["ssh", "-o", "BatchMode=yes", "root@homeassistant.local",
                     "set -o pipefail; sqlite3 -readonly /config/home-assistant_v2.db | gzip -1c"],
                    stdin=query, stdout=output, check=True,
                )
        return load_snapshot(snapshot), sha256(snapshot.read_bytes()).hexdigest()


def main() -> None:
    from recorder_history import FIXTURE, load_history

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--random-count", type=int, default=0)
    parser.add_argument("--snapshot", type=Path,
                        help="reuse a private export for fuzzing instead of pulling current HA history")
    parser.add_argument("--skip-fixed", action="store_true")
    parser.add_argument("--evenings", action="store_true",
                        help="also sample by number of separated cheap periods between noon and 23:30")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.random_count < 0 or args.workers < 1:
        parser.error("count must be nonnegative and workers positive")
    seed = args.seed if args.seed is not None else secrets.randbits(64)
    jobs = []
    hashes = {}
    if not args.skip_fixed:
        fixed = load_history()
        hashes["fixed"] = sha256(FIXTURE.read_bytes()).hexdigest()
        jobs.extend((Window(name, *ends), fixed) for name, ends in FIXED.items())
    if args.random_count or args.evenings:
        history, hashes["fuzz"] = fuzz_history(args.snapshot)
        windows = random_windows(history.rows, seed, args.random_count)
        if args.evenings:
            windows.extend(evening_windows(history.rows, seed))
        jobs.extend((window, history) for window in windows)
    tests = Path(__file__).parent
    sources = [*sorted((tests.parent / "files/custom_components/house_battery_control/planners").rglob("*.py")),
               *sorted(tests.glob("recorder_*.py")), tests / "planner_backtest.py",
               tests.parent / "files/custom_components/house_battery_control/planner.py"]
    versions = {str(src.relative_to(tests.parent)): sha256(src.read_bytes()).hexdigest() for src in sources}
    report = {"settlement": "half-hour sensitivity with modelled household load",
              "decision_clock": "common external events", "cold_start": "unforced", "finite_ev_arrival_soc_percent": 75,
              "initial_ev_capacity_kwh": 63, "source_sha256": versions, "seed": seed, "data_sha256": hashes,
              "lookahead_hours": 12, "schemes": SCHEMES, "windows": []}
    print(f"Seed {seed}", flush=True)
    with ProcessPoolExecutor(args.workers, mp_context=multiprocessing.get_context("spawn")) as pool:
        for row in pool.map(compare, jobs):
            report["windows"].append(row)
            print(row["label"], row["start"], *(f'{row["scores"][s]["net"]:.4f}' for s in SCHEMES),
                  flush=True)
    ordinary = [w for w in report["windows"] if w["label"].startswith("random_")]
    report["random_summary"] = summarize(ordinary)
    report["random_by_band"] = {label: summarize([w for w in ordinary if w["label"] == label])
                                for label in sorted({w["label"] for w in ordinary})}
    args.report.write_text(json.dumps(report, default=str, indent=2) + "\n")


if __name__ == "__main__":
    main()
