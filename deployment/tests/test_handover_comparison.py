"""Paired native-slot replay on recorded site conditions with injected outages.

Both arms use the captured 23:00 opening energy and a forecast issued at
23:20. They receive the same schedule and site trace through 23:35. A blocked
transport pauses reconciliation while the native clock continues. Withdrawal
at 23:30 is a synthetic schedule revision. The write count includes cleanup.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from continuous_evaluation import physical_trace
from planner_backtest import historical_margin, HOUSE, POLICY
from recorder_history import FIXTURE, load_history
from recorder_replay import BIN, bin_start, planning_inputs
from custom_components.house_battery_control.charge_authorization import ChargeAuthorization
from custom_components.house_battery_control.inverters.schedule import installation_schedule
from custom_components.house_battery_control.inverters.solis import SolisInverter
from custom_components.house_battery_control.inverters.solis.controls import SolisAdapter, read_state
from custom_components.house_battery_control.model import SlotDirection
from custom_components.house_battery_control.planners import (
    Energy, GridChargingWindow, Interval, Observation, PlanningRequest, Power, RelaxationPlanner,
    Schedule, ScheduleInterval, SimulationState, Simulator, SimulatorParams, State,
)
from custom_components.house_battery_control.tests.test_solis import FakeHA, LONDON, fixture

START = datetime(2026, 11, 15, 23, 20, tzinfo=UTC)
BOUNDARY = START + timedelta(minutes=10)
END = START + timedelta(minutes=15)
MINUTE = timedelta(minutes=1)
ZERO = Decimal(0)


@dataclass
class Ledger:
    """Realised battery flows, accrued site cost, and adapter work over 15 minutes."""

    charge_kwh: Decimal = ZERO
    discharge_kwh: Decimal = ZERO
    closing_kwh: Decimal = ZERO
    cost_pence: Decimal = ZERO
    missed_forcing_kwh: Decimal = ZERO
    obsolete_active_minutes: int = 0
    writes: int = 0


class ClockDrivenSolis(SolisInverter):
    """Drive real reconciliation at virtual clock ticks, with controllable availability."""

    async def _run(self) -> None:
        pass

    async def settle(self) -> None:
        """Complete the verified writes possible at the current instant."""
        for _ in range(32):
            if not await self._reconcile():
                return
        raise AssertionError("slot writes failed to converge")


@pytest.fixture(scope="module")
def recorded_case() -> tuple[Schedule, Energy, SimulatorParams]:
    history = load_history(FIXTURE.with_name("continuous.json.gz"))
    opening_bin = bin_start(START)
    row = history.rows[opening_bin]
    params, ev = planning_inputs(history, START, "infinite_ev")
    state = State(Observation(Energy(row.opening), row.opening_at))
    result = RelaxationPlanner().plan(PlanningRequest(params, state, ev, POLICY, reserve_margin=historical_margin(params.horizon)))
    prefix = installation_schedule(result, START, ChargeAuthorization(START))
    first, following = prefix
    assert first.interval == Interval(START, BOUNDARY) and first.forced_battery_power == -5
    assert following.interval == Interval(BOUNDARY, END) and following.forced_battery_power == 5
    trace = physical_trace(history, opening_bin, opening_bin + 2 * BIN)
    site = tuple(r for rows in trace.values() for r in rows)
    actual = SimulatorParams(Interval(START, END), HOUSE, site,
                             (GridChargingWindow(following.interval, True),), None, Power(Decimal("7.4")), ())
    return prefix, row.opening, actual


async def replay(case: tuple[Schedule, Energy, SimulatorParams], *, prearm: bool, delay: int, withdraw: bool) -> Ledger:
    """Apply one fixed plan, then meter physical effects of the installed native fields."""
    prefix, opening, actual = case
    config, entities = fixture()
    for entity in entities.values():
        entity["last_updated"] = START
    entities[config.persistent.inverter_time_entity_id]["state"] = START.isoformat()
    entities[config.telemetry.battery_voltage_entity_id]["state"] = "50"
    hass = FakeHA(entities)
    at = START
    device = ClockDrivenSolis(SolisAdapter(hass, config, timezone=LONDON), HOUSE.battery_capacity,
                              Decimal(10), now=lambda: at)
    simulator = Simulator(actual)
    state = SimulationState(START, opening, None, None)
    totals = Ledger()
    try:
        while at < END:
            entities[config.telemetry.state_of_charge_entity_id]["state"] = str(state.battery_energy * 100 / HOUSE.battery_capacity)
            entities[config.telemetry.device_timestamp_entity_id]["state"] = str(at.timestamp())
            if at == START:
                await device.install(prefix if prearm else prefix[:1])
            if at == BOUNDARY:
                await device.install(() if withdraw else prefix[1:])
            if not BOUNDARY <= at < BOUNDARY + delay * MINUTE:
                await device.settle()

            snapshot = read_state(hass, config, now=at)
            local = at.astimezone(LONDON)
            minute = local.hour * 60 + local.minute
            active = [d for s in snapshot.slots for d in (s.charge, s.discharge)
                      if d.enabled and any(a <= minute < b for a, b in d.schedule.ranges())]
            assert len(active) <= 1
            interval = Interval(at, at + MINUTE)
            requested = None if withdraw and at >= BOUNDARY else (prefix[0] if at < BOUNDARY else prefix[1])
            if active:
                direction, = active
                kw = direction.current.current_value * Decimal(50) / 1000
                power = Power(kw if direction.key.direction == SlotDirection.CHARGE else -kw)
                target = Energy(direction.target_soc.current_value * HOUSE.battery_capacity / 100)
                command = ScheduleInterval(interval, power, target)
                if requested is None:
                    totals.obsolete_active_minutes += 1
            else:
                command = ScheduleInterval(interval, None)
            if requested is not None and requested.forced_battery_power != command.forced_battery_power:
                totals.missed_forcing_kwh += abs(requested.forced_battery_power) / 60
            for segment in simulator.transitions(state, command):
                tariff = next(r for r in actual.forecast if r.interval.start <= segment.start.at < r.interval.end)
                totals.charge_kwh += segment.battery_charge
                totals.discharge_kwh += segment.battery_discharge
                totals.cost_pence += 100 * (segment.grid_import * tariff.import_price
                                            - segment.grid_export * tariff.export_price
                                            + segment.battery_discharge * POLICY.cycle_cost / HOUSE.discharge_efficiency)
                state = segment.end
            at += MINUTE
        await device.install(())
        await device.settle()
        totals.writes = len(hass.calls)
        totals.closing_kwh = state.battery_energy
        return totals
    finally:
        await device.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("delay", "withdraw"), [(0, False), (3, False), (3, True)])
async def test_paired_handover(recorded_case: tuple[Schedule, Energy, SimulatorParams], delay: int, withdraw: bool) -> None:
    current = await replay(recorded_case, prearm=False, delay=delay, withdraw=withdraw)
    pair = await replay(recorded_case, prearm=True, delay=delay, withdraw=withdraw)
    print(f"delay={delay}m withdrawn={withdraw}")
    for name, score in (("current", current), ("prearmed", pair)):
        print(f"{name}: {score.writes} writes, {score.charge_kwh:.4f} kWh charged, "
              f"{score.discharge_kwh:.4f} kWh discharged, {score.cost_pence:.3f}p cost, "
              f"{score.closing_kwh:.4f} kWh closing, {score.missed_forcing_kwh:.4f} kWh missed, "
              f"{score.obsolete_active_minutes} min obsolete")
    if delay == 0:
        assert current == pair
    elif withdraw:
        assert current.obsolete_active_minutes == 0 and pair.obsolete_active_minutes == delay
        assert pair.writes > current.writes
    else:
        assert abs(current.missed_forcing_kwh - Decimal(".25")) < Decimal("1e-12")
        assert pair.missed_forcing_kwh == 0
        assert abs(pair.charge_kwh - current.charge_kwh - Decimal(".25")) < Decimal("1e-12")
