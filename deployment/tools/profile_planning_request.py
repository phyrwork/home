"""Run the search once at a historical decision time with a configurable horizon."""

import argparse
from contextlib import suppress
from dataclasses import replace
from datetime import datetime, timedelta
import json
import multiprocessing
import resource
import signal
import time
import tracemalloc
from types import FrameType

from custom_components.house_battery_control.planners import Interval, Observation, PlanningRequest, State
from custom_components.house_battery_control.planners.search import StateSpacePlanner
from profile_backtests import limit_reached, print_measurement
from planner_backtest import historical_margin, POLICY
from recorder_history import load_history
from recorder_replay import planning_inputs


def main() -> None:
    """Build and score the first request of a recorder replay without running a trajectory."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("start", type=datetime.fromisoformat)
    parser.add_argument("--minutes", type=int, default=720)
    parser.add_argument("--scheme", choices=("assumed_ev_soc", "infinite_ev"), default="assumed_ev_soc")
    parser.add_argument("--allocation-snapshot-seconds", type=float,
                        help="sample live Python allocations this many seconds into the solve")
    parser.add_argument("--isolate-solver", action="store_true",
                        help="measure a fresh worker receiving the prepared request")
    parser.add_argument("--seconds", type=float, default=60, help="isolated worker time limit")
    parser.add_argument("--mib", type=int, default=512, help="isolated worker RSS limit")
    args = parser.parse_args()
    if args.seconds <= 0 or args.mib <= 0:
        parser.error("time and RSS limits must be positive")
    if args.allocation_snapshot_seconds is not None and args.allocation_snapshot_seconds <= 0:
        parser.error("allocation snapshot delay must be positive")
    if not 1 <= args.minutes <= 720:
        parser.error("use a horizon of 1 to 720 minutes")
    history = load_history()
    row = history.rows[args.start]
    params, ev = planning_inputs(history, args.start, args.scheme)
    end = args.start + timedelta(minutes=args.minutes)
    params = replace(params, horizon=Interval(args.start, end))
    state = State(Observation(row.opening, row.opening_at))
    request = PlanningRequest(params, state, ev, POLICY, reserve_margin=historical_margin(params.horizon))
    if args.isolate_solver:
        context = multiprocessing.get_context("spawn")
        worker = context.Process(target=solve, args=(request, args.minutes, args.allocation_snapshot_seconds))
        start = time.monotonic()
        worker.start()
        reason = None
        try:
            while worker.is_alive():
                reason = limit_reached(worker.pid, start, args.seconds, args.mib)
                if reason:
                    with suppress(ProcessLookupError):
                        worker.kill()
                    break
                worker.join(0.05)
        finally:
            if worker.is_alive():
                with suppress(ProcessLookupError):
                    worker.kill()
            worker.join()
        # Only the search worker has exited. The spawn resource tracker exits
        # when the parent interpreter shuts down.
        peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        print_measurement(reason, worker.exitcode, start, peak)
        raise SystemExit(124 if reason else worker.exitcode)
    solve(request, args.minutes, args.allocation_snapshot_seconds)


def solve(request: PlanningRequest[None], minutes: int, snapshot_seconds: float | None) -> None:
    """Solve the prepared request without opening the recorder archive."""
    if snapshot_seconds is not None:
        def sample_allocations(signum: int, frame: FrameType | None) -> None:
            """Print an allocation snapshot without retaining it through the solve."""
            entries = tracemalloc.take_snapshot().statistics("lineno")
            print(json.dumps({"live_python_mib": sum(entry.size for entry in entries) / 2 ** 20,
                              "largest_allocations": [str(entry) for entry in entries[:8]]}), flush=True)

        tracemalloc.start()
        signal.signal(signal.SIGALRM, sample_allocations)
        signal.setitimer(signal.ITIMER_REAL, snapshot_seconds)
    start = time.monotonic()
    result = StateSpacePlanner().search(request)
    print(json.dumps({"opening_kwh": str(request.state.battery_energy.value), "horizon_minutes": minutes,
                      "solve_seconds": round(time.monotonic() - start, 4),
                      "cost_gbp": float(result.cost), "schedule_intervals": len(result.result.schedule),
                      "simulated_edges": result.simulated_edges, "reached_states": result.reached_states}))


if __name__ == "__main__":
    main()
