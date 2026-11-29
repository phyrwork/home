"""Translate a planner result into the authorised prefix available for installation."""

from dataclasses import replace
from datetime import datetime, timedelta
from fractions import Fraction
from itertools import islice
from typing import TypeVar

from ..charge_authorization import ChargeAuthorization, instant
from ..planners.types import Interval, PlanningResult, Schedule, ScheduleInterval, SimulatedInterval

T = TypeVar("T")
INSTALLATION_HORIZON = timedelta(minutes=15)


def _target_time(control: ScheduleInterval, simulation: tuple[SimulatedInterval, ...]) -> datetime:
    target = control.target_energy
    if target is None:
        return control.interval.end
    charging = control.forced_battery_power > 0
    for row in simulation:
        if row.start.at >= control.interval.end:
            break
        if row.end.at <= control.interval.start:
            continue
        left = max(control.interval.start, row.start.at)
        right = min(control.interval.end, row.end.at)
        start, end = Fraction(row.start.battery_energy), Fraction(row.end.battery_energy)
        tick = timedelta(microseconds=1)
        duration = (row.end.at - row.start.at) // tick
        change = end - start
        left_energy = start + change * ((left - row.start.at) // tick) / duration
        right_energy = start + change * ((right - row.start.at) // tick) / duration
        if (left_energy >= target if charging else left_energy <= target):
            return left
        if (right_energy >= target if charging else right_energy <= target):
            ticks_to_target = duration * (Fraction(target) - start) / change
            return row.start.at + tick * int(ticks_to_target)
    return control.interval.end


def installation_schedule(result: PlanningResult[T], now: datetime, authorization: ChargeAuthorization,
                          horizon: timedelta = INSTALLATION_HORIZON) -> Schedule:
    """Bound the active instruction and its immediate successor by time, target and permission.

    Gaps in the returned schedule mean unforced operation. A future successor
    retains its scheduled start when the active instruction completes early.
    """
    now = instant(now)
    if horizon <= timedelta() or instant(authorization.now) > now or result.generated_at > now:
        raise ValueError("invalid installation horizon or future authorisation observation")
    output = []
    remaining = (row for row in result.schedule if row.interval.end > now)
    for control in islice(remaining, 2):
        start = control.interval.start
        end = min(_target_time(control, result.simulation), result.generated_at + horizon)
        if control.forced_battery_power is None:
            continue
        if control.forced_battery_power > 0:
            permission = authorization.authorized_interval(max(start, now))
            if permission is None:
                continue
            start, end = max(start, permission[0]), min(end, permission[1])
        if end > max(start, now):
            output.append(replace(control, interval=Interval(start, end)))
    return tuple(output)
