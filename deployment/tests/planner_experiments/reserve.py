"""Installable export floors from forecast household flows and reserve margins."""

from bisect import bisect_right
from dataclasses import replace
from datetime import datetime, timedelta
from fractions import Fraction

from custom_components.house_battery_control.planners.types import Interval, PlanningRequest, Schedule, ScheduleInterval, SimulatedInterval, TariffClassification

_TICK = timedelta(microseconds=1)


class HouseholdReserve:
    """Protect forecast household draw and the separate unexpected-load margin."""

    def __init__(self, request: PlanningRequest[None], *, confirmed_refills_only: bool = False) -> None:
        self.request = request
        self.confirmed_refills_only = confirmed_refills_only
        params = request.simulator_params
        self.battery = params.battery_parameters
        self.confirmed_windows = tuple(window.interval for window in params.grid_charging_windows if window.confirmed)
        self.forecast = params.forecast
        self.starts = [row.interval.start for row in self.forecast]

    def _requirements(self, simulation: list[SimulatedInterval]) -> tuple[list[bool], list[Fraction], list[Fraction]]:
        battery = self.battery
        remaining = [Fraction(0)] * (len(simulation) + 1)
        changes = [Fraction(0)] * len(simulation)
        tariffs = [self.forecast[bisect_right(self.starts, row.start.at) - 1].import_tariff for row in simulation]
        static = [tariff is TariffClassification.STATIC_OFF_PEAK for tariff in tariffs]
        for i in reversed(range(len(simulation))):
            if static[i]:
                continue
            row = simulation[i]
            net = max(0, Fraction(row.house_consumption) - Fraction(row.pv_generation))
            draw = net / Fraction(battery.discharge_efficiency)
            refill = Fraction(0)
            if row.battery_charge:
                confirmed_cheap = tariffs[i].is_off_peak and any(
                    window.start <= row.start.at and row.end.at <= window.end for window in self.confirmed_windows
                )
                if not self.confirmed_refills_only or confirmed_cheap:
                    refill = Fraction(row.battery_charge) * Fraction(battery.charge_efficiency)
            changes[i] = draw - refill
            remaining[i] = max(0, remaining[i + 1] + changes[i])

        return static, remaining, changes

    def surplus_hours(self, simulation: list[SimulatedInterval]) -> Fraction:
        """Integrate positive stored energy above the simulated reserve in kWh-hours."""
        static, remaining, changes = self._requirements(simulation)
        total = Fraction(0)
        margins = self.request.reserve_margin
        for i, row in enumerate(simulation):
            start, end = row.start.at, row.end.at
            ticks = (end - start) // _TICK
            portions = [(max(start, m.interval.start), min(end, m.interval.end), m)
                        for m in margins if m.interval.start < end and start < m.interval.end]
            for left, right, margin in portions or [(start, end, None)]:
                def lines(at: datetime) -> tuple[Fraction, Fraction]:
                    t = Fraction((at - start) // _TICK, ticks)
                    stored = (1 - t)*Fraction(row.start.battery_energy) + t*Fraction(row.end.battery_energy)
                    spare = stored - Fraction(self.battery.minimum_energy) - (margin.at(at) if margin else 0)
                    need = 0 if static[i] else remaining[i + 1] + (1 - t)*changes[i]
                    return spare, spare - need

                # Surplus is max(0, min(a, b)). Split at the three possible crossings.
                a, b = lines(left)
                c, d = lines(right)
                cuts = {Fraction(0), Fraction(1)}
                for x, y in ((a, c), (b, d), (a - b, c - d)):
                    if x * y < 0:
                        cuts.add(x / (x - y))
                times = sorted(cuts)
                values = [max(0, min(a + t * (c - a), b + t * (d - b))) for t in times]
                hours = Fraction((right - left) // _TICK, 3_600_000_000)
                total += hours * sum((v + w) * (u - t) / 2 for t, u, v, w in
                                     zip(times, times[1:], values, values[1:]))
        return total

    def protect(self, controls: Schedule, simulation: list[SimulatedInterval]) -> Schedule:
        """Return installable commands for replay before comparing candidate costs."""
        if not any(leg.forced_battery_power is not None and leg.forced_battery_power < 0 for leg in controls):
            return controls
        battery = self.battery
        grid = battery.discharge_targets
        static, remaining, changes = self._requirements(simulation)

        def household(i: int, at: datetime) -> Fraction:
            if static[i]:
                return Fraction(0)
            period = simulation[i].interval
            share = Fraction((period.end - at) // _TICK, (period.end - period.start) // _TICK)
            return max(0, remaining[i + 1] + changes[i] * share)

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
