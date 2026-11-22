"""Exact rational lower bounds on the remaining cost of a minute schedule."""

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from math import ceil, lcm

from .minute import Minute
from ..relaxation import _advance, _Mode, _modes, _Point


@dataclass(frozen=True, slots=True)
class IntegerBound:
    """A rational lower envelope evaluated on the graph's exact integer lattice."""

    starts: tuple[int, ...]
    lines: tuple[tuple[int, int, int], ...]

    def __call__(self, energy: int) -> int:
        gradient, intercept, denominator = self.lines[bisect_right(self.starts, energy) - 1]
        # Feasible costs are integer multiples of 1/cost_scale.
        return -((-gradient * energy - intercept) // denominator)


@dataclass(frozen=True, slots=True)
class SuffixBound:
    """Piecewise-linear minimum future cost under relaxed controls."""

    energy: tuple[Fraction, ...]
    cost: tuple[Fraction, ...]
    slopes: tuple[Fraction, ...]

    def __call__(self, energy: Fraction) -> Fraction:
        index = bisect_right(self.energy, energy) - 1
        if index < 0 or energy > self.energy[-1]:
            raise ValueError("energy outside relaxed storage domain")
        if self.energy[index] == energy:
            return self.cost[index]
        return self.cost[index] + self.slopes[index] * (energy - self.energy[index])

    def scaled(self, energy_scale: int, cost_scale: int) -> IntegerBound:
        """Express the same piecewise-linear function in integer search coordinates."""
        starts = tuple(ceil(x * energy_scale) for x in self.energy)
        lines = []
        for x, y, slope in zip(self.energy, self.cost, (*self.slopes, Fraction(0)), strict=True):
            gradient = slope * cost_scale / energy_scale
            intercept = (y - slope * x) * cost_scale
            denominator = lcm(gradient.denominator, intercept.denominator)
            lines.append((int(gradient * denominator), int(intercept * denominator), denominator))
        return IntegerBound(starts, tuple(lines))


def suffix_bounds(minutes: Sequence[Minute], initial_energy: Fraction) -> tuple[SuffixBound, ...]:
    """Compute a lower bound for each minute and starting energy.

    The convex hull of signed transfer costs includes every admissible minute
    transition and permits interpolation between them. Backward convolution
    minimises over these additional choices. Restricting the result to the
    physical energy range preserves all feasible paths. Terminal cost is zero.
    """
    minimum = min(minutes[0].minimum, initial_energy)
    maximum = minutes[0].maximum
    vertices = [_Point(minimum, Fraction(0), minimum)]
    if maximum != minimum:
        vertices.append(_Point(maximum, Fraction(0), maximum))

    def curve() -> SuffixBound:
        energies = tuple(v.energy for v in vertices)
        costs = tuple(v.cost for v in vertices)
        slopes = tuple((b.cost - a.cost) / (b.energy - a.energy) for a, b in zip(vertices, vertices[1:]))
        return SuffixBound(energies, costs, slopes)

    bounds = [curve()]
    for minute in reversed(minutes):
        modes = _modes(Fraction(1), minute.net, -minute.discharge, minute.charge,
                       minute.charge_efficiency, minute.discharge_efficiency,
                       minute.buy, minute.sell, minute.wear)
        reversed_modes = tuple(_Mode(m.power, -m.energy, m.cost) for m in reversed(modes))
        vertices = _advance(vertices, reversed_modes, minimum, maximum)
        bounds.append(curve())
    return tuple(reversed(bounds))
