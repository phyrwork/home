"""Installable export floors from forecast household flows and reserve margins."""

from bisect import bisect_right
from dataclasses import replace
from datetime import datetime, timedelta
from fractions import Fraction

from ..types import Interval, PlanningRequest, Schedule, ScheduleInterval, SimulatedInterval, TariffClassification

_TICK = timedelta(microseconds=1)


class HouseholdReserve:
    """Protect forecast household draw and the separate unexpected-load margin."""

    def __init__(self, request: PlanningRequest[None]) -> None:
        self.request = request
        params = request.simulator_params
        self.battery = params.battery_parameters
        self.forecast = params.forecast
        self.starts = [row.interval.start for row in self.forecast]

    def protect(self, controls: Schedule, simulation: list[SimulatedInterval]) -> Schedule:
        """Return installable commands for replay before comparing candidate costs."""
        if not any(leg.forced_battery_power is not None and leg.forced_battery_power < 0 for leg in controls):
            return controls
        battery = self.battery
        grid = battery.discharge_targets
        remaining = [Fraction(0)] * (len(simulation) + 1)
        changes = [Fraction(0)] * len(simulation)
        static = []
        for row in simulation:
            tariff = self.forecast[bisect_right(self.starts, row.start.at) - 1].import_tariff
            static.append(tariff is TariffClassification.STATIC_OFF_PEAK)
        for i in reversed(range(len(simulation))):
            if static[i]:
                continue
            row = simulation[i]
            net = max(0, Fraction(row.house_consumption) - Fraction(row.pv_generation))
            draw = net / Fraction(battery.discharge_efficiency)
            refill = Fraction(row.battery_charge) * Fraction(battery.charge_efficiency)
            changes[i] = draw - refill
            remaining[i] = max(0, remaining[i+1] + changes[i])

        def household(i: int, at: datetime) -> Fraction:
            if static[i]:
                return Fraction(0)
            period = simulation[i].interval
            share = Fraction((period.end - at) // _TICK, (period.end - period.start) // _TICK)
            return max(0, remaining[i+1] + changes[i] * share)

        boundaries = set(self.starts)
        for margin in self.request.reserve_margin:
            boundaries.add(margin.interval.start)
            if margin.start_margin != margin.end_margin:
                minute = margin.interval.start.replace(second=0, microsecond=0) + timedelta(minutes=1)
                while minute < margin.interval.end:
                    boundaries.add(minute)
                    minute += timedelta(minutes=1)
        decisions = sorted(boundaries)
        row_starts = [r.start.at for r in simulation]
        output = []
        for leg in controls:
            if leg.forced_battery_power is None or leg.forced_battery_power >= 0:
                output.append(leg)
                continue
            cuts = [leg.interval.start, *decisions[bisect_right(decisions, leg.interval.start):
                    bisect_right(decisions, leg.interval.end - _TICK)], leg.interval.end]
            for left, right in zip(cuts, cuts[1:]):
                i = bisect_right(row_starts, left) - 1
                raw = Fraction(battery.minimum_energy) + self.request.margin_at(left) + household(i, left)
                target = grid.at_least(max(raw, Fraction(leg.target_energy)))
                interval = Interval(left, right)
                command = (replace(leg, interval=interval, target_energy=target) if target is not None
                           else ScheduleInterval(interval, None))
                if output and output[-1].interval.start >= leg.interval.start and output[-1].same_control(command):
                    command = replace(command, interval=Interval(output.pop().interval.start, right))
                output.append(command)
        return tuple(output)
