"""Compact internal planner commands into continuous control intervals."""

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import replace
from itertools import groupby

from .types import Interval, Schedule, ScheduleInterval, SimulatedInterval


def coalesce(commands: Iterable[ScheduleInterval]) -> Schedule:
    """Join touching intervals with identical forced power and energy target."""
    result: list[ScheduleInterval] = []
    for command in commands:
        if result and result[-1].interval.end == command.interval.start and result[-1].same_control(command):
            previous = result.pop()
            command = replace(previous, interval=Interval(previous.interval.start, command.interval.end))
        result.append(command)
    return tuple(result)


def effective_schedule(commands: Sequence[ScheduleInterval], simulation: Sequence[SimulatedInterval]) -> Schedule:
    """Preserve real target rearms before discarding internal decision boundaries."""
    def instructions() -> Iterator[ScheduleInterval]:
        rows = iter(simulation)
        for _, group in groupby(commands, key=lambda c: (c.forced_battery_power, c.target_energy)):
            released_at = None
            start = None
            for command in group:
                power, target = command.forced_battery_power, command.target_energy
                if start is None:
                    start = command.interval.start
                for row in rows:
                    if target is not None and power is not None:
                        reached = row.start.battery_energy >= target if power > 0 else row.start.battery_energy <= target
                        if released_at is not None and row.start.at == command.interval.start and not reached:
                            if start < released_at:
                                yield replace(command, interval=Interval(start, released_at))
                            yield ScheduleInterval(Interval(released_at, row.start.at), None)
                            start, released_at = row.start.at, None
                        if reached and released_at is None:
                            released_at = row.start.at
                    if row.end.at == command.interval.end:
                        break
            yield replace(command, interval=Interval(start, command.interval.end))

    return coalesce(instructions())
