"""Checks of minute-boundary controls and within-minute energy accounting."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction

from test_simulator import START, energy, power, request, span
from planners.search.minute import controls, minutes, simulated_interval, transition
from planners.types import EnergyTargetRange, GridChargingWindow, Interval, Price, ScheduleInterval


def test_partial_minutes_and_changing_price_permission() -> None:
    """Twenty authorised seconds permit exactly 1/45 kWh of four-kW charging."""
    req = request()
    base = req.simulator_params
    horizon = Interval(START + timedelta(seconds=40), START + timedelta(seconds=90))
    price_change = START + timedelta(seconds=50)
    first = replace(base.forecast[0], interval=Interval(horizon.start, price_change),
                    house_consumption=energy("0"), import_price=Price(Decimal(".1")))
    second = replace(first, interval=Interval(price_change, horizon.end), import_price=Price(Decimal(".3")))
    permission = GridChargingWindow(Interval(START + timedelta(seconds=55), START + timedelta(seconds=75)), True)
    req = replace(req, simulator_params=replace(base, horizon=horizon, forecast=(first, second),
                                                grid_charging_windows=(permission,)))
    a, b = minutes(req)
    assert [m.interval.end - m.interval.start for m in (a, b)] == [
        timedelta(seconds=20), timedelta(seconds=30)]
    assert (a.buy, b.buy) == (Fraction(".2"), Fraction(".3"))
    assert a.charge == Fraction(5 * 4, 3600)
    assert b.charge == Fraction(15 * 4, 3600)
    for m in (a, b):
        charge = next(c for c in controls(req, m, Fraction(5)) if c.forced_battery_power == 4)
        stored, cost = transition(req, m, Fraction(5), charge)
        assert stored == 5 + m.charge * Fraction(".8")
        assert cost == m.buy * m.charge


def test_target_clips_once_and_releases_at_following_boundary() -> None:
    """A directional charge reaching its target within the minute retains that energy."""
    req = request()
    p = req.simulator_params
    targets = EnergyTargetRange(energy("1"), energy("10"), energy(".01"))
    b = replace(p.battery_parameters, charge_targets=targets)
    req = replace(req, simulator_params=replace(p, battery_parameters=b,
                                                grid_charging_windows=(GridChargingWindow(p.horizon, True),)))
    m, n, *_ = minutes(req)
    first = ScheduleInterval(m.interval, power("4"), energy("5.01"))
    second = replace(first, interval=n.interval)
    e, cost = transition(req, m, Fraction(5), first)
    assert e == Fraction("5.01")
    imported = m.net + Fraction(".01") / m.charge_efficiency
    assert cost == imported * m.buy
    row = simulated_interval(req, m, Fraction(5), first)
    assert row.end.battery_energy == Decimal("5.01")
    assert row.battery_discharge == 0
    assert transition(req, n, e, second) == transition(req, n, e, ScheduleInterval(n.interval, None))


def test_grouped_targets_cover_exhaustive_legal_outcomes() -> None:
    """Check target grouping with distinct offsets, an unaligned maximum, and a reserve."""
    req = request()
    p = req.simulator_params
    ranges = EnergyTargetRange(energy("1.037"), energy("9.92"), energy(".11"))
    battery = replace(p.battery_parameters, charge_targets=ranges, discharge_targets=ranges)
    req = replace(req, simulator_params=replace(p, battery_parameters=battery,
                                                grid_charging_windows=(GridChargingWindow(span(0, 60), True),)))
    minute = next(minutes(req))
    for e in map(Fraction, (".5", "1.037", "5.002", "5.02", "8.4508", "9.98")):
        reduced = controls(req, minute, e)
        assert all(c.forced_battery_power != 0 for c in reduced)
        all_controls = [ScheduleInterval(minute.interval, None)]
        target = ranges.minimum
        while target <= ranges.maximum:
            all_controls.append(ScheduleInterval(minute.interval, power("4"), target))
            all_controls.append(ScheduleInterval(minute.interval, power("-4"), target))
            target += ranges.step
        assert {transition(req, minute, e, c) for c in reduced} == {
            transition(req, minute, e, c) for c in all_controls}
