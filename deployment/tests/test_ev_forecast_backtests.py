"""Paired week-long replays of charger demand and dynamic-slot qualification."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from fractions import Fraction

import pytest

from decimal import Decimal as D

from custom_components.house_battery_control.planners import (
    Energy, EVChargeLimit, EVState, ForecastInterval, GridChargingWindow, Interval,
    Observation, Planner, PlanningRequest, SimulatedInterval, SimulationState, Simulator,
    SimulatorParams, State,
)
from custom_components.house_battery_control.planners.search import SearchPlanner
from planner_backtest import (
    CHARGER, CHEAP, DYNAMIC, EV, HOUSE, HOUSE_CAPACITY, OVERNIGHT, PEAK, PEAK_PRICE, PLANNER,
    POLICY, Score, TerminalTarget, history_slots, score,
)

START = datetime.fromisoformat("2026-10-30T05:30:00+00:00")
END = START + timedelta(days=7)


@dataclass(frozen=True)
class Visit:
    """Repeated daily connection with a known physical arrival SOC."""

    hour: int
    soc: int


def advertised(at: datetime) -> bool:
    """Return announced evening dispatch slots independently of actual charging."""
    return 17 <= at.hour < 20 or 21 <= at.hour < 23 or (at.hour == 23 and at.minute == 0)


def price(row: ForecastInterval, dynamic: bool) -> ForecastInterval:
    """Apply the assumed settlement tariff for the complete half-hour."""
    at = row.interval.start
    static = (at.hour, at.minute) >= (23, 30) or (at.hour, at.minute) < (5, 30)
    return replace(row, import_price=CHEAP if static or dynamic else PEAK_PRICE,
                   import_tariff=OVERNIGHT if static else DYNAMIC if dynamic else PEAK)


def forecast_request(rows: list[ForecastInterval], now: datetime, state: SimulationState,
                     connected: bool, confirmed: bool, drawing: bool, model: EVChargeLimit
                     ) -> tuple[SimulatorParams, EVState | None]:
    """Use known current permission and project later slots from the chosen EV model."""
    first = rows[0].interval
    # The current connection ends at 05:30. A future plug-in is observed on arrival.
    departure = now.replace(hour=5, minute=30, second=0, microsecond=0)
    if departure <= now:
        departure += timedelta(days=1)
    opportunities = tuple(r.interval for r in rows if connected and r.interval.start < departure
                          and advertised(r.interval.start) and (r.interval != first or drawing))
    params = SimulatorParams(Interval(now, rows[-1].interval.end), HOUSE, tuple(rows), (),
                             EV if connected else None, CHARGER, opportunities, ev_charge_limit=model)
    ev = None
    if connected and model is EVChargeLimit.BATTERY_CAPACITY:
        assert state.ev_battery_energy is not None
        ev = EVState(state.ev_battery_energy)
    draws = Simulator(params).expected_ev_charging(ev)
    forecast = []
    windows = []
    for row in rows:
        interval = row.interval
        active = any(draw.start < interval.end and interval.start < draw.end for draw in draws)
        discounted = confirmed if interval == first else active
        predicted = price(row, discounted)
        forecast.append(predicted)
        if predicted.import_tariff is OVERNIGHT or (interval == first and confirmed):
            windows.append(GridChargingWindow(interval, True))
        elif advertised(interval.start) and interval != first:
            windows.append(GridChargingWindow(interval, False))
    return replace(params, forecast=tuple(forecast), grid_charging_windows=tuple(windows)), ev


def run(planner: Planner, model: EVChargeLimit, visit: Visit, history: list[ForecastInterval]
        ) -> tuple[Score, int, Energy]:
    """Replay first actions against the same finite EV, prices and site demand."""
    state = SimulationState(START, Energy(HOUSE_CAPACITY * D(".75")), None, None)
    installed = previous = None
    realised: list[SimulatedInterval] = []
    tariffs = []
    qualified = 0
    for i, row in enumerate(history):
        interval = row.interval
        at = interval.start
        if at >= END:
            break
        if (at.hour, at.minute) == (5, 30):
            state = replace(state, ev_battery_energy=None, ev_energy_remainder=Fraction(0))
        if (at.hour, at.minute) == (visit.hour, 0):
            state = replace(state, ev_battery_energy=Energy(EV.battery_capacity * visit.soc / 100),
                            ev_energy_remainder=Fraction(0))
        connected = state.ev_battery_energy is not None
        active = (connected and advertised(at)
                  and Fraction(state.ev_battery_energy) + state.ev_energy_remainder < EV.battery_capacity)
        physical_tariff = price(row, active)
        tariffs.append(physical_tariff)
        qualified += int(active)
        windows = ((GridChargingWindow(interval, physical_tariff.import_tariff is OVERNIGHT),)
                   if active or physical_tariff.import_tariff is OVERNIGHT else ())
        physical = Simulator(SimulatorParams(interval, HOUSE, (physical_tariff,), windows, EV if connected else None,
                                             CHARGER, (interval,) if active else ()))
        while state.at < interval.end:
            now = state.at
            drawing = active and Fraction(state.ev_battery_energy) + state.ev_energy_remainder < EV.battery_capacity
            lookahead = history[i:i + 24]
            assert len(lookahead) == 24, "missing post-cutoff forecast coverage"
            params, ev = forecast_request(lookahead, now, state, connected, active, drawing, model)
            req = PlanningRequest(params, State(Observation(state.battery_energy, now), Observation(installed, now)),
                                  ev, POLICY, previous)
            previous = planner.plan(req)
            command = previous.schedule[0]
            installed = command.forced_battery_power
            stop = min(command.interval.end, interval.end)
            for step in physical.transitions(state, replace(command, interval=Interval(now, stop))):
                realised.append(step)
                state = step.end
                if drawing and state.ev_battery_energy == EV.battery_capacity and not state.ev_energy_remainder:
                    break  # The charger has stopped; both planners can observe this event.
    assert state.at == END
    actual = sum(s.ev_consumption for s in realised)
    duration = sum((r.interval.end - r.interval.start
                    for r in history[:48] if advertised(r.interval.start) and r.interval.start.hour >= visit.hour),
                   timedelta())
    nightly = min(EV.battery_capacity * (100 - visit.soc) / 100 / EV.charge_efficiency,
                  D(duration // timedelta(seconds=1)) / 3600 * CHARGER)
    assert abs(actual - 7 * nightly) < D("1e-18")
    full = replace(params, horizon=Interval(START, END), forecast=tuple(tariffs))
    return score(tuple(realised), full, POLICY, TerminalTarget(HOUSE_CAPACITY, END)), qualified, Energy(actual)


@pytest.mark.parametrize("visit", [Visit(17, 75), Visit(17, 50), Visit(17, 95), Visit(21, 75)],
                         ids=["typical", "half-full", "nearly-full", "late"])
def test_ev_information(visit: Visit) -> None:
    history = [slot.forecast for slot in history_slots("2026-10-30", START, END + timedelta(hours=12))]
    physical = []
    for model in EVChargeLimit:
        for name, planner in (("legacy", PLANNER), ("search", SearchPlanner(allow_uncertified=True))):
            value, count, ev_ac = run(planner, model, visit, history)
            physical.append((count, ev_ac.quantize(D(".000001"))))
            print(f"EV {visit.hour}h {visit.soc}% {model.value} {name} net={value.net:.4f} "
                  f"closing_kwh={value.closing_energy:.4f} shortfall={value.shortfall:.4f} "
                  f"qualified={count} ev_kwh={ev_ac:.4f}", flush=True)
    assert len(set(physical)) == 1


def test_arrival_forecasts_diverge_before_the_charger_stops() -> None:
    """A 75% arrival qualifies five half-hours while the optimistic model expects eleven."""
    at = START.replace(hour=17, minute=0)
    rows = [s.forecast for s in history_slots("2026-10-30", at, at + timedelta(hours=12))]
    stored = Energy(EV.battery_capacity * D(".75"))
    state = SimulationState(at, Energy(D(15)), stored, None)
    for model, count in ((EVChargeLimit.UNLIMITED, 11), (EVChargeLimit.BATTERY_CAPACITY, 5)):
        params, ev = forecast_request(rows, at, state, True, True, True, model)
        assert params.ev_parameters == EV
        assert params.ev_charge_limit is model
        assert sum(r.import_tariff is DYNAMIC for r in params.forecast) == count
        assert len(Simulator(params).expected_ev_charging(ev)) == count
        if model is EVChargeLimit.BATTERY_CAPACITY:
            assert ev == EVState(stored)
            finish = Simulator(params).expected_ev_charging(ev)[-1].end
            assert finish.replace(second=0, microsecond=0) == at.replace(hour=19, minute=14)
    disconnected, empty = forecast_request(rows, at, replace(state, ev_battery_energy=None),
                                           False, False, False, EVChargeLimit.UNLIMITED)
    assert empty is None and Simulator(disconnected).expected_ev_charging(empty) == ()
