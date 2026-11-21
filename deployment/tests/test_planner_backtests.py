"""Economic backtests for a household battery, priced in GBP and kWh."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from time import perf_counter_ns
from typing import TypeVar
import sys
import tracemalloc

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "files/custom_components/house_battery_control"))
try:
    from planners import (
        BatteryParameters, BatteryPolicy, Efficiency, Energy, EnergyTargetRange, EVParameters,
        EVState, ForecastInterval, GridChargingWindow, Interval, LegacyPlanner, Observation,
        Planner, PlanningRequest, PlanningResult, Power, Price, ScheduleInterval, SimulatedInterval, SimulationState,
        Simulator, SimulatorParams, State, TariffClassification,
    )
    from planners.legacy import CycleMemory
    from planners.search import SearchPlanner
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
class TerminalTarget:
    """Minimum stored energy required at the scenario deadline."""

    energy: Energy
    deadline: datetime


ARBITRAGE_TARGET = TerminalTarget(Energy(D("10")), START + timedelta(hours=2))
EV_EVENING_TARGET = TerminalTarget(Energy(D("24")), END)


@dataclass(frozen=True)
class Score:
    imports: Decimal
    revenue: Decimal
    wear: Decimal
    shortfall: Energy
    inventory_credit: Decimal

    @property
    def adjusted_cost(self) -> Decimal:
        return self.net - self.inventory_credit

    @property
    def net(self) -> Decimal:
        return self.imports - self.revenue + self.wear

    @property
    def comparable_cost(self) -> Decimal | None:
        """Cost eligible for comparison within this scenario."""
        return self.net if self.shortfall == 0 else None


def score(rows: tuple[SimulatedInterval, ...], params: SimulatorParams,
          policy: BatteryPolicy, target: TerminalTarget) -> Score:
    if not rows or rows[-1].end.at != target.deadline or params.horizon.end != target.deadline:
        raise ValueError("terminal energy must be evaluated at the scenario deadline")
    imports = revenue = wear = D(0)
    for row in rows:
        rate = next(f for f in params.forecast if f.interval.start <= row.start.at < f.interval.end)
        assert row.end.at <= rate.interval.end
        imports += row.grid_import * rate.import_price
        revenue += row.grid_export * rate.export_price
        wear += row.battery_discharge / params.battery_parameters.discharge_efficiency * policy.cycle_cost
    shortfall = Energy(max(D(0), target.energy - rows[-1].end.battery_energy))
    battery = params.battery_parameters
    opening = max(D(0), rows[0].start.battery_energy - battery.minimum_energy)
    closing = max(D(0), rows[-1].end.battery_energy - battery.minimum_energy)
    # Assume the final interval's export price continues beyond the deadline.
    net_export = rate.export_price * battery.discharge_efficiency - policy.cycle_cost
    return Score(imports, revenue, wear, shortfall, (closing - opening) * net_export)


def report(name: str, target: TerminalTarget, actual: Score) -> None:
    eligibility = "eligible" if actual.comparable_cost is not None else "excluded"
    print(f"{name}: {target.energy} kWh by {target.deadline.isoformat()}, "
          f"shortfall {actual.shortfall:.4f} kWh, import £{actual.imports:.4f}, export revenue £{actual.revenue:.4f}, "
          f"wear £{actual.wear:.4f}, net £{actual.net:.4f}, adjusted £{actual.adjusted_cost:.4f}, "
          f"target comparison {eligibility}")


class TimedPlanner(Planner[StrategyState]):
    """Collect wall time around each ordinary plan call in one scenario."""

    def __init__(self, planner: Planner[StrategyState]) -> None:
        self.planner = planner
        self.times_ns: list[int] = []
        self.first_request: PlanningRequest[StrategyState] | None = None

    def plan(self, request: PlanningRequest[StrategyState]) -> PlanningResult[StrategyState]:
        if self.first_request is None:
            self.first_request = request
        start = perf_counter_ns()
        result = self.planner.plan(request)
        self.times_ns.append(perf_counter_ns() - start)
        return result


def compare(name: str, target: TerminalTarget, legacy: Score, search: Score,
            legacy_planner: TimedPlanner, search_planner: TimedPlanner) -> None:
    report(f"{name} search", target, search)
    print(f"Search savings vs legacy: operating £{legacy.net - search.net:.4f}, "
          f"inventory-adjusted £{legacy.adjusted_cost - search.adjusted_cost:.4f}")
    for label, planner in (("legacy", legacy_planner), ("search", search_planner)):
        times = planner.times_ns
        print(f"{label}: {len(times)} plan calls, {sum(times) / 1e9:.3f} s total, "
              f"{sum(times) / len(times) / 1e6:.3f} ms mean, {max(times) / 1e6:.3f} ms max")
    # Re-evaluate only the opening forecast, outside the measured plan calls.
    assert isinstance(search_planner.planner, SearchPlanner) and search_planner.first_request is not None
    tracemalloc.start()
    try:
        opening = search_planner.planner.search(search_planner.first_request)
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    gap = "unknown" if opening.gap is None else f"£{float(opening.gap):.6g}"
    print(f"Opening search ({opening.domain}): {opening.candidate_count} candidates, "
          f"{opening.simulated_edges} scored edges, {opening.reached_states} graph states, {peak_bytes / 1024:.0f} KiB peak, gap upper bound {gap}")


def timed_planners() -> tuple[TimedPlanner[CycleMemory], TimedPlanner[None]]:
    search = SearchPlanner(cycle_phase_duration=timedelta(minutes=10), allow_uncertified=True)
    return TimedPlanner(PLANNER), TimedPlanner(search)


def test_hand_calculated_arbitrage() -> None:
    change = START + timedelta(hours=1)
    end = ARBITRAGE_TARGET.deadline
    params = SimulatorParams(
        Interval(START, end), equipment("10", "3.125", "2", ".8"),
        (forecast(START, change, PEAK, ".5", "0", ".4", ".30"),
         forecast(change, end, OVERNIGHT, ".5", "0", ".08", ".18")),
        (GridChargingWindow(Interval(change, end), True),), None, Power(D("7.4")), (),
    )
    req = initial_request(params, "10", None)
    legacy, search = timed_planners()
    result = legacy.plan(req)
    # At most 2 AC kWh can leave before the price changes. They cover
    # 0.5 load and sell 1.5. Restoring 2.5 stored kWh needs 3.125 AC kWh.
    assert result.simulation[-1].end.battery_energy == 10
    actual = score(result.simulation, params, req.battery_policy, ARBITRAGE_TARGET)
    report("Hand-calculated arbitrage legacy", ARBITRAGE_TARGET, actual)
    searched = score(search.plan(req).simulation, params, req.battery_policy, ARBITRAGE_TARGET)
    compare("Hand-calculated arbitrage", ARBITRAGE_TARGET, actual, searched, legacy, search)
    # With zero terminal value both hours reward maximal discharge: 3 AC kWh
    # exported, 1 AC kWh of load supplied and 5 stored kWh withdrawn.
    assert searched == Score(D(0), D(".72"), D(".10"), Energy(D(5)), D("-.62"))
    assert actual == Score(D(".29"), D(".45"), D(".05"), Energy(D(0)), D(0))
    assert actual.adjusted_cost == actual.net
    assert actual.comparable_cost == D("-.11")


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
    legacy, search = timed_planners()
    realised = replay(legacy, req, early)
    rows = realised.rows
    at_static = next(row.start.battery_energy for row in rows if row.start.at == STATIC)
    full = next(row.end.at for row in rows if row.end.at > STATIC and row.end.battery_energy == 24)
    pre_export = sum(row.grid_export for row in rows if row.end.at <= STATIC)
    recharge = sum(row.battery_charge for row in rows if row.start.at >= STATIC)
    cycling = sum(row.battery_discharge for row in rows if row.start.at >= full)
    actual = score(rows, req.simulator_params, req.battery_policy, EV_EVENING_TARGET)
    name = "EV finishes early" if early else "Evening dispatch"
    report(f"{name} legacy", EV_EVENING_TARGET, actual)
    search_replay = replay(search, req, early)
    searched = score(search_replay.rows, req.simulator_params, req.battery_policy, EV_EVENING_TARGET)
    compare(name, EV_EVENING_TARGET, actual, searched, legacy, search)
    search_at_static = next(row.start.battery_energy for row in search_replay.rows if row.start.at == STATIC)
    search_pre_export = sum(row.grid_export for row in search_replay.rows if row.end.at <= STATIC)
    print(f"At 23:30, stored energy (legacy/search) {at_static:.3f}/{search_at_static:.3f} kWh, "
          f"prior exports {pre_export:.3f}/{search_pre_export:.3f} kWh")
    assert actual.comparable_cost is None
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
        "morning shortfall": (actual.shortfall, ".0124", ".5000"),
    }
    for label, (value, normal, finished) in baselines.items():
        assert rounded(value) == D(finished if early else normal), label
    expected_ev = D("7.4") * (2 + hours(START.replace(hour=21), FINISH)) if early else D("33.3")
    for run in (realised, search_replay):
        ev = sum(row.ev_consumption for row in run.rows)
        assert abs(ev - expected_ev) < D("1e-20")
        assert run.rows[0].start.at == START and run.rows[-1].end.at == END
        assert all(a.end == b.start for a, b in zip(run.rows, run.rows[1:]))
        if early:
            expiry = START.replace(hour=21, minute=30)
            at_finish = next(row.end for row in run.rows if row.end.at == FINISH)
            assert at_finish.ev_battery_energy == 63 and at_finish.qualified_grid_charging_until == expiry
            assert any(i.start <= FINISH < i.end for i in run.confirmed)
            for checkpoint in IDLE_EV["steps"]:
                at = datetime.fromisoformat(checkpoint["at"])
                assert any(i.start <= at < i.end for i in run.confirmed) == checkpoint["charge_allowed"]
            assert all(row.battery_charge == 0 for row in run.rows if expiry <= row.start.at < STATIC)


@dataclass(frozen=True)
class HistoricalSlot:
    forecast: ForecastInterval
    charging: Interval | None
    charger_energy: Energy


def history_slots(source: str, start: datetime, end: datetime) -> list[HistoricalSlot]:
    """Build fixed weather, demand and tariff inputs for a recorder-backed replay."""
    import csv
    from zoneinfo import ZoneInfo
    from custom_components.house_battery_control.planner import forecast_load

    profile = forecast_load(now=start, horizon_end=end, timezone=ZoneInfo("Europe/London"))
    slots = []
    with (Path(__file__).parent / "fixtures/planner_history" / f"{source}.csv").open() as stream:
        for raw in csv.DictReader(stream):
            at = datetime.fromisoformat(raw["start_utc"])
            if not start <= at < end:
                continue
            interval = Interval(at, at + timedelta(minutes=30))
            tariff = PEAK
            buy = D(raw["import_gbp_kwh"])
            if (at.hour, at.minute) >= (23, 30) or (at.hour, at.minute) < (5, 30):
                tariff = OVERNIGHT
            elif buy < D(".21447"):  # Midpoint of recorded 6.6p and 36.294p rates.
                tariff = DYNAMIC
            load = next(i.energy_kwh for i in profile if i.interval.start <= at < i.interval.end) / 2
            charger = D(raw["charger_w"]) / 2000
            charging = None
            if D(raw["charger_w"]) > 50:
                # Equivalent 7.5 kW pulse preserves metered AC energy in each bin.
                micros = int((charger / D("7.5") * 3_600_000_000).to_integral_value())
                charging = Interval(at, at + timedelta(microseconds=micros))
                assert charging.end <= interval.end
            else:
                load += charger  # Standby is site demand and cannot qualify a dispatch.
            row = ForecastInterval(interval, Energy(D(raw["solar_w"]) / 2000), Energy(load),
                                   Price(buy), Price(D(raw["export_gbp_kwh"])), tariff)
            slots.append(HistoricalSlot(row, charging, Energy(charger)))
    assert len(slots) == (end - start) // timedelta(minutes=30)
    assert all(s.forecast.interval.start == start + i * timedelta(minutes=30) for i, s in enumerate(slots))
    return slots


def historical_replay(planner: Planner[StrategyState] | None, slots: list[HistoricalSlot], soc: Decimal, target: TerminalTarget) -> Score:
    """Replan with measured conditions, retaining only the current confirmed dynamic slot."""
    capacity = Energy(D("32.1536"))
    step = Energy(capacity / 100)
    minimum = Energy(capacity / 10)
    targets = EnergyTargetRange(minimum, capacity, step)
    battery = BatteryParameters(capacity, minimum, Power(D(5)), Power(D(5)), Efficiency(D(".95")),
                                Efficiency(D(".95")), targets, targets)
    policy = BatteryPolicy(Energy(D(2)), Price(D(".0165")))
    stored = Energy(capacity * soc / 100)
    previous = None
    installed = None
    realised = []
    for i, slot in enumerate(slots):
        lookahead = slots[i:i + 24]  # Fixed 12-hour hindsight forecast, clipped at deadline.
        forecast_rows = tuple(s.forecast for s in lookahead)
        opportunities = tuple(s.charging for s in lookahead if s.charging is not None)
        windows = tuple(GridChargingWindow(s.forecast.interval, s.forecast.import_tariff is OVERNIGHT
                                          or (s is slot and s.charging is not None))
                        for s in lookahead if s.forecast.import_tariff.is_off_peak)
        # Unknown EV SOC: use enough headroom for the fixed demand in this
        # lookahead. No inter-period EV SOC is inferred from the home battery.
        ev_capacity = Energy(D(63))
        assert sum(s.charger_energy for s in lookahead) < ev_capacity
        now = slot.forecast.interval.start
        ev_energy = Energy(D(0))
        until = forecast_rows[-1].interval.end
        while now < slot.forecast.interval.end:
            params = SimulatorParams(Interval(now, until), battery, forecast_rows, windows,
                                     EVParameters(ev_capacity, Efficiency(D(1))), Power(D("7.5")), opportunities)
            request = PlanningRequest(params, State(Observation(stored, now), Observation(installed, now)),
                                      EVState(ev_energy), policy, previous)
            if planner is None:
                first = ScheduleInterval(slot.forecast.interval, None)
            else:
                previous = planner.plan(request)
                first = previous.schedule[0]
            stop = min(first.interval.end, slot.forecast.interval.end)
            rows = Simulator(params).step(SimulationState(now, stored, ev_energy, None),
                                          replace(first, interval=Interval(now, stop)))
            realised.extend(rows)
            now = stop
            stored = rows[-1].end.battery_energy
            ev_energy = rows[-1].end.ev_battery_energy
            installed = first.forced_battery_power
    assert all(a.end.battery_energy == b.start.battery_energy and a.end.at == b.start.at
               for a, b in zip(realised, realised[1:]))
    assert abs(sum(r.ev_consumption for r in realised)
               - sum(s.charger_energy for s in slots if s.charging)) < D(".000001")
    # Score the complete realised timeline against its original interval prices.
    full = replace(params, horizon=Interval(slots[0].forecast.interval.start, target.deadline),
                   forecast=tuple(s.forecast for s in slots))
    return score(tuple(realised), full, policy, target)


@pytest.mark.parametrize("source,start_text,hours_long,soc,net,shortfall,adjusted_saving", [
    ("2026-11-02", "2026-11-02T05:30", 48, "89.0681", "2.4290", "4.9351", "3.8183"),
    ("2026-11-10", "2026-11-10T05:30", 24, "99", "2.0452", ".6214", ".5889"),
    ("2026-11-16", "2026-11-16T05:30", 72, "99", ".6602", ".6214", "5.5347"),
    ("2026-11-16", "2026-11-17T05:30", 48, "99", "1.2954", ".6214", "4.5514"),
    ("2026-11-16", "2026-11-18T05:30", 24, "99", ".0662", ".6214", "1.4769"),
    ("2026-11-16", "2026-11-19T05:30", 16, "10", "2.2121", "0", ".8927"),
])
def test_recorder_history(source: str, start_text: str, hours_long: int, soc: str,
                          net: str, shortfall: str, adjusted_saving: str) -> None:
    start = datetime.fromisoformat(start_text + "+00:00")
    end = start + timedelta(hours=hours_long)
    # The unfinished failure day ends before overnight refill. Require its
    # initial inventory at the cutoff; completed morning cases require full.
    target = TerminalTarget(Energy(D("3.21536") if hours_long == 16 else D("32.1536")), end)
    slots = history_slots(source, start, end)
    legacy, search = timed_planners()
    actual = historical_replay(legacy, slots, D(soc), target)
    searched = historical_replay(search, slots, D(soc), target)
    baseline = historical_replay(None, slots, D(soc), target)
    report(f"{start_text} legacy", target, actual)
    compare(start_text, target, actual, searched, legacy, search)
    saving = baseline.adjusted_cost - actual.adjusted_cost
    assert saving.quantize(D(".0001")) == D(adjusted_saving)
    assert actual.net.quantize(D(".0001")) == D(net)
    assert actual.shortfall.quantize(D(".0001")) == D(shortfall)
    assert actual.comparable_cost == (actual.net if D(shortfall) == 0 else None)
