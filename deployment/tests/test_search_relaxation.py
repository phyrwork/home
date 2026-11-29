"""Replayability and bounded size of continuous-relaxation witnesses."""

from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "files/custom_components/house_battery_control"))
try:
    from planners import Efficiency, EnergyTargetRange, GridChargingWindow, Observation, Price, SimulationState, Simulator
    from planners.relaxation import relaxed_schedule
finally:
    sys.path.pop(0)

from test_simulator import START, energy, power, request, span


def test_tiny_battery_witness_budget_spans_multiple_slabs() -> None:
    """A microsecond-limited pulse train would otherwise require billions of commands."""
    req = request()
    params = req.simulator_params
    capacity = energy("0.000000000001")
    targets = EnergyTargetRange(energy("0"), capacity, capacity)
    battery = replace(params.battery_parameters, battery_capacity=capacity, minimum_energy=energy("0"),
                      maximum_charge_power=power("1"), maximum_discharge_power=power("1"),
                      charge_efficiency=Efficiency(Decimal(1)), discharge_efficiency=Efficiency(Decimal(1)),
                      charge_targets=targets, discharge_targets=targets)
    first = replace(params.forecast[0], interval=span(0, 30), import_price=Price(Decimal(".01")),
                    export_price=Price(Decimal(".10")), house_consumption=energy("0"))
    params = replace(params, battery_parameters=battery, forecast=(first, replace(first, interval=span(30, 60))),
                     grid_charging_windows=(GridChargingWindow(params.horizon, True),))
    req = replace(req, simulator_params=params, state=replace(req.state, battery_energy=Observation(capacity, START)),
                  battery_policy=replace(req.battery_policy, cycle_cost=Price(Decimal(0))))

    ideal, witness = relaxed_schedule(req, max_commands=8)
    assert len(witness) == 8
    assert [command.forced_battery_power for command in witness[:2]] == [-1, 1]
    assert witness[-1].forced_battery_power is None
    assert witness[-1].interval.start < first.interval.end
    state = SimulationState(START, capacity, None, None)
    simulator = Simulator(params)
    for command in witness:
        state = simulator.step(state, command)[-1].end
    assert state.at == params.horizon.end

    # One hour at 1 kW with the initial stored energy available and zero
    # final inventory. C+D=1, D-C=capacity in the ideal time-sharing model.
    assert ideal == Fraction("-.045") - Fraction(".055") * Fraction(capacity)
    single_ideal, single_command = relaxed_schedule(req, max_commands=1)
    assert single_ideal == ideal and len(single_command) == 1
    assert single_command[0].interval == params.horizon


def test_witness_requires_positive_integral_budget() -> None:
    for limit in (0, -1, 1.5, True):
        with pytest.raises(ValueError, match="positive integer"):
            relaxed_schedule(request(), max_commands=limit)
