"""Verify the reserve-aware suffix bound against complete small-domain suffixes."""

from fractions import Fraction
from functools import cache

import pytest

from test_minute_optimum import all_installations, settle, small_request
from planners.search.minute import minutes
from planners.search.minute_bound import suffix_bounds as base_bounds
from planners.search.minute_target_bound import suffix_bounds


@pytest.mark.parametrize("offset", [0, 23])
def test_every_audited_suffix_contains_independent_minimum(offset: int) -> None:
    request = small_request(offset)
    slices = tuple(minutes(request))
    battery = request.simulator_params.battery_parameters
    floor = battery.discharge_targets.at_least(battery.minimum_energy + request.margin_energy_at(request.simulator_params.horizon.start))
    opening = Fraction(request.state.battery_energy.value)
    improved = suffix_bounds(slices, opening, Fraction(floor))
    original = base_bounds(slices, opening)
    controls = all_installations(request)

    @cache
    def optimum(i: int, energy: Fraction) -> Fraction:
        if i == len(slices):
            return Fraction(0)
        return min(cost + optimum(i + 1, next_energy) for next_energy, cost in
                   (settle(request, request.simulator_params.forecast[i], i, energy, control)
                    for control in controls))

    for i in range(len(slices)):
        for p in range(100, 201):
            energy = Fraction(p, 100)
            assert original[i](energy) <= improved[i](energy) <= optimum(i, energy)
