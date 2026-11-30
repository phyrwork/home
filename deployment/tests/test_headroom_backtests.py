"""Paired half-hour dispatch sensitivity cases for earlier battery export."""

from planner_experiments.planner import ExperimentalPlanner

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from fractions import Fraction
import json
from pathlib import Path
from time import perf_counter

import pytest

from custom_components.house_battery_control.planners import (BatteryParameters, BatteryPolicy, Efficiency, Energy, EnergyTargetRange,
                      EVChargeLimit, EVParameters, ForecastInterval, GridChargingWindow, Observation,
                      Interval, PlanningRequest, Power, Price, RelaxationPlanner, SimulatorParams, ReserveMarginInterval, Simulator,
                      State, TariffClassification)
from custom_components.house_battery_control.planners.operating_cost import OperatingCost

T = TariffClassification
DATA = Path(__file__).parent / "fixtures/planner_history/headroom_dispatch.json"
EMPTY = "0" * 24


@dataclass(frozen=True)
class Case:
    opening_soc: D
    actual: str
    publications: tuple[tuple[int, str], ...]
    early_discount: D = D(0)
    start: datetime = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
    pv_w: tuple[int, ...] = ()
    ev_w: tuple[int, ...] = ()
    rates: tuple[tuple[int, str, str], ...] = ()

    def span(self, start: int, end: int) -> Interval:
        return Interval(self.start + timedelta(minutes=start), self.start + timedelta(minutes=end))

    def forecast(self, event: int) -> str:
        return next(mask for when, mask in reversed(self.publications) if when <= event)


def cases(data_path: Path = DATA) -> dict[str, Case]:
    """Return fixed recorder dispatch traces and matched hypothetical interventions."""
    data = json.loads(data_path.read_text())
    result = {date: Case(D(str(row["opening_soc"])), row["dispatch"],
                         tuple(map(tuple, row["publications"])),
                         start=datetime.fromisoformat(date+"T12:00+00:00"), pv_w=tuple(row["pv_w"]),
                         ev_w=tuple(row["ev_w"]), rates=tuple(map(tuple, row["rates"]))) for date, row in data.items()}
    long = "0"*2 + "1"*12 + "0"*10
    for name, actual, publications in [
        ("stable", EMPTY, ((0, EMPTY),)),
        ("surprise", long, ((0, EMPTY), (2, long))),
        ("withdrawn", EMPTY, ((0, long), (2, EMPTY))),
    ]:
        result[name] = Case(D(92), actual, publications, D(".001"))
    result["flat-surprise"] = replace(result["surprise"], early_discount=D(0))
    result["low-reserve"] = replace(result["surprise"], opening_soc=D(16))
    return result


def scenario(case: Case, event: int, stored: D, mask: str, bins: int):
    """Build a noon-anchored model with known static tariff and published dynamic slots."""
    capacity = Energy(D("32.1536"))
    grid = EnergyTargetRange(Energy(D("3.21536")), capacity, Energy(D(".321536")))
    battery = BatteryParameters(capacity, grid.minimum, Power(D("5.3")), Power(D("5.3")),
                                Efficiency(D(".95")), Efficiency(D(".95")), grid, grid)
    forecast, windows, opportunities = [], [], []
    for k in range(event, event + bins):
        period = case.span(k*30, (k+1)*30)
        static = 23 <= k % 48 < 35
        dynamic = k < len(mask) and mask[k] == "1"
        tariff = T.STATIC_OFF_PEAK if static else T.DYNAMIC_OFF_PEAK if dynamic else T.PEAK
        export = D(".12") - (case.early_discount if k < 2 else D(0))
        forecast.append(ForecastInterval(period, Energy(D("0")), Energy(D(".25")),
                                         Price(D(".36294") if tariff is T.PEAK else D(".066")), Price(export), tariff))
        if dynamic:
            opportunities.append(period)
        if dynamic or static:
            windows.append(GridChargingWindow(period, static))
    horizon = case.span(event*30, (event+bins)*30)
    params = SimulatorParams(ev_charging_power=Power(D("7.4")), battery_parameters=battery, horizon=horizon, forecast=tuple(forecast),
                     grid_charging_windows=tuple(windows), ev_charging_intervals=tuple(opportunities),
                     ev_parameters=EVParameters(Energy(D("63")), Efficiency(D(".95"))),
                     ev_charge_limit=EVChargeLimit.UNLIMITED)
    margin = ReserveMarginInterval(horizon, Energy(D("2")), Energy(D("2")))
    return PlanningRequest(ev_state=None, state=State(Observation(Energy(stored), horizon.start)), simulator_params=params,
                   battery_policy=BatteryPolicy(Price(D(".01"))), reserve_margin=(margin,))


