"""Relaxed future cost with distinct forced-export and house-drawdown regions."""

from collections.abc import Sequence
from fractions import Fraction
from itertools import pairwise

from .minute import Minute
from .minute_bound import SuffixBound
from ..relaxation import _advance, _between, _Mode, _modes, _Point


def _envelope(points: list[_Point]) -> list[_Point]:
    """Largest convex function below all candidate points on their common axis."""
    costs = {}
    for p in points:
        if p.energy not in costs or p.cost < costs[p.energy]:
            costs[p.energy] = p.cost
    hull = []
    for x, y in sorted(costs.items()):
        while len(hull) >= 2:
            a, b = hull[-2:]
            if (b.cost - a.cost) * (x - b.energy) < (y - b.cost) * (b.energy - a.energy):
                break
            hull.pop()
        hull.append(_Point(x, y, x))
    return hull


def _clip(points: list[_Point], low: Fraction, high: Fraction) -> list[_Point]:
    """Insert strip endpoints exactly where they cut a candidate linear segment."""
    clipped = [p for p in points if low <= p.energy <= high]
    for a, b in pairwise(points):
        for edge in (low, high):
            if a.energy < edge < b.energy:
                clipped.append(_between(a, b, edge))
    return clipped


def suffix_bounds(minutes: Sequence[Minute], initial_energy: Fraction, discharge_floor: Fraction
                  ) -> tuple[SuffixBound, ...]:
    """Bound each suffix using the lowest installable forced discharge target.

    To reach a lower energy than the discharge floor, a legal discharge must
    be natural, limited by residual site demand. Above that floor full power
    is permitted. Reverse convolution independently relaxes each end region
    and takes a lower convex envelope within each start region. The two
    envelopes share the lower value at their boundary so both remain valid.
    """
    low, high = min(minutes[0].minimum, initial_energy), minutes[0].maximum
    pivot = min(high, max(low, discharge_floor))
    regions = [(low, pivot), (pivot, high)]
    layers = [[_Point(a, Fraction(0), a), _Point(b, Fraction(0), b)] if a != b else
              [_Point(a, Fraction(0), a)] for a, b in regions]
    history = []
    for minute in [None, *reversed(minutes)]:
        if minute is not None:
            candidates = []
            for i, layer in enumerate(layers):
                natural = min(minute.discharge, max(Fraction(0), minute.net))
                modes = _modes(Fraction(1), minute.net, -natural if i == 0 else -minute.discharge,
                               minute.charge, minute.charge_efficiency, minute.discharge_efficiency,
                               minute.buy, minute.sell, minute.wear)
                reverse = tuple(_Mode(m.power, -m.energy, m.cost) for m in reversed(modes))
                candidates.append(_advance(layer, reverse, low, high))
            layers = [_envelope([p for c in candidates for p in _clip(c, a, b)]) for a, b in regions]
        points = layers[0] + layers[1][1:]
        xs = tuple(p.energy for p in points)
        ys = tuple(p.cost for p in points)
        history.append(SuffixBound(xs, ys, tuple((b.cost-a.cost)/(b.energy-a.energy)
                                                  for a,b in pairwise(points))))
    return tuple(reversed(history))
