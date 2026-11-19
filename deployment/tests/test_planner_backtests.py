"""Economic backtests for a household battery, priced in GBP and kWh."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TypeVar
import sys

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "files/custom_components/house_battery_control"))
try:
    from planners import (
        BatteryParameters, BatteryPolicy, Efficiency, Energy, EnergyTargetRange, EVParameters,
        EVState, ForecastInterval, GridChargingWindow, Interval, LegacyPlanner, Observation,
        Planner, PlanningRequest, Power, Price, SimulatedInterval, SimulationState,
        Simulator, SimulatorParams, State, TariffClassification,
    )
    from planners.legacy import CycleMemory
finally:
    sys.path.pop(0)

D = Decimal
START = datetime.fromisoformat("2026-09-22T16:00:00+01:00")
STATIC = START + timedelta(hours=7, minutes=30)
END = STATIC + timedelta(hours=6)
FIXTURE_PATH = (Path(__file__).resolve().parents[1] / "files/custom_components/house_battery_control/tests"
                / "scenarios/projections/iog_ev_finished_2026_09_22.yaml")
IDLE_EV = yaml.safe_load(FIXTURE_PATH.read_text())
FINISH = datetime.fromisoformat(IDLE_EV["observed"]["ev_power"][-1]["at"])
PEAK = TariffClassification.PEAK
DYNAMIC = TariffClassification.DYNAMIC_OFF_PEAK
OVERNIGHT = TariffClassification.STATIC_OFF_PEAK
StrategyState = TypeVar("StrategyState")
WEAR = Price(D(".02"))
PLANNER = LegacyPlanner(timedelta(minutes=10))


def hours(start: datetime, end: datetime) -> Decimal:
    return D((end - start) // timedelta(microseconds=1)) / 3_600_000_000


def forecast(start: datetime, end: datetime, tariff: TariffClassification,
             load: str, pv: str, buy: str, sell: str) -> ForecastInterval:
    duration = hours(start, end)
    return ForecastInterval(Interval(start, end), Energy(D(pv) * duration), Energy(D(load) * duration),
                            Price(D(buy)), Price(D(sell)), tariff)


def equipment(capacity: str, charge: str, discharge: str, efficiency: str) -> BatteryParameters:
    targets = EnergyTargetRange(Energy(D("1")), Energy(D(capacity)), Energy(D(".1")))
    return BatteryParameters(Energy(D(capacity)), Energy(D("1")), Power(D(charge)), Power(D(discharge)),
                             Efficiency(D(efficiency)), Efficiency(D(efficiency)), targets, targets)


def initial_request(params: SimulatorParams, stored: str, ev: EVState | None) -> PlanningRequest[CycleMemory]:
    now = params.horizon.start
    return PlanningRequest(params, State(Observation(Energy(D(stored)), now), Observation(None, now)),
                           ev, BatteryPolicy(Energy(D("0")), WEAR))


@dataclass(frozen=True)
class Score:
    imports: Decimal
    revenue: Decimal
    wear: Decimal

    @property
    def net(self) -> Decimal:
        return self.imports - self.revenue + self.wear


def score(rows: tuple[SimulatedInterval, ...], req: PlanningRequest[StrategyState]) -> Score:
    imports = revenue = wear = D(0)
    for row in rows:
        rate = next(f for f in req.simulator_params.forecast if f.interval.start <= row.start.at < f.interval.end)
        assert row.end.at <= rate.interval.end
        imports += row.grid_import * rate.import_price
        revenue += row.grid_export * rate.export_price
        wear += row.battery_discharge / req.simulator_params.battery_parameters.discharge_efficiency * req.battery_policy.cycle_cost
    return Score(imports, revenue, wear)


def test_hand_calculated_arbitrage() -> None:
    change = START + timedelta(hours=1)
    end = change + timedelta(hours=1)
    params = SimulatorParams(
        Interval(START, end), equipment("10", "3.125", "2", ".8"),
        (forecast(START, change, PEAK, ".5", "0", ".4", ".30"),
         forecast(change, end, OVERNIGHT, ".5", "0", ".08", ".18")),
        (GridChargingWindow(Interval(change, end), True),), None, Power(D("7.4")), (),
    )
    req = initial_request(params, "10", None)
    result = PLANNER.plan(req)
    # At most 2 AC kWh can leave before the price changes. They cover
    # 0.5 load and sell 1.5. Restoring 2.5 stored kWh needs 3.125 AC kWh.
    assert result.simulation[-1].end.battery_energy == 10
    actual = score(result.simulation, req)
    assert actual == Score(D(".29"), D(".45"), D(".05"))
    assert actual.net == D("-.11")


def evening() -> PlanningRequest[CycleMemory]:
    gap = START + timedelta(hours=2)
    restart = START + timedelta(hours=5)
    forecast_rows = (
        forecast(START, gap, DYNAMIC, ".6", "1.2", ".07", ".15"),
        forecast(gap, restart, PEAK, ".8", ".25", ".30", ".15"),
        forecast(restart, STATIC, DYNAMIC, ".5", "0", ".07", ".15"),
        forecast(STATIC, END, OVERNIGHT, ".3", "0", ".07", ".15"),
    )
    dispatches = (Interval(START, gap), Interval(restart, STATIC))
    params = SimulatorParams(
        Interval(START, END), equipment("24", "5", "5", ".95"), forecast_rows,
        (GridChargingWindow(Interval(START, START + timedelta(minutes=30)), True),
         GridChargingWindow(Interval(START + timedelta(minutes=30), gap), False),
         GridChargingWindow(dispatches[1], False), GridChargingWindow(Interval(STATIC, END), True)),
        EVParameters(Energy(D(63)), Efficiency(D(1))), Power(D("7.4")), dispatches,
    )
    return initial_request(params, "18", EVState(Energy(D(20))))


@dataclass(frozen=True)
class Replay:
    rows: tuple[SimulatedInterval, ...]
    confirmed: tuple[Interval, ...]


def replay(planner: Planner[StrategyState], req: PlanningRequest[StrategyState], early: bool) -> Replay:
    """Apply only the current control up to the next observation or control boundary."""
    params = req.simulator_params
    assert req.ev_state is not None
    initial_ev = req.ev_state.battery_energy
    if early:
        # The planner first learns the EV is full at FINISH. The physical
        # starting SOC differs from the estimate but EV power is identical until then.
        initial_ev = Energy(D(63) - D("7.4") * (2 + hours(START.replace(hour=21), FINISH)))
    state = SimulationState(params.horizon.start, req.state.battery_energy.value, initial_ev, None)
    physical = Simulator(replace(params, grid_charging_windows=(
        *(GridChargingWindow(dispatch, False) for dispatch in params.ev_charging_intervals),
        GridChargingWindow(Interval(STATIC, END), True),
    )))
    confirmed: list[Interval] = []
    previous = None
    installed = None
    rows = []
    while state.at < END:
        now = state.at
        expiry = now.replace(minute=30 * (now.minute // 30), second=0, microsecond=0) + timedelta(minutes=30)
        windows = []
        for dispatch in params.ev_charging_intervals:
            left = max(now, dispatch.start)
            if left >= dispatch.end:
                continue
            if left == now and (state.ev_battery_energy < 63 or state.qualified_grid_charging_until):
                confirmed_end = min(expiry, dispatch.end)
                windows.append(GridChargingWindow(Interval(left, confirmed_end), True))
                left = confirmed_end
            if left < dispatch.end:
                windows.append(GridChargingWindow(Interval(left, dispatch.end), False))
        windows.append(GridChargingWindow(Interval(STATIC, END), True))
        current = replace(params, horizon=Interval(now, END), grid_charging_windows=tuple(windows))
        if early and now < FINISH:
            observed_ev = Energy(req.ev_state.battery_energy + state.ev_battery_energy - initial_ev)
        else:
            observed_ev = state.ev_battery_energy
        observed = State(Observation(state.battery_energy, now), Observation(installed, now))
        result = planner.plan(replace(req, simulator_params=current, state=observed,
                                      ev_state=EVState(observed_ev), previous_result=previous))
        first = result.schedule[0]
        end = min(first.interval.end, expiry)
        if early and now < FINISH:
            end = min(end, FINISH)
        control = replace(first, interval=Interval(now, end))
        if any(window.confirmed and window.interval.start <= now < window.interval.end for window in windows):
            confirmed.append(control.interval)
        realised = physical.step(state, control)
        rows.extend(realised)
        state = realised[-1].end
        installed = first.forced_battery_power
        previous = result
    return Replay(tuple(rows), tuple(confirmed))


@pytest.mark.parametrize("early", [False, True], ids=["evening-dispatch", "ev-finishes-early"])
def test_evening_benchmark(early: bool) -> None:
    req = evening()
    realised = replay(PLANNER, req, early)
    rows = realised.rows
    at_static = next(row.start.battery_energy for row in rows if row.start.at == STATIC)
    full = next(row.end.at for row in rows if row.end.at > STATIC and row.end.battery_energy == 24)
    pre_export = sum(row.grid_export for row in rows if row.end.at <= STATIC)
    recharge = sum(row.battery_charge for row in rows if row.start.at >= STATIC)
    cycling = sum(row.battery_discharge for row in rows if row.start.at >= full)
    ev = sum(row.ev_consumption for row in rows)
    actual = score(rows, req)
    # Baselines use four decimals so incidental Decimal division rounding
    # does not obscure meaningful changes in cost or household energy flows.
    def rounded(value: Decimal) -> Decimal:
        return value.quantize(D(".0001"))

    # Each pair gives the continuing-dispatch and early-finish legacy baselines.
    baselines = {
        "import cost": (actual.imports, "4.9384", "3.5593"),
        "export revenue": (actual.revenue, "3.6463", "3.3565"),
        "wear cost": (actual.wear, ".6112", ".5815"),
        "net cost": (actual.net, "1.9032", ".7844"),
        "stored at 23:30": (at_static, "18.8352", "2.4729"),
        "evening grid export": (pre_export, "13.3500", "18.8692"),
        "overnight AC recharge": (recharge, "18.3416", "26.2685"),
        "AC discharge after full": (cycling, "11.6584", "3.7315"),
        "morning shortfall": (D(24) - rows[-1].end.battery_energy, ".0124", ".5000"),
    }
    for label, (value, normal, finished) in baselines.items():
        assert rounded(value) == D(finished if early else normal), label
    expected_ev = D("7.4") * (2 + hours(START.replace(hour=21), FINISH)) if early else D("33.3")
    assert abs(ev - expected_ev) < D("1e-20")
    assert rows[0].start.at == START and rows[-1].end.at == END
    assert all(a.end == b.start for a, b in zip(rows, rows[1:]))
    if early:
        expiry = START.replace(hour=21, minute=30)
        at_finish = next(row.end for row in rows if row.end.at == FINISH)
        assert at_finish.ev_battery_energy == 63 and at_finish.qualified_grid_charging_until == expiry
        assert any(i.start <= FINISH < i.end for i in realised.confirmed)
        for checkpoint in IDLE_EV["steps"]:
            at = datetime.fromisoformat(checkpoint["at"])
            assert any(i.start <= at < i.end for i in realised.confirmed) == checkpoint["charge_allowed"]
        assert all(row.battery_charge == 0 for row in rows if expiry <= row.start.at < STATIC)
