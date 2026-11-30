"""Out-of-panel check of alternative relaxation designs on the earlier continuous recorder fixture."""

from __future__ import annotations

from collections import Counter
from functools import cache
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from datetime import datetime
from fractions import Fraction
from math import ceil
import json

from continuous_evaluation import physical_trace
from recorder_history import FIXTURE, load_history
from recorder_replay import BIN, is_static, PEAK, PEAK_PRICE, Interval, Observation, RelaxationPlanner, Simulator, State, run
from custom_components.house_battery_control.planners.operating_cost import OperatingCost


from custom_components.house_battery_control.planners.heuristic.planner import (
    discharge_continuation,
    opening_continuation,
)
from custom_components.house_battery_control.planners.relaxation import relaxed_schedule


@cache
def next_denial_probabilities() -> dict[bool, Fraction]:
    """Fit next-midpoint denial conditional on current permission and a published next slot."""
    history = load_history(FIXTURE.with_name("continuous.json.gz"))
    labels = {False: Counter(), True: Counter()}
    for start in history.rows:
        now = start + BIN / 2
        later = now + BIN
        if is_static(now) or is_static(later) or start + BIN not in history.rows:
            continue
        if any(p.start <= later < p.end for p in history.plans(now)):
            labels[history.authorized(now)][history.authorized(later)] += 1
    return {confirmed: Fraction(counts[False], counts.total()) for confirmed, counts in labels.items()}


class CandidateExperiment(RelaxationPlanner):
    """Offer an additional relaxation reconstruction to the usual physical replay and ranking."""

    def __init__(self, mode: str) -> None:
        super().__init__()
        self.mode = mode

    def _alternatives(self, request, simulation):
        if self.mode == "slope":
            yield relaxed_schedule(request, early_export=True)[1]
            return
        yield from discharge_continuation(request, simulation)
        if self.mode == "symmetric":
            yield opening_continuation(request, simulation, None, None)
            params = request.simulator_params
            battery = params.battery_parameters
            ceiling = battery.charge_targets.at_most(battery.battery_capacity)
            if (
                ceiling is not None
                and Simulator(params).grid_charging_permission(request.initial_simulation_state)[0]
            ):
                yield opening_continuation(request, simulation, battery.maximum_charge_power, ceiling)


class DispatchExperiment:
    """Compare unlimited-EV openings, repricing a shortened current dynamic run at peak."""

    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.base = RelaxationPlanner()
        self.opening = CandidateExperiment("opening")
        self.symmetric = CandidateExperiment("symmetric")
        self.slope = CandidateExperiment("slope")
        self.comparisons = 0

    def plan(self, req):
        params = req.simulator_params
        first, *future = params.forecast
        tariff = first.import_tariff
        if self.mode == "opening":
            return self.opening.plan(req)
        if self.mode == "current":
            return self.base.plan(req)
        if self.mode == "slope":
            return self.slope.plan(req)
        if self.mode == "symmetric":
            return self.symmetric.plan(req)
        if self.mode == "additional-export":
            baseline = self.base.plan(req)
            if tariff is not PEAK:
                return baseline
            end = first.interval.end

            def exports(plan):
                sim = Simulator(params)
                state = req.initial_simulation_state
                total = Fraction(0)
                for leg in plan.schedule:
                    if state.at >= end:
                        break
                    cut = replace(leg, interval=Interval(state.at, min(leg.interval.end, end)))
                    rows = sim.step(state, cut)
                    total += sum(Fraction(row.grid_export) for row in rows)
                    state = rows[-1].end
                return total

            proposal = self.opening.plan(req)
            if proposal.schedule == baseline.schedule:
                return baseline
            return proposal if exports(proposal) > exports(baseline) else baseline
        next_slot = self.mode == "next-qualification"
        if tariff is PEAK and not next_slot:
            return self.opening.plan(req)
        if self.mode == "peak-opening" or (not tariff.is_dynamic and not (next_slot and tariff is PEAK)):
            return self.base.plan(req)
        proposal = self.opening.plan(req)
        cutoff = first.interval.end
        withdrawn_until = cutoff
        for row in future:
            if not row.import_tariff.is_dynamic:
                break
            withdrawn_until = row.interval.end
            if next_slot:
                break
        if withdrawn_until == cutoff:
            return proposal
        baseline = self.base.plan(req)

        def prefix(plan):
            return tuple(
                replace(x, interval=Interval(x.interval.start, min(x.interval.end, cutoff)))
                for x in plan.schedule
                if x.interval.start < cutoff
            )

        proposed, original = prefix(proposal), prefix(baseline)
        if proposed == original:
            return proposal
        self.comparisons += 1
        sim = Simulator(params)
        score = OperatingCost(req)
        shortened = replace(
            params,
            forecast=tuple(
                replace(f, import_tariff=PEAK, import_price=PEAK_PRICE)
                if cutoff <= f.interval.start < withdrawn_until
                else f
                for f in params.forecast
            ),
            grid_charging_windows=tuple(
                w
                for w in params.grid_charging_windows
                if w.confirmed or not cutoff <= w.interval.start < withdrawn_until
            ),
            ev_charging_intervals=tuple(
                Interval(max(x.start, withdrawn_until), x.end)
                for x in params.ev_charging_intervals
                if x.end > withdrawn_until
            ),
        )

        def expected_cost(commands):
            state = req.initial_simulation_state
            total = Fraction(0)
            for cmd in commands:
                rows = sim.step(state, cmd)
                total += score(rows)
                state = rows[-1].end
            if next_slot:
                now = params.horizon.start
                confirmed = any(
                    w.confirmed and w.interval.start <= now < w.interval.end
                    for w in params.grid_charging_windows
                )
                probability = next_denial_probabilities()[confirmed]
            else:
                probability = Fraction(self.mode)
            for branch, weight in ((params, 1 - probability), (shortened, probability)):
                tail = replace(
                    req,
                    simulator_params=replace(
                        branch,
                        horizon=Interval(cutoff, params.horizon.end),
                        forecast=tuple(future) if branch is params else branch.forecast[1:],
                    ),
                    state=State(Observation(state.battery_energy, cutoff)),
                    previous_result=None,
                )
                total += weight * self.symmetric.search(tail).cost
            return total

        return proposal if expected_cost(proposed) <= expected_cost(original) else baseline


def evaluate(mode: str, *, full_history: bool = False):
    history = load_history(FIXTURE.with_name("continuous.json.gz"))
    start = datetime.fromisoformat("2026-11-12T16:00+00:00")
    end = datetime.fromisoformat("2026-11-21T08:00+00:00" if full_history else "2026-11-15T16:00+00:00")
    times = []
    model = DispatchExperiment(mode)
    result = run(
        history,
        start,
        end,
        "infinite_ev",
        planner=model,
        physical=physical_trace(history, start, end),
        external_events_only=True,
        use_plan=True,
        decision_times=times,
    )
    return (
        mode,
        float(result.net * 100),
        float(result.closing_energy),
        result.decisions,
        model.comparisons,
        sorted(times)[ceil(0.95 * len(times)) - 1],
        max(times),
    )


if __name__ == "__main__":
    import argparse
    from functools import partial

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full-history", action="store_true")
    args = parser.parse_args()
    with ProcessPoolExecutor(4) as pool:
        for row in pool.map(
            partial(evaluate, full_history=args.full_history),
            ("current", "peak-opening", "additional-export", "1/20", "next-qualification")
            if args.full_history
            else ("current", "peak-opening", "additional-export", "slope", "symmetric", "1/20", "1/5"),
        ):
            print(json.dumps(row), flush=True)
