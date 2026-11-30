"""Independent examples of opportunity capacity and the daily validation budget."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from discharge_pressure import BIN, CAP, HOUR, Reach, admitted_durations, first_window_slack, uptake
from test_headroom_backtests import Interval, cases, scenario

UTC = timezone.utc


def test_one_budget_across_disjoint_windows_and_midnight_in_british_summer_time():
    start = datetime(2026, 7, 5, 16, tzinfo=UTC)
    day = start.date()

    def window(a, b, kind):
        return Interval(start + a * HOUR, start + b * HOUR), kind

    # British midnight is 23:00 UTC. Three validated hours already belong to the opening day.
    periods = [
        window(0, 1, "extra"),
        window(1, 2, "dynamic"),
        window(3, 4.5, "dynamic"),
        window(4.5, 7, "static"),
        window(7, 8, "dynamic"),
    ]
    result = admitted_durations(periods, {day: 3 * HOUR}, 3 * HOUR)
    assert result == [BIN, HOUR, 1.5 * HOUR, timedelta(), HOUR]
    assert sum(result[:4], 3 * HOUR) == CAP


def test_exhausted_budget_and_fragments_of_one_settlement_period():
    start = datetime(2026, 11, 28, 19, tzinfo=UTC)
    windows = [
        (Interval(start, start + BIN / 2), "dynamic"),
        (Interval(start + BIN / 2, start + BIN), "dynamic"),
        (Interval(start + BIN, start + 2 * BIN), "extra"),
    ]
    assert admitted_durations(windows, {start.date(): CAP}, HOUR) == [timedelta()] * 3
    assert admitted_durations(windows, {start.date(): CAP - BIN}, HOUR, touched=set()) == [
        BIN / 2,
        BIN / 2,
        timedelta(),
    ]


def test_first_slot_headroom_and_an_extension_at_53_percent():
    case = cases()["surprise"]
    battery = scenario(case, 0, Decimal("17"), case.forecast(0), 48).simulator_params.battery_parameters
    stored = battery.battery_capacity * Decimal(".53")
    lower = stored - Decimal(2)
    normal = [Reach(Decimal(150), True, battery.minimum_energy)]
    assert uptake(lower, normal, battery) == uptake(stored, normal, battery)
    longer = [Reach(Decimal(210), True, battery.minimum_energy)]
    assert abs(
        uptake(lower, longer, battery) - uptake(stored, longer, battery) - 2 / battery.charge_efficiency
    ) < Decimal("1e-24")


def test_ample_export_time_erases_opening_difference_and_floor_limits_it():
    case = cases()["surprise"]
    battery = scenario(case, 0, Decimal(18), case.forecast(0), 48).simulator_params.battery_parameters
    peaks = [Reach(Decimal(180), False, Decimal(10)), Reach(Decimal(300), True, Decimal(10))]
    assert uptake(Decimal(12), peaks, battery) == uptake(Decimal(18), peaks, battery)


def test_negative_slack_when_one_more_validated_hour_exceeds_available_discharge_time():
    case = cases()["surprise"]
    battery = scenario(case, 0, Decimal(17), case.forecast(0), 48).simulator_params.battery_parameters
    args = (battery, battery.battery_capacity * Decimal(".53"), Decimal("5.47"), Decimal(25))
    assert first_window_slack(*args, Decimal(150), Decimal(".5")) == 25
    assert -3 < first_window_slack(*args, Decimal(210), Decimal(".5")) < -2


def test_retimed_dispatch_can_displace_later_minutes_without_creating_more_budget():
    start = datetime(2026, 11, 28, 12, tzinfo=UTC)
    periods = [
        (Interval(start, start + 3 * HOUR), "extra"),
        (Interval(start + 4 * HOUR, start + 9 * HOUR), "dynamic"),
    ]
    assert admitted_durations(periods, {}, 3 * HOUR) == [HOUR, 5 * HOUR]
    assert admitted_durations(periods, {}, 3 * HOUR, replace_later=True) == [3 * HOUR, 3 * HOUR]


def test_house_demand_below_forced_target_creates_room_for_recharge():
    case = cases()["surprise"]
    battery = scenario(case, 0, Decimal(10), case.forecast(0), 48).simulator_params.battery_parameters
    target = Decimal(10)
    refill = Reach(Decimal(400), True, target)
    idle = Reach(Decimal(60), False, target)
    serving_load = Reach(Decimal(60), False, target, Decimal("1.9"))
    extra = uptake(target, [serving_load, refill], battery) - uptake(target, [idle, refill], battery)
    expected = Decimal("1.9") / battery.discharge_efficiency / battery.charge_efficiency
    assert abs(extra - expected) < Decimal("1e-24")
