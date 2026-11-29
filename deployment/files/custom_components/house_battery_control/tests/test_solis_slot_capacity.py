"""Check rolling native coverage when local midnight consumes an extra slot."""

from datetime import timedelta
from decimal import Decimal

from custom_components.house_battery_control.planners.types import Energy, Interval, Power, ScheduleInterval
from test_solis_inverter import equipment


def test_existing_later_match_cannot_displace_earlier_midnight_segment():
    inverter, _, states, config, clock = equipment()
    now = clock[0].replace(hour=22, minute=50)
    clock[0] = now
    middle = now + timedelta(minutes=5)
    end = now + timedelta(minutes=15)
    schedule = (
        ScheduleInterval(Interval(now, middle), Power(Decimal("5.12")), Energy(Decimal(17))),
        ScheduleInterval(Interval(middle, end), Power(Decimal("5.12")), Energy(Decimal(19))),
    )
    charge = config.slots[0].charge
    states[charge.time_entity_id]["state"] = "00:00-00:05"
    states[charge.target_soc_entity_id]["state"] = "95"
    states[charge.enable_entity_id]["state"] = "on"

    native = inverter.configuration(schedule, inverter._state())
    assert [s.time_text for s in native] == ["23:50-23:55", "23:55-" + config.midnight_end]
    clock[0] = middle
    native = inverter.configuration(schedule, inverter._state())
    assert [s.time_text for s in native] == ["23:55-" + config.midnight_end, "00:00-00:05"]


async def test_invalid_successor_preserves_matching_active_slot():
    from test_solis_inverter import leg, until

    inverter, _, states, config, _ = equipment()
    discharge = config.slots[1].discharge.enable_entity_id
    current = leg(0, 5, "-5.12", "8")
    try:
        await inverter.install((current,))
        await until(lambda: states[discharge]["state"] == "on")
        states[config.slots[0].charge.target_soc_entity_id]["state"] = "unavailable"
        await inverter.install((current, leg(5, 10, "5.12", "19")))
        assert not await inverter._reconcile()
        assert states[discharge]["state"] == "on"
    finally:
        await inverter.close()
