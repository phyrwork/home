"""Integer coordinates for the exact minute graph, without energy or cost rounding."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from fractions import Fraction
from math import ceil, lcm

from .minute import Minute, _targets
from ..types import EnergyTargetRange, PlanningRequest, Power, ScheduleInterval


@dataclass(frozen=True, slots=True)
class _Grid:
    first: int
    step: int
    last: int

    def above(self, energy: int, reach: int) -> Iterator[int]:
        first = max(0, (energy - self.first) // self.step + 1)
        last = min(self.last, max(0, -((self.first - reach) // self.step)))
        for i in range(first, last + 1):
            yield self.first + i * self.step

    def below(self, energy: int, reach: int) -> Iterator[int]:
        first = max(0, min(self.last, (reach - self.first) // self.step))
        last = min(self.last, (energy - 1 - self.first) // self.step)
        for i in range(first, last + 1):
            yield self.first + i * self.step


@dataclass(frozen=True, slots=True)
class _Tariff:
    net_import_at: int
    buy_intercept: int
    buy_slope: int
    sell_intercept: int
    sell_slope: int

    def bill(self, delta: int) -> int:
        if delta >= self.net_import_at:
            return self.buy_intercept + self.buy_slope * delta
        return self.sell_intercept + self.sell_slope * delta


@dataclass(frozen=True, slots=True)
class _Step:
    charge: int
    discharge: int
    natural: int
    charging: _Tariff
    discharging: _Tariff


class MinuteDomain:
    """Scale rational state and cost increments onto exact integer lattices.

    Every successor either adds a full minute's transfer or lands on a target
    or physical floor. Including those denominators and the observation in
    energy_scale therefore covers every reachable energy by induction. The
    tariff is affine on each side of zero grid flow for each battery direction.
    cost_scale includes all four slopes and both intercepts for every minute.
    """

    def __init__(self, request: PlanningRequest[None], minutes: Sequence[Minute]) -> None:
        self._minutes = minutes
        self._battery = battery = request.simulator_params.battery_parameters
        reserves = [Fraction(battery.minimum_energy) + request.margin_at(m.interval.start) for m in minutes]
        reserve = min(reserves)
        targets = (battery.charge_targets, battery.discharge_targets)
        scales = [Fraction(v).denominator for v in
                  (request.state.battery_energy.value, battery.minimum_energy, battery.battery_capacity, reserve)]
        scales.extend(Fraction(v).denominator for grid in targets for v in (grid.minimum, grid.step))
        transfers = [(m.charge * m.charge_efficiency, m.discharge / m.discharge_efficiency,
                      min(max(0, m.net), m.discharge) / m.discharge_efficiency) for m in minutes]
        for row in transfers:
            scales.extend(x.denominator for x in row)
        self.energy_scale = e = lcm(*scales)
        self._floor = int(Fraction(battery.minimum_energy) * e)

        def grid(settings: EnergyTargetRange, minimum: Fraction) -> _Grid:
            origin, step = Fraction(settings.minimum), Fraction(settings.step)
            start = max(0, ceil((minimum - origin) / step))
            last = (Fraction(settings.maximum) - origin) // step
            return _Grid(int((origin + start * step) * e), int(step * e), last - start)

        self._charge_grid = grid(battery.charge_targets, Fraction(0))
        self._discharge_grid = grid(battery.discharge_targets, reserve)
        self._discharge_grids = [grid(battery.discharge_targets, floor) for floor in reserves]
        # Coefficients multiply an integer change in *stored* energy.
        lines = []
        cost_scale = 1
        for minute in minutes:
            equations = []
            for ac_per_unit, wear in ((1 / (minute.charge_efficiency * e), 0),
                                       (minute.discharge_efficiency / e, minute.wear / e)):
                terms = (minute.net * minute.buy, ac_per_unit * minute.buy - wear,
                         minute.net * minute.sell, ac_per_unit * minute.sell - wear)
                cost_scale = lcm(cost_scale, *(x.denominator for x in terms))
                equations.append((ceil(-minute.net / ac_per_unit), terms))
            lines.append(equations)
        self.cost_scale = cost_scale
        self._steps = [
            _Step(*(int(x * e) for x in flows),
                  *(_Tariff(crossing, *(int(term * cost_scale) for term in terms))
                    for crossing, terms in equations))
            for flows, equations in zip(transfers, lines, strict=True)
        ]

    def successors(self, index: int, energy: int) -> Iterator[tuple[int, int, int]]:
        """Yield ending energy, incremental bill, and encoded installable command."""
        m = self._steps[index]
        natural = -min(m.natural, max(0, energy - self._floor))
        yield energy + natural, m.discharging.bill(natural), 0
        if m.charge:
            reach = energy + m.charge
            for target in self._charge_grid.above(energy, reach):
                end = min(reach, target)
                yield end, m.charging.bill(end - energy), target + 1
        discharge_grid = self._discharge_grids[index]
        if energy > discharge_grid.first and discharge_grid.last >= 0:
            reach = max(discharge_grid.first, energy - m.discharge)
            for target in discharge_grid.below(energy, reach):
                end = max(energy - m.discharge, target)
                yield end, m.discharging.bill(end - energy), -target - 1

    def control(self, index: int, command: int) -> ScheduleInterval:
        """Restore the direction and exact installable target of a winning edge."""
        period = self._minutes[index].interval
        if command == 0:
            return ScheduleInterval(period, None)
        battery = self._battery
        target = Fraction(abs(command) - 1, self.energy_scale)
        settings = battery.charge_targets if command > 0 else battery.discharge_targets
        value, = _targets(settings, target, target)
        power = battery.maximum_charge_power if command > 0 else Power(battery.maximum_discharge_power.copy_negate())
        return ScheduleInterval(period, power, value)
