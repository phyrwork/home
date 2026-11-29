"""Regressions for plan ownership, native lease renewal and independent clocks."""

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock

from homeassistant.core import HomeAssistant

from custom_components.house_battery_control.controller import Controller
from custom_components.house_battery_control.model import ControllerHealth
from custom_components.house_battery_control.planners import (
    Interval, PlanningRequest, PlanningResult, Power, ScheduleInterval, Simulator,
)
from test_live_integration import START, bind_clock, populate, register_solis_services, solar, until


async def test_startup_releases_inherited_charge_while_first_forecast_is_blocked(
    hass: HomeAssistant, monkeypatch,
) -> None:
    start = START.replace(hour=17)
    bind_clock(monkeypatch, start)
    settings = populate(hass, start, dynamic=True)
    controller = Controller(hass, settings)
    writes = register_solis_services(hass, controller._now)
    charge = settings.solis.slots[0].charge
    hass.states.async_set(charge.time_entity_id, "17:00-17:30", timestamp=start.timestamp())
    hass.states.async_set(charge.enable_entity_id, "on", timestamp=start.timestamp())
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_forecast(*args):
        entered.set()
        await release.wait()
        return solar(start)

    monkeypatch.setattr("custom_components.house_battery_control.planner.solar_forecast", slow_forecast)
    started = asyncio.create_task(controller.async_start())
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await until(lambda: hass.states.is_state(charge.enable_entity_id, "off"))
        assert writes == [(charge.enable_entity_id, "off")]
        assert not started.done()
    finally:
        release.set()
        await started
        await controller.async_stop()


async def test_prearmed_successor_keeps_its_native_expiry_across_replans(
    hass: HomeAssistant, monkeypatch,
) -> None:
    hass.config.time_zone = "Europe/London"
    advance = bind_clock(monkeypatch, START)
    settings = populate(hass, START)
    soc = settings.solis.telemetry.state_of_charge_entity_id
    hass.states.async_set(soc, "60", hass.states.get(soc).attributes, timestamp=START.timestamp())
    controller = Controller(hass, settings)
    writes = register_solis_services(hass, controller._now)
    monkeypatch.setattr("custom_components.house_battery_control.planner.solar_forecast",
                        AsyncMock(return_value=solar(START)))
    starts = []
    boundary = START + timedelta(minutes=4)

    def schedule(request: PlanningRequest[None]) -> PlanningResult[None]:
        params = request.simulator_params
        starts.append(params.horizon.start)
        battery = params.battery_parameters
        legs = (
            ScheduleInterval(Interval(params.horizon.start, boundary), Power(-battery.maximum_discharge_power),
                             battery.discharge_targets.minimum),
            ScheduleInterval(Interval(boundary, params.horizon.end), battery.maximum_charge_power,
                             battery.charge_targets.maximum),
        )
        state = request.initial_simulation_state
        rows = []
        simulator = Simulator(params)
        for leg in legs:
            rows.extend(simulator.step(state, leg))
            state = rows[-1].end
        return PlanningResult(None, params.horizon.start, legs, tuple(rows))

    monkeypatch.setattr(controller.planner, "plan", schedule)
    try:
        await controller.async_start()
        charge = settings.solis.slots[0].charge
        await until(lambda: controller.data.schedule_confirmed_at is not None)
        assert hass.states.is_state(charge.enable_entity_id, "on")
        assert hass.states.is_state(charge.time_entity_id, "05:04-05:15")
        initial_writes = writes.copy()
        advance(60)
        await hass.async_block_till_done()
        await until(lambda: controller.data.schedule_confirmed_at is not None)
        assert starts == [START, START + timedelta(minutes=1)]
        assert writes == initial_writes
    finally:
        await controller.async_stop()