def physical_request(case: Case, event: int, stored: D):
    """Settle actual meter means and midpoint prices in successive five-minute bins."""
    req = scenario(case, event, stored, case.actual, 1)
    if not case.rates:
        return req
    forecast, windows = [], []
    for j in range(event*6, event*6+6):
        period = case.span(j*5, (j+1)*5)
        _, buy, sell = next(rate for rate in reversed(case.rates) if rate[0] <= j)
        static = event >= 23
        cheap = D(buy) < D(".10")
        tariff = T.STATIC_OFF_PEAK if static else T.DYNAMIC_OFF_PEAK if cheap else T.PEAK
        forecast.append(ForecastInterval(period, Energy(D(case.pv_w[j])/12000),
                        Energy((D(500)+case.ev_w[j])/12000), Price(D(buy)), Price(D(sell)), tariff))
        if static or (cheap and case.actual[event] == "1" and case.ev_w[j] > 1500):
            windows.append(GridChargingWindow(period, True))
    return replace(req, simulator_params=replace(req.simulator_params, forecast=tuple(forecast),
                   grid_charging_windows=tuple(windows), ev_charging_intervals=(), ev_parameters=None))


def replay(case: Case, premium: Fraction | None, *, planner=None, first_event: int = 0, opening_controls=None):
    """Replan on a rolling 24-hour forecast and settle only the first half hour on realised dispatch."""
    if planner is None:
        planner = ExperimentalPlanner(early_discharge_premium=premium)
    stored = D("32.1536") * case.opening_soc / 100
    cost = peak = dynamic_charge = Fraction(0)
    samples = []
    ledger = []
    for i in range(first_event, 35):
        req = scenario(case, i, stored, case.forecast(i), 48)
        started = perf_counter()
        plan = planner.plan(req)
        samples.append(perf_counter()-started)
        realised = physical_request(case, i, stored)
        params = realised.simulator_params
        sim = Simulator(params)
        state = realised.initial_simulation_state
        score = OperatingCost(realised)
        controls = opening_controls(req, plan) if i == first_event and opening_controls else plan.schedule
        for leg in controls:
            if leg.interval.start >= params.horizon.end:
                break
            cut = replace(leg, interval=Interval(leg.interval.start, min(leg.interval.end, params.horizon.end)))
            rows = sim.step(state, cut)
            cost += score(rows)
            peak += score.peak_import(rows)
            for row in rows:
                tariff = next(f.import_tariff for f in params.forecast if f.interval.start <= row.start.at < f.interval.end)
                if tariff is T.DYNAMIC_OFF_PEAK:
                    dynamic_charge += Fraction(row.battery_charge)
            state = rows[-1].end
        assert state.at == params.horizon.end
        stored = state.battery_energy
        ledger.append((float(cost*100), float(stored), float(peak), float(dynamic_charge)))
    return ledger, samples


@pytest.mark.parametrize("name", cases())
def test_dispatch_fixture_has_as_of_coverage(name: str) -> None:
    case = cases()[name]
    assert len(case.actual) == 24 and set(case.actual) <= {"0", "1"}
    assert case.publications[0][0] == 0
    assert all(len(mask) == 24 and set(mask) <= {"0", "1"} for _, mask in case.publications)


def test_premium_is_bounded_by_the_cheapest_forecast_witness() -> None:
    case = cases()["surprise"]
    req = scenario(case, 0, D("32.1536")*case.opening_soc/100, case.forecast(0), 48)
    baseline, strict, bounded = (ExperimentalPlanner(early_discharge_premium=p).search(req)
                                 for p in (None, Fraction(0), Fraction(1, 100)))
    assert strict.cost <= baseline.cost
    assert strict.cost <= bounded.cost <= strict.cost + Fraction(1, 100)
    for report in (baseline, strict, bounded):
        assert OperatingCost(req)(report.result.simulation) == report.cost


def test_limited_surplus_cannot_force_export_through_reserve() -> None:
    case = cases()["low-reserve"]
    req = scenario(case, 0, D("32.1536")*case.opening_soc/100, case.forecast(0), 48)
    for premium in (Fraction(0), Fraction(1, 100)):
        plan = ExperimentalPlanner(early_discharge_premium=premium).plan(req)
        for row in plan.simulation:
            if row.start.at >= case.start + timedelta(minutes=30):
                break
            assert row.grid_export == 0

@pytest.mark.parametrize("name", ["2026-11-28", "surprise"])
def test_paired_dispatch_replay(name: str) -> None:
    case = cases()[name]
    for premium in (None, Fraction(0), Fraction(1, 100)):
        ledger, decisions = replay(case, premium)
        assert len(ledger) == len(decisions) == 35
        for _, stored, peak_import, dynamic_charge in ledger:
            assert 3.21536 <= stored <= 32.1536
            assert peak_import >= 0 and dynamic_charge >= 0
        assert max(row[3] for row in ledger) > 0
        assert ledger[-1][1] >= 31.8


if __name__ == "__main__":
    from concurrent.futures import ProcessPoolExecutor
    jobs = [(name, label, case, premium) for name, case in cases().items()
            for label, premium in [("current", None), ("tie", Fraction(0)), ("1p", Fraction(1, 100))]]
    with ProcessPoolExecutor(max_workers=4) as pool:
        pending = [(name, label, pool.submit(replay, case, premium)) for name, label, case, premium in jobs]
        for name, label, future in pending:
            ledger, samples = future.result()
            print(json.dumps([name, label, ledger[22], ledger[-1], sorted(samples)[33], max(samples)]), flush=True)
