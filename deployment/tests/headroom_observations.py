"""Event-clock sensitivity using recorded present-tense permissions and dispatch revisions."""

from bisect import bisect_right
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
import json
from math import ceil
from time import perf_counter

from headroom_continuous import DispatchExperiment
from test_headroom_backtests import (
    DATA,
    GridChargingWindow,
    Interval,
    Observation,
    OperatingCost,
    Price,
    Simulator,
    State,
    T,
    cases,
    physical_request,
    scenario,
)


def observed_request(case, tick, stored, record):
    """Use only the latest observations at this decision and the published future mask."""
    _, buy, expiry, drawing, mask = record
    bin_index, offset = divmod(tick, 6)
    req = scenario(case, bin_index, stored, mask, 49 if offset else 48)
    params = req.simulator_params
    now = case.start + timedelta(minutes=tick * 5)
    horizon = Interval(now, now + timedelta(hours=24))
    first = params.forecast[0]
    current = Interval(now, first.interval.end)
    static = first.import_tariff is T.STATIC_OFF_PEAK
    permitted_until = case.start + timedelta(seconds=expiry)
    confirmed = permitted_until > now
    tariff = (
        T.STATIC_OFF_PEAK
        if static
        else T.DYNAMIC_OFF_PEAK
        if confirmed or Decimal(buy) < Decimal(".1")
        else T.PEAK
    )
    rows = [
        replace(
            first,
            interval=current,
            import_tariff=tariff,
            import_price=Price(Decimal(".066") if confirmed else Decimal(buy)),
            house_consumption=first.house_consumption * (6 - offset) / 6,
        ),
        *params.forecast[1:],
    ]
    if offset:
        last = rows[-1]
        rows[-1] = replace(
            last,
            interval=Interval(last.interval.start, horizon.end),
            house_consumption=last.house_consumption * offset / 6,
        )
    windows = [w for w in params.grid_charging_windows if w.interval.start >= current.end]
    if static or confirmed:
        windows.insert(
            0,
            GridChargingWindow(current if static else Interval(now, min(current.end, permitted_until)), True),
        )
    opportunities = [i for i in params.ev_charging_intervals if i.start >= current.end]
    if drawing:
        opportunities.insert(0, current)
    return replace(
        req,
        state=State(Observation(stored, now)),
        simulator_params=replace(
            params,
            horizon=horizon,
            forecast=tuple(rows),
            grid_charging_windows=tuple(windows),
            ev_charging_intervals=tuple(opportunities),
        ),
    )


def evaluate(job, *, model=None):
    name, mode = job
    data = DATA if name != "2026-11-25" else DATA.with_name("headroom_holdout.json")
    case = cases(data)[name]
    events = json.loads(DATA.with_name("headroom_observations.json").read_text())[name]
    updates = [r[0] for r in events]
    decisions = set(range(0, 210, 6)).union(updates)
    stored = Decimal("32.1536") * case.opening_soc / 100
    if model is None:
        model = DispatchExperiment(mode)
    cost = peak = charged = Fraction(0)
    times = []
    for tick in range(210):
        record = events[bisect_right(updates, tick) - 1]
        index = tick // 6
        if tick in decisions:
            req = observed_request(case, tick, stored, record)
            start = perf_counter()
            plan = model.plan(req)
            times.append(perf_counter() - start)
        realised = physical_request(case, index, stored)
        row = realised.simulator_params.forecast[tick % 6]
        period = row.interval
        expiry = case.start + timedelta(seconds=record[2])
        windows = ()
        if row.import_tariff is T.STATIC_OFF_PEAK:
            windows = (GridChargingWindow(period, True),)
        elif expiry > period.start:
            windows = (GridChargingWindow(Interval(period.start, min(expiry, period.end)), True),)
        params = replace(
            realised.simulator_params, horizon=period, forecast=(row,), grid_charging_windows=windows
        )
        sim = Simulator(params)
        state = replace(realised.initial_simulation_state, at=period.start)
        score = OperatingCost(realised)
        for leg in plan.schedule:
            left, right = max(leg.interval.start, period.start), min(leg.interval.end, period.end)
            if left >= right:
                continue
            segment = sim.step(state, replace(leg, interval=Interval(left, right)))
            cost += score(segment)
            peak += score.peak_import(segment)
            if row.import_tariff is T.DYNAMIC_OFF_PEAK:
                charged += sum(Fraction(s.battery_charge) for s in segment)
            state = segment[-1].end
        assert state.at == period.end
        stored = state.battery_energy
    return (
        name,
        mode,
        float(cost * 100),
        float(stored),
        float(peak),
        float(charged),
        len(times),
        model.comparisons,
        sorted(times)[ceil(len(times) * 0.95) - 1],
        max(times),
    )


if __name__ == "__main__":
    dates = json.loads(DATA.with_name("headroom_observations.json").read_text())
    with ProcessPoolExecutor(4) as pool:
        for result in pool.map(
            evaluate,
            [
                (date, mode)
                for date in dates
                for mode in (
                    "current",
                    "opening",
                    "peak-opening",
                    "additional-export",
                    "next-qualification",
                    "1/20",
                    "1/5",
                )
            ],
        ):
            print(json.dumps(result), flush=True)
