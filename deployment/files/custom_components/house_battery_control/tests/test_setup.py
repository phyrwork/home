"""Focused Home Assistant lifecycle tests for the MVP integration."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import yaml
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CoreState, HomeAssistant

from custom_components.house_battery_control import async_setup
from custom_components.house_battery_control import config as integration_config
from custom_components.house_battery_control.config import DOMAIN
from custom_components.house_battery_control.controller import Controller


def config() -> integration_config.Config:
    path = Path(__file__).parents[3] / "house_battery_control.yaml"
    return integration_config.from_mapping(yaml.safe_load(path.read_text()))


def controller() -> MagicMock:
    instance = MagicMock(spec=Controller)
    instance.async_start = AsyncMock()
    instance.async_stop = AsyncMock()
    return instance


def strict_one_shot_remove_check(hass: HomeAssistant, monkeypatch) -> list[str]:
    """Record teardown attempts to remove an already-fired one-shot listener."""

    original_listen_once = hass.bus.async_listen_once
    removed_after_fire: list[str] = []

    def listen_once(event_bus, event_type, listener):
        fired = False

        async def tracked_listener(event):
            nonlocal fired
            fired = True
            await listener(event)

        remove = original_listen_once(event_type, tracked_listener)

        def strict_remove() -> None:
            if fired:
                removed_after_fire.append(event_type)
                return
            remove()

        return strict_remove

    monkeypatch.setattr(type(hass.bus), "async_listen_once", listen_once)
    return removed_after_fire


async def test_running_home_assistant_starts_controller(hass: HomeAssistant) -> None:
    instance = controller()
    with (
        patch("custom_components.house_battery_control.Controller", return_value=instance),
        patch("custom_components.house_battery_control.async_load_platform", AsyncMock()),
    ):
        assert await async_setup(hass, {DOMAIN: config()})

    assert hass.data[DOMAIN] is instance
    instance.async_start.assert_awaited_once_with()


async def test_start_is_deferred_until_home_assistant_started(hass: HomeAssistant) -> None:
    hass.set_state(CoreState.starting)
    instance = controller()
    with (
        patch("custom_components.house_battery_control.Controller", return_value=instance),
        patch("custom_components.house_battery_control.async_load_platform", AsyncMock()),
    ):
        assert await async_setup(hass, {DOMAIN: config()})

    instance.async_start.assert_not_awaited()
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    instance.async_start.assert_awaited_once_with()


async def test_started_then_stop_does_not_remove_fired_one_shot_listeners(
    hass: HomeAssistant,
    monkeypatch,
) -> None:
    hass.set_state(CoreState.starting)
    instance = controller()
    removed_after_fire = strict_one_shot_remove_check(hass, monkeypatch)
    with (
        patch("custom_components.house_battery_control.Controller", return_value=instance),
        patch("custom_components.house_battery_control.async_load_platform", AsyncMock()),
    ):
        assert await async_setup(hass, {DOMAIN: config()})

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    assert removed_after_fire == []
    instance.async_start.assert_awaited_once_with()
    instance.async_stop.assert_awaited_once_with()


async def test_running_stop_does_not_remove_fired_one_shot_listener(
    hass: HomeAssistant,
    monkeypatch,
) -> None:
    instance = controller()
    removed_after_fire = strict_one_shot_remove_check(hass, monkeypatch)
    with (
        patch("custom_components.house_battery_control.Controller", return_value=instance),
        patch("custom_components.house_battery_control.async_load_platform", AsyncMock()),
    ):
        assert await async_setup(hass, {DOMAIN: config()})

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    assert removed_after_fire == []
    instance.async_stop.assert_awaited_once_with()


async def test_stop_unsubscribes_and_removes_controller(hass: HomeAssistant) -> None:
    instance = controller()
    with (
        patch("custom_components.house_battery_control.Controller", return_value=instance),
        patch("custom_components.house_battery_control.async_load_platform", AsyncMock()),
    ):
        assert await async_setup(hass, {DOMAIN: config()})

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    instance.async_stop.assert_awaited_once_with()
    assert DOMAIN not in hass.data


async def test_reload_stops_previous_instance_before_replacing_it(hass: HomeAssistant) -> None:
    previous = controller()
    current = controller()
    with (
        patch(
            "custom_components.house_battery_control.Controller",
            side_effect=(previous, current),
        ),
        patch("custom_components.house_battery_control.async_load_platform", AsyncMock()),
    ):
        await async_setup(hass, {DOMAIN: config()})
        await async_setup(hass, {DOMAIN: config()})

    previous.async_stop.assert_awaited_once_with()
    assert hass.data[DOMAIN] is current


async def test_concurrent_stop_is_idempotent(hass: HomeAssistant) -> None:
    instance = controller()
    release = asyncio.Event()

    async def delayed_stop() -> None:
        await release.wait()

    instance.async_stop.side_effect = delayed_stop
    with (
        patch("custom_components.house_battery_control.Controller", return_value=instance),
        patch("custom_components.house_battery_control.async_load_platform", AsyncMock()),
    ):
        await async_setup(hass, {DOMAIN: config()})

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await asyncio.sleep(0)
    release.set()
    await hass.async_block_till_done()
    assert instance.async_stop.await_count == 1


async def test_stop_during_initial_plan_releases_controller_and_listeners(hass):
    instance = controller()
    entered = asyncio.Event()
    release = asyncio.Event()

    async def initial_plan():
        entered.set()
        await release.wait()

    instance.async_start.side_effect = initial_plan
    instance.async_stop.side_effect = release.set
    with (patch("custom_components.house_battery_control.Controller", return_value=instance),
          patch("custom_components.house_battery_control.async_load_platform", AsyncMock())):
        setup = asyncio.create_task(async_setup(hass, {DOMAIN: config()}))
        await asyncio.wait_for(entered.wait(), 3)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await asyncio.wait_for(setup, 3)
    instance.async_stop.assert_awaited_once()
    assert DOMAIN not in hass.data and f"{DOMAIN}.listeners" not in hass.data


async def test_yaml_loads_controller_and_publishes_diagnostics_with_unavailable_tariff(
    hass, enable_custom_integrations,
):
    from homeassistant.setup import async_setup_component
    from custom_components.house_battery_control.tests.test_solis import fixture

    from homeassistant.util import dt as dt_util
    solis, states = fixture()
    now = dt_util.utcnow()
    states[solis.telemetry.device_timestamp_entity_id]["state"] = str(now.timestamp())
    states[solis.persistent.inverter_time_entity_id]["state"] = now.isoformat()
    for entity_id, record in states.items():
        hass.states.async_set(entity_id, record["state"], record["attributes"])
    yaml_config = yaml.safe_load((Path(__file__).parents[3] / "house_battery_control.yaml").read_text())
    yaml_config.pop("cycle_discharge_duration_entity_id")
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: yaml_config})
    await hass.async_block_till_done()
    try:
        assert hass.states.is_state("sensor.house_battery_control_health", "degraded")
        heartbeat = hass.states.get("sensor.house_battery_control_heartbeat")
        assert heartbeat and yaml_config["tariff"]["import_rates_entity_id"] in heartbeat.attributes["last_error"]
    finally:
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()


async def test_solar_listener_tracks_late_setup_reload_and_shutdown(hass, monkeypatch):
    from types import SimpleNamespace
    from test_live_integration import START, bind_clock, populate, register_solis_services, solar

    advance = bind_clock(monkeypatch, START)
    settings = populate(hass, START)
    owner = Controller(hass, settings)
    register_solis_services(hass, owner._now)
    entry = SimpleNamespace(runtime_data=None)
    first, second = MagicMock(), MagicMock()
    monkeypatch.setattr(type(hass.config_entries), "async_get_entry", lambda entries, key: entry)
    monkeypatch.setattr("custom_components.house_battery_control.planner.solar_forecast",
                        AsyncMock(return_value=solar(START)))
    try:
        await owner.async_start()
        entry.runtime_data = first
        advance(60)
        await hass.async_block_till_done()
        first.async_add_listener.assert_called_once_with(owner.trigger)
        entry.runtime_data = second
        first.async_add_listener.call_args.args[0]()
        await hass.async_block_till_done()
        first.async_add_listener.return_value.assert_called_once_with()
        second.async_add_listener.assert_called_once_with(owner.trigger)
    finally:
        await owner.async_stop()
    second.async_add_listener.return_value.assert_called_once_with()
