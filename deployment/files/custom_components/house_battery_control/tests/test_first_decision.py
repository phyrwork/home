"""Compare effective controls from identical reduced incident inputs."""

from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from homeassistant.core import HomeAssistant

from custom_components.house_battery_control.config import BatteryConfig
from custom_components.house_battery_control.model import SlotDirection
from custom_components.house_battery_control.planner import Plan
from custom_components.house_battery_control.planners import (
    BatteryParameters, BatteryPolicy, Efficiency, Energy, EnergyTargetRange, ForecastInterval,
    GridChargingWindow, Interval, Observation, PlanningRequest, PlanningResult, Power, Price,
    SimulationState, Simulator, SimulatorParams, State, TariffClassification,
)
from custom_components.house_battery_control.planners.legacy import (
    CycleMemory, CyclePhase, CycleProgress, cycle_candidates, first_decision,
)
from custom_components.house_battery_control.tests.behavioral_replay import _config, load_scenario, replay_scenario


def compare_decision(
    plan: Plan, config: BatteryConfig, now: datetime, sample: datetime, soc: Decimal,
    horizon_end: datetime, cheap_end: datetime, tariff: TariffClassification,
    import_price: Decimal, export_price: Decimal, voltage: Decimal, reserve: Decimal,
    duration: timedelta, previous: PlanningResult[CycleMemory] | None = None,
) -> PlanningResult[CycleMemory]:
    """Recreate fixture conditions and compare both strategies at this timestamp."""
    capacity = config.capacity_kwh
    unit = capacity / 100
    targets = EnergyTargetRange(Energy(Decimal(0)), Energy(capacity), Energy(unit))
    maximum = Power(voltage * 100 / 1000)  # Fixture equipment supports 100 A.
    battery = BatteryParameters(Energy(capacity), Energy(config.minimum_energy_kwh), maximum, maximum,
                                Efficiency(config.charge_efficiency), Efficiency(config.discharge_efficiency),
                                targets, targets)
    zero = Energy(Decimal(0))
    horizon = Interval(now, horizon_end)
    cheap = Interval(now, cheap_end)
    forecast = (
        ForecastInterval(cheap, zero, zero, Price(import_price), Price(export_price), tariff),
        ForecastInterval(Interval(cheap_end, horizon_end), zero, zero, Price(Decimal(".30")),
                         Price(export_price), TariffClassification.PEAK),
    )
    windows = (GridChargingWindow(cheap, tariff is TariffClassification.STATIC_OFF_PEAK),)
    params = SimulatorParams(horizon, battery, forecast, windows, None, Power(Decimal("7.4")), ())
    stored = Energy(unit * soc)
    # Both original replays inject a reserve. Encode that same floor with
    # zero net load rather than inventing an unrecorded household forecast.
    policy = BatteryPolicy(Energy(reserve - config.minimum_energy_kwh), Price(Decimal(".0165")))
    installed = None
    if previous:
        installed = next((leg.forced_battery_power for leg in previous.schedule
                          if leg.interval.start <= now < leg.interval.end), None)
    request = PlanningRequest(params, State(Observation(stored, sample), Observation(installed, now)),
                              None, policy, previous)
    decision = first_decision(request, duration)
    assert plan.issue is None and plan.intent is not None
    for leg, old in zip(decision.schedule, plan.intent.segments, strict=True):
        assert leg.interval == Interval(max(now, old.start), old.end)
        sign = 1 if old.direction is SlotDirection.CHARGE else -1
        assert leg.forced_battery_power == sign * old.current * voltage / 1000
        assert leg.target_energy == old.target_soc * unit

    assert decision.state.last_cycle_observation_at == plan.cycle_observation_gate
    if plan.cycle_deadline is None:
        assert decision.state.cycle is None
    else:
        assert decision.state.cycle is not None
        assert decision.state.cycle.ends_at == plan.cycle_deadline
        phase = CyclePhase.DISCHARGING if plan.next_cycle_state.name == "CYCLE_DISCHARGING" else CyclePhase.RECHARGING
        assert decision.state.cycle.phase is phase

    # Package only this decision for the next recorded call.
    simulation = []
    state = SimulationState(now, stored, None, None)
    simulator = Simulator(params)
    for leg in decision.schedule:
        simulation.extend(simulator.step(state, leg))
        state = simulation[-1].end
    return PlanningResult(decision.state, now, decision.schedule, tuple(simulation))


@pytest.mark.asyncio
async def test_cycle_first_decisions(hass: HomeAssistant) -> None:
    path = Path(__file__).parent / "scenarios/full_soc_cycle_2026_08_31.yaml"
    fixture = load_scenario(path)
    replay = await replay_scenario(hass, path)
    end = datetime.fromisoformat(fixture["cheap_window"]["end"])
    previous = None
    for step, reference in zip(fixture["steps"], replay, strict=True):
        previous = compare_decision(
            reference.plan, _config().battery, reference.at, datetime.fromisoformat(step["device_timestamp"]),
            Decimal(step["soc_percent"]), end + timedelta(minutes=30), end, TariffClassification.STATIC_OFF_PEAK,
            Decimal(".07"), Decimal(".15"), Decimal("51.2"), Decimal("5"),
            timedelta(minutes=fixture["cycle_duration_minutes"]), previous,
        )


def test_cycle_deadline_during_repeated_clock_hour() -> None:
    """A ten-minute phase can cross from the first 01:50 to the second 01:00."""
    london = ZoneInfo("Europe/London")
    deadline = datetime(2026, 10, 25, 1, 50, tzinfo=london, fold=0)
    progress = CycleProgress(CyclePhase.DISCHARGING, deadline)
    duration = timedelta(minutes=10)
    before = datetime(2026, 10, 25, 1, 55, tzinfo=london, fold=0)
    after = datetime(2026, 10, 25, 1, 10, tzinfo=london, fold=1)
    recharge, = cycle_candidates(progress, before, duration, True)
    assert recharge.phase is CyclePhase.RECHARGING
    assert recharge.ends_at.isoformat() == "2026-10-25T01:00:00+00:00"
    assert list(cycle_candidates(progress, after, duration, True)) == []