async def test_wall_clock_rollback_releases_future_plan_and_reschedules_from_monotonic_time(
    hass: HomeAssistant, monkeypatch,
) -> None:
    start = START + timedelta(seconds=20)
    now = start
    elapsed = 0
    timers = {}

    def track(hass, callback, at):
        timers[callback] = at
        return lambda: timers.pop(callback, None)

    monkeypatch.setattr(Controller, "_now", staticmethod(lambda: now))
    monkeypatch.setattr(Controller, "_monotonic", staticmethod(lambda: elapsed))
    monkeypatch.setattr("custom_components.house_battery_control.controller.async_track_point_in_utc_time", track)
    settings = populate(hass, START)
    controller = Controller(hass, settings)
    register_solis_services(hass, controller._now)
    monkeypatch.setattr("custom_components.house_battery_control.planner.solar_forecast",
                        AsyncMock(return_value=solar(START)))
    enabled = settings.solis.slots[0].charge.enable_entity_id
    try:
        await controller.async_start()
        await until(lambda: hass.states.is_state(enabled, "on"))
        now = START + timedelta(seconds=10)
        elapsed = 40
        # Deliver the already-queued event after NTP corrects the wall clock.
        wake, _ = timers.popitem()
        wake(now)
        await until(lambda: hass.states.is_state(enabled, "off"))
        assert controller.data.health is ControllerHealth.DEGRADED
        assert controller.data.installed_schedule == ()
        wake, at = timers.popitem()
        assert at == now + timedelta(seconds=20)
        now = at
        elapsed = 60
        wake(now)
        await until(lambda: hass.states.is_state(enabled, "on"))
        assert controller.data.health is ControllerHealth.HEALTHY
    finally:
        await controller.async_stop()


async def test_control_readback_source_time_survives_missing_reports_and_snapshot_refresh(
    hass: HomeAssistant, monkeypatch,
) -> None:
    advance = bind_clock(monkeypatch, START)
    settings = populate(hass, START)
    controller = Controller(hass, settings)
    register_solis_services(hass, controller._now)
    monkeypatch.setattr("custom_components.house_battery_control.planner.solar_forecast",
                        AsyncMock(return_value=solar(START)))
    try:
        await controller.async_start()
        await until(lambda: controller.data.schedule_confirmed_at is not None)
        reported_at = START - timedelta(minutes=2)
        controller._inverter_report(START, None, reported_at)
        assert controller.data.last_controls_read_at == reported_at
        controller._inverter_report(None, "network unavailable", None)
        assert controller.data.last_controls_read_at == reported_at
        advance(20)
        controller.trigger()
        await hass.async_block_till_done()
        assert controller.data.heartbeat_at == START + timedelta(seconds=20)
        assert controller.data.last_controls_read_at == reported_at
    finally:
        await controller.async_stop()


async def test_initial_unforced_plan_reports_the_already_verified_empty_schedule(
    hass: HomeAssistant, monkeypatch,
) -> None:
    bind_clock(monkeypatch, START)
    settings = populate(hass, START)
    controller = Controller(hass, settings)
    register_solis_services(hass, controller._now)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_forecast(*args):
        entered.set()
        await release.wait()
        return solar(START)

    def unforced(request: PlanningRequest[None]) -> PlanningResult[None]:
        params = request.simulator_params
        leg = ScheduleInterval(params.horizon, None)
        rows = Simulator(params).step(request.initial_simulation_state, leg)
        return PlanningResult(None, params.horizon.start, (leg,), rows)

    monkeypatch.setattr("custom_components.house_battery_control.planner.solar_forecast", slow_forecast)
    monkeypatch.setattr(controller.planner, "plan", unforced)
    started = asyncio.create_task(controller.async_start())
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await until(lambda: controller._last_controls_read_at is not None)
        release.set()
        await started
        assert controller.data.installed_schedule == ()
        assert controller.data.schedule_confirmed_at == START
        assert controller.data.actuation_message == "native slot configuration read back"
    finally:
        release.set()
        await started
        await controller.async_stop()
