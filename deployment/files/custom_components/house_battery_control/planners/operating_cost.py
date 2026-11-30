"""Additive operating cost of replayed simulator transfers."""

from bisect import bisect_right
from collections.abc import Iterable
from fractions import Fraction
from typing import TypeVar

from .types import PlanningRequest, SimulatedInterval, TariffClassification

T = TypeVar("T")


class OperatingCost:
    """Price metered energy transfers using the request's tariffs and battery wear."""

    def __init__(self, request: PlanningRequest[T]) -> None:
        """Index the forecast and convert stored-energy wear to AC discharge cost."""
        params = request.simulator_params
        self._starts = [row.interval.start for row in params.forecast]
        self._prices = [(Fraction(row.import_price), Fraction(row.export_price))
                        for row in params.forecast]
        self._peak = [row.import_tariff is TariffClassification.PEAK for row in params.forecast]
        self._wear = Fraction(request.battery_policy.cycle_cost) / Fraction(
            params.battery_parameters.discharge_efficiency
        )

    def __call__(self, rows: Iterable[SimulatedInterval]) -> Fraction:
        """Sum import charges, export receipts and wear using exact arithmetic."""
        total = Fraction(0)
        for row in rows:
            buy, sell = self._prices[bisect_right(self._starts, row.start.at) - 1]
            total += Fraction(row.grid_import) * buy - Fraction(row.grid_export) * sell
            total += Fraction(row.battery_discharge) * self._wear
        return total

    def peak_import(self, rows: Iterable[SimulatedInterval]) -> Fraction:
        """Sum simulated grid imports during forecast peak periods, in kWh."""
        return sum((Fraction(row.grid_import) for row in rows if row.grid_import
                    and self._peak[bisect_right(self._starts, row.start.at) - 1]), Fraction(0))
