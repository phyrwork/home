"""Home Assistant-independent values for battery planning and simulation."""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from fractions import Fraction
from typing import Generic, NewType, TypeAlias, TypeVar

from .numeric import exact_decimal

T = TypeVar("T")
PlanningStateT = TypeVar("PlanningStateT")


Energy = NewType("Energy", Decimal)
"""Energy in kWh."""

Power = NewType("Power", Decimal)
"""Power in kW."""

Price = NewType("Price", Decimal)
"""Energy price in the planning request's currency per kWh."""

Efficiency = NewType("Efficiency", Decimal)
"""Dimensionless efficiency fraction in (0, 1]."""


@dataclass(frozen=True, slots=True)
class Observation(Generic[T]):
    """A value associated with a particular instant."""

    value: T
    """Value supplied to the planner."""

    at: datetime
    """Time associated with the value, normalized to UTC."""

    def __post_init__(self) -> None:
        """Normalize the timestamp to UTC, rejecting naive timestamps."""
        if self.at.tzinfo is None or self.at.utcoffset() is None:
            raise ValueError("at must be timezone-aware")
        object.__setattr__(self, "at", self.at.astimezone(timezone.utc))


@dataclass(frozen=True, slots=True)
class State:
    """Independently timed house-battery observations used to initialize planning."""

    battery_energy: Observation[Energy]
    """Stored energy in the house battery."""

    def __post_init__(self) -> None:
        """Validate observed stored energy."""
        energy = self.battery_energy.value
        if not isinstance(energy, Decimal):
            raise TypeError("battery_energy must be a Decimal")
        if not energy.is_finite() or energy < 0:
            raise ValueError("battery_energy must be finite and non-negative")


@dataclass(frozen=True, slots=True)
class BatteryPolicy:
    """Economic assumptions used in planning.

    Raises:
        TypeError: A policy value is not a Decimal.
        ValueError: A policy value is negative or non-finite.
    """

    cycle_cost: Price
    """Battery wear cost per kWh of stored energy discharged."""

    def __post_init__(self) -> None:
        """Validate reserve and wear-cost assumptions."""
        for field in fields(self):
            value: Decimal = getattr(self, field.name)
            if not isinstance(value, Decimal):
                raise TypeError(f"{field.name} must be a Decimal")
            if not value.is_finite() or value < 0:
                raise ValueError(f"{field.name} must be finite and non-negative")


@dataclass(frozen=True, slots=True)
class EnergyTargetRange:
    """Installable stored-energy targets spaced from minimum up to maximum."""

    minimum: Energy
    """First installable target."""

    maximum: Energy
    """Inclusive upper bound on installable targets."""

    step: Energy
    """Spacing between successive targets."""

    def __post_init__(self) -> None:
        """Validate the bounds and spacing."""
        for value in (self.minimum, self.maximum, self.step):
            if not isinstance(value, Decimal):
                raise TypeError("target range values must be Decimals")
            if not value.is_finite():
                raise ValueError("target range values must be finite")
        if not 0 <= self.minimum <= self.maximum or self.step <= 0:
            raise ValueError("invalid target range bounds or step")

    def at_least(self, floor: Energy | Fraction) -> Energy | None:
        """Return the smallest installable target meeting the floor, if any."""
        steps = max(0, -((Fraction(self.minimum) - Fraction(floor)) // Fraction(self.step)))
        target = Energy(exact_decimal(Fraction(self.minimum) + steps * Fraction(self.step)))
        return target if target <= self.maximum else None

    def at_most(self, ceiling: Energy) -> Energy | None:
        """Return the largest installable target meeting the ceiling, if any."""
        steps = (Fraction(min(ceiling, self.maximum)) - Fraction(self.minimum)) // Fraction(self.step)
        return Energy(exact_decimal(Fraction(self.minimum) + steps * Fraction(self.step))) if steps >= 0 else None


@dataclass(frozen=True, slots=True)
class BatteryParameters:
    """Physical limits and efficiencies of the house battery.

    Raises:
        TypeError: A parameter is not a Decimal.
        ValueError: A parameter is non-finite or outside its permitted range.
    """

    battery_capacity: Energy
    """Maximum stored energy in kWh."""

    minimum_energy: Energy
    """Minimum permitted stored energy in kWh."""

    maximum_charge_power: Power
    """Maximum AC-side charging power, expressed as a positive magnitude."""

    maximum_discharge_power: Power
    """Maximum AC-side discharging power, expressed as a positive magnitude."""

    charge_efficiency: Efficiency
    """Fraction of AC charging energy added to stored energy, in (0, 1]."""

    discharge_efficiency: Efficiency
    """Fraction of discharged stored energy delivered as AC energy, in (0, 1]."""

    charge_targets: EnergyTargetRange
    """Installable ceilings for forced charging."""

    discharge_targets: EnergyTargetRange
    """Installable floors for forced discharge."""

    @property
    def installable_powers(self) -> tuple[None, Power, Power]:
        """Unforced, maximum charge and maximum discharge, respectively."""
        return None, self.maximum_charge_power, Power(self.maximum_discharge_power.copy_negate())

    def __post_init__(self) -> None:
        """Validate physical bounds, target ranges and efficiency fractions."""
        for field in fields(self):
            if field.name in ("charge_targets", "discharge_targets"):
                continue
            value: Decimal = getattr(self, field.name)
            if not isinstance(value, Decimal):
                raise TypeError(f"{field.name} must be a Decimal")
            if not value.is_finite():
                raise ValueError(f"{field.name} must be finite")
        for name in ("battery_capacity", "maximum_charge_power", "maximum_discharge_power"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if not Decimal(0) <= self.minimum_energy <= self.battery_capacity:
            raise ValueError("minimum_energy must be between zero and battery_capacity")
        for targets in (self.charge_targets, self.discharge_targets):
            if targets.maximum > self.battery_capacity:
                raise ValueError("target range exceeds battery capacity")
        for name in ("charge_efficiency", "discharge_efficiency"):
            if not Decimal(0) < getattr(self, name) <= Decimal(1):
                raise ValueError(f"{name} must be in (0, 1]")


class EVChargeLimit(Enum):
    """Limit on predicted charger demand during the connected EV's opportunities."""

    BATTERY_CAPACITY = "battery_capacity"
    """Stop charger demand when the EV reaches its physical battery capacity."""

    UNLIMITED = "unlimited"
    """Draw at charger power throughout each opportunity, irrespective of stored energy."""


@dataclass(frozen=True, slots=True)
class EVParameters:
    """Characteristics of the connected EV battery.

    Raises:
        TypeError: A parameter is not a Decimal.
        ValueError: Capacity is not positive or efficiency is outside (0, 1].
    """

    battery_capacity: Energy
    """Maximum stored energy in the EV battery."""

    charge_efficiency: Efficiency
    """Fraction of AC charging energy added to stored energy."""

    def __post_init__(self) -> None:
        """Validate capacity and charging efficiency."""
        for field in fields(self):
            value: Decimal = getattr(self, field.name)
            if not isinstance(value, Decimal):
                raise TypeError(f"{field.name} must be a Decimal")
            if not value.is_finite() or value <= 0:
                raise ValueError(f"{field.name} must be finite and positive")
        if self.charge_efficiency > 1:
            raise ValueError("charge_efficiency must be at most one")


@dataclass(frozen=True, slots=True)
class EVState:
    """Stored energy in the connected EV battery.

    Raises:
        TypeError: Battery energy is not a Decimal.
        ValueError: Battery energy is negative or non-finite.
    """

    battery_energy: Energy
    """Stored energy at the start of planning."""

    def __post_init__(self) -> None:
        """Validate stored energy independently of battery capacity."""
        if not isinstance(self.battery_energy, Decimal):
            raise TypeError("battery_energy must be a Decimal")
        if not self.battery_energy.is_finite() or self.battery_energy < 0:
            raise ValueError("battery_energy must be finite and non-negative")


@dataclass(frozen=True, slots=True)
class Interval:
    """A nonempty, half-open time interval, normalized to UTC.

    Raises:
        ValueError: An endpoint is naive or the interval is empty or reversed.
    """

    start: datetime
    """Inclusive start, supplied as a timezone-aware datetime."""

    end: datetime
    """Exclusive end, supplied as a timezone-aware datetime after start."""

    def __post_init__(self) -> None:
        """Normalize aware endpoints and validate their ordering."""
        for name in ("start", "end"):
            value: datetime = getattr(self, name)
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"{name} must be timezone-aware")
            object.__setattr__(self, name, value.astimezone(timezone.utc))
        if self.end <= self.start:
            raise ValueError("end must be after start")


@dataclass(frozen=True, slots=True)
class GridChargingWindow:
    """A confirmed or conditional opportunity for grid charging.

    Raises:
        TypeError: Confirmed is not a bool.
    """

    interval: Interval
    """Period in which house-battery grid charging may be available."""

    confirmed: bool
    """Whether permission is established without predicting future EV charging.

    False marks a candidate dynamic dispatch whose usability depends on
    simulated EV charging. A prediction does not establish live permission.
    """

    def __post_init__(self) -> None:
        """Validate the confirmation status."""
        if not isinstance(self.confirmed, bool):
            raise TypeError("confirmed must be a bool")


class TariffClassification(Enum):
    """Import tariff applying throughout one forecast interval."""

    PEAK = "peak"
    STATIC_OFF_PEAK = "static_off_peak"
    DYNAMIC_OFF_PEAK = "dynamic_off_peak"

    @property
    def is_off_peak(self) -> bool:
        """Whether this interval qualifies as off-peak on the tariff."""
        return self is not TariffClassification.PEAK

    @property
    def is_dynamic(self) -> bool:
        """Whether off-peak pricing arises from a dynamic dispatch."""
        return self is TariffClassification.DYNAMIC_OFF_PEAK


@dataclass(frozen=True, slots=True)
class ForecastInterval:
    """External energy flows and prices expected over an interval.

    Energy values are non-negative AC-side totals in kWh. Flows are assumed
    uniform within the interval. Prices are constant within the
    interval and may be negative. All numeric values must be finite.

    Raises:
        TypeError: A numeric value is not a Decimal.
        ValueError: A numeric value is non-finite or an energy is negative.
    """

    interval: Interval
    """Period covered by the forecast."""

    pv_generation: Energy
    """Expected AC energy supplied by PV generation."""

    house_consumption: Energy
    """Expected household consumption excluding EV charging."""

    import_price: Price
    """Import price in the request's currency per kWh."""

    export_price: Price
    """Export price in the request's currency per kWh."""

    import_tariff: TariffClassification
    """Classification of the import price, independent of charging permission."""

    def __post_init__(self) -> None:
        """Validate tariff classification, energy totals and signed prices."""
        if not isinstance(self.import_tariff, TariffClassification):
            raise TypeError("import_tariff must be a TariffClassification")
        price_fields = {"import_price", "export_price"}
        for field in fields(self):
            if field.name in ("interval", "import_tariff"):
                continue
            value: Decimal = getattr(self, field.name)
            if not isinstance(value, Decimal):
                raise TypeError(f"{field.name} must be a Decimal")
            if not value.is_finite():
                raise ValueError(f"{field.name} must be finite")
            if field.name not in price_fields and value < 0:
                raise ValueError(f"{field.name} must be non-negative")


@dataclass(frozen=True, slots=True)
class SimulationState:
    """Values needed to continue a simulated trajectory.

    Raises:
        TypeError: An energy value is not a Decimal.
        ValueError: A timestamp is naive or an energy is negative or non-finite.
    """

    at: datetime
    """Time represented by this state, normalized to UTC."""

    battery_energy: Energy
    """Stored energy in the house battery."""

    ev_battery_energy: Energy | None
    """Stored EV energy, or None when disconnected or when stored energy is unknown."""

    qualified_grid_charging_until: datetime | None
    """Exclusive expiry of dynamic permission established in this branch.

    Normalized to UTC. None means no qualification; an expiry at or before
    at is inactive. Forecast qualification is not live authorization.
    """

    ev_energy_remainder: Fraction = Fraction(0)
    """Exact kWh omitted by Decimal rounding, carried between simulation steps."""

    def __post_init__(self) -> None:
        """Normalize timestamps and validate stored energy."""
        if not isinstance(self.ev_energy_remainder, Fraction):
            raise TypeError("ev_energy_remainder must be a Fraction")
        if self.ev_battery_energy is None and self.ev_energy_remainder:
            raise ValueError("a disconnected EV cannot have an energy remainder")
        for name in ("at", "qualified_grid_charging_until"):
            stamp: datetime | None = getattr(self, name)
            if stamp is None and name == "qualified_grid_charging_until":
                continue
            if stamp is None or stamp.tzinfo is None or stamp.utcoffset() is None:
                raise ValueError(f"{name} must be timezone-aware")
            object.__setattr__(self, name, stamp.astimezone(timezone.utc))
        for name in ("battery_energy", "ev_battery_energy"):
            value: Decimal | None = getattr(self, name)
            if value is None and name == "ev_battery_energy":
                continue
            if not isinstance(value, Decimal):
                raise TypeError(f"{name} must be a Decimal")
            if not value.is_finite() or value < 0:
                raise ValueError(f"{name} must be finite and non-negative")


@dataclass(frozen=True, slots=True)
class SimulatedInterval:
    """State transition and AC-side energy flows over a simulated interval.

    Flow totals are finite, non-negative Decimals in kWh. Import/export and
    charge/discharge are separate totals, not net values. EV energy visibility
    must remain unchanged within an interval.

    Raises:
        TypeError: A flow value is not a Decimal.
        ValueError: Time boundaries are invalid, a flow is negative or
            non-finite, or EV presence and consumption are inconsistent.
    """

    start: SimulationState
    """System state at the inclusive start."""

    end: SimulationState
    """System state at the exclusive end."""

    pv_generation: Energy
    """Total AC energy supplied by PV generation."""

    house_consumption: Energy
    """Household consumption excluding EV charging."""

    ev_consumption: Energy
    """Total AC energy consumed by EV charging."""

    battery_charge: Energy
    """Total AC energy consumed by house battery charging."""

    battery_discharge: Energy
    """Total AC energy supplied by the house battery."""

    grid_import: Energy
    """Total energy imported from the grid."""

    grid_export: Energy
    """Total energy exported to the grid."""

    @property
    def interval(self) -> Interval:
        """Return the interval derived from the boundary-state timestamps."""
        return Interval(self.start.at, self.end.at)

    def __post_init__(self) -> None:
        """Validate boundaries and flows without imposing a battery model."""
        if self.end.at <= self.start.at:
            raise ValueError("end state must be after start state")
        if (self.start.ev_battery_energy is None) != (self.end.ev_battery_energy is None):
            raise ValueError("EV energy must be known at both boundaries or neither")
        for field in fields(self):
            if field.name in {"start", "end"}:
                continue
            value: Decimal = getattr(self, field.name)
            if not isinstance(value, Decimal):
                raise TypeError(f"{field.name} must be a Decimal")
            if not value.is_finite() or value < 0:
                raise ValueError(f"{field.name} must be finite and non-negative")


@dataclass(frozen=True, slots=True)
class ScheduleInterval:
    """Requested battery operation over an interval.

    Raises:
        TypeError: Forced battery power is neither a Decimal nor None.
        ValueError: Forced battery power is non-finite.
    """

    interval: Interval
    """Period during which the requested operation applies."""

    forced_battery_power: Power | None
    """Requested forced battery power.

    Positive requests maximum charge and negative requests maximum discharge.
    None means no forced operation.
    """

    target_energy: Energy | None = None
    """Stored-energy ceiling for charge or floor for discharge, otherwise None."""

    def same_control(self, other: ScheduleInterval) -> bool:
        """Return whether both intervals request the same power and energy target."""
        return self.forced_battery_power == other.forced_battery_power and self.target_energy == other.target_energy

    def __post_init__(self) -> None:
        """Validate the requested power independently of equipment limits."""
        if self.forced_battery_power is not None:
            if not isinstance(self.forced_battery_power, Decimal):
                raise TypeError("forced_battery_power must be a Decimal")
            if not self.forced_battery_power.is_finite():
                raise ValueError("forced_battery_power must be finite")

        if self.forced_battery_power == 0:
            raise ValueError("forced zero is not an installable control")
        if (self.forced_battery_power is not None) != (self.target_energy is not None):
            raise ValueError("only directional forced power requires target_energy")
        if self.target_energy is not None:
            if not isinstance(self.target_energy, Decimal):
                raise TypeError("target_energy must be a Decimal")
            if not self.target_energy.is_finite() or self.target_energy < 0:
                raise ValueError("target_energy must be finite and non-negative")


Schedule: TypeAlias = tuple[ScheduleInterval, ...]
"""Ordered battery-control intervals. A planning result covers its horizon contiguously."""


@dataclass(frozen=True, slots=True)
class ReserveMarginInterval:
    """Linearly interpolated stored energy set aside for unexpected demand."""

    interval: Interval
    """Time range covered by this margin."""
    start_margin: Energy
    """Margin at the start, in kWh."""
    end_margin: Energy
    """Limiting margin at the end, in kWh."""

    def __post_init__(self) -> None:
        for value in (self.start_margin, self.end_margin):
            if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
                raise ValueError("reserve margins must be finite non-negative energies")

    def at(self, at: datetime) -> Fraction:
        """Return the exact interpolated margin within this interval."""
        tick = timedelta(microseconds=1)
        elapsed = (at - self.interval.start) // tick
        duration = (self.interval.end - self.interval.start) // tick
        if not 0 <= elapsed <= duration:
            raise ValueError("time outside reserve margin interval")
        return Fraction(self.start_margin) + (Fraction(self.end_margin) - Fraction(self.start_margin)) * elapsed / duration


@dataclass(frozen=True, slots=True)
class PlanningResult(Generic[PlanningStateT]):
    """A planned schedule and its simulated outcome.

    Schedule and simulation cover the same horizon but may have different
    interval boundaries. Each simulation step starts from the full state left
    by the preceding step. Both sequences must be nonempty and contiguous.

    Raises:
        TypeError: Schedule or simulation is not a tuple.
        ValueError: The timestamp is naive, a sequence is empty or not
            contiguous, or the schedule and simulation horizons differ.
    """

    state: PlanningStateT
    """Strategy state to pass to the next call after processing this request's observed state."""

    generated_at: datetime
    """Planning request time, normalized to UTC."""

    schedule: Schedule
    """Battery-control schedule covering the planning horizon."""

    simulation: tuple[SimulatedInterval, ...]
    """Simulated energy flows and stored energy over the planning horizon."""

    def __post_init__(self) -> None:
        """Normalize the request time and validate temporal coverage."""
        if self.generated_at.tzinfo is None or self.generated_at.utcoffset() is None:
            raise ValueError("generated_at must be timezone-aware")
        object.__setattr__(self, "generated_at", self.generated_at.astimezone(timezone.utc))
        _validate_interval_sequence(items=self.schedule, name="schedule")
        _validate_interval_sequence(items=self.simulation, name="simulation")
        if any(previous.end != current.start for previous, current in zip(self.simulation, self.simulation[1:])):
            raise ValueError("simulation must continue from the preceding end state")
        if (
            self.schedule[0].interval.start != self.simulation[0].interval.start
            or self.schedule[-1].interval.end != self.simulation[-1].interval.end
        ):
            raise ValueError("schedule and simulation must cover the same horizon")
        if any(a.same_control(b) for a, b in zip(self.schedule, self.schedule[1:])):
            raise ValueError("adjacent schedule intervals must have different controls")


@dataclass(frozen=True, slots=True)
class SimulatorParams:
    """Fixed physical conditions and forecasts shared by simulation branches."""

    horizon: Interval
    """Period to plan; its start is the current planning time."""

    battery_parameters: BatteryParameters
    """Battery capacity, operating limits and efficiencies."""

    forecast: tuple[ForecastInterval, ...]
    """Expected external energy flows and prices covering the horizon."""

    grid_charging_windows: tuple[GridChargingWindow, ...]
    """Ordered, non-overlapping candidate grid-charging windows.

    Gaps mean no opportunity; an empty tuple is valid. Confirmed windows can
    be relied on, while unconfirmed windows require predicted qualification.
    """

    ev_parameters: EVParameters | None
    """Characteristics of the connected EV, or None when disconnected.

    Connection persists throughout the horizon. Future multi-vehicle input
    preparation must identify the connected vehicle and select its parameters.
    """

    ev_charging_power: Power
    """Positive AC charging power supplied by the home charger."""

    ev_charging_intervals: tuple[Interval, ...]
    """Ordered, non-overlapping expected EV charging periods.

    Gaps and an empty tuple are valid. Periods may extend beyond the horizon.
    Charging requires a connected EV and follows ev_charge_limit.
    """

    ev_charge_limit: EVChargeLimit = EVChargeLimit.BATTERY_CAPACITY
    """Limit applied to charger demand within the supplied opportunities."""

    def __post_init__(self) -> None:
        """Validate coverage and consistency with the equipment limits."""
        if not isinstance(self.ev_charge_limit, EVChargeLimit):
            raise TypeError("ev_charge_limit must be an EVChargeLimit")
        if not isinstance(self.ev_charging_power, Decimal):
            raise TypeError("ev_charging_power must be a Decimal")
        if not self.ev_charging_power.is_finite() or self.ev_charging_power <= 0:
            raise ValueError("ev_charging_power must be finite and positive")
        if not isinstance(self.ev_charging_intervals, tuple):
            raise TypeError("ev_charging_intervals must be a tuple")
        for previous, current in zip(self.ev_charging_intervals, self.ev_charging_intervals[1:]):
            if previous.end > current.start:
                raise ValueError("EV charging intervals must be ordered and non-overlapping")
        if not isinstance(self.grid_charging_windows, tuple):
            raise TypeError("grid_charging_windows must be a tuple")
        for previous, current in zip(self.grid_charging_windows, self.grid_charging_windows[1:]):
            if previous.interval.end > current.interval.start:
                raise ValueError("grid charging windows must be ordered and non-overlapping")
        _validate_interval_sequence(items=self.forecast, name="forecast")
        if (
            self.forecast[0].interval.start > self.horizon.start
            or self.forecast[-1].interval.end < self.horizon.end
        ):
            raise ValueError("forecast must cover the planning horizon")


@dataclass(frozen=True, slots=True)
class PlanningRequest(Generic[PlanningStateT]):
    """Planning inputs, including initial observations and the shared simulation context."""

    simulator_params: SimulatorParams
    """Physical conditions for this request; the horizon starts at planning time."""

    state: State
    """Observed battery state from which planning starts."""

    ev_state: EVState | None
    """Initial state of the vehicle identified by the simulator parameters."""

    battery_policy: BatteryPolicy
    """Economic assumptions used in planning."""

    previous_result: PlanningResult[PlanningStateT] | None = None
    """Last successful plan, including its schedule and strategy state."""

    reserve_margin: tuple[ReserveMarginInterval, ...] = ()
    """Margin forecast covering the horizon. An empty tuple means zero margin."""

    def margin_at(self, at: datetime) -> Fraction:
        """Return the unexpected-load margin at a decision time."""
        if not self.reserve_margin:
            return Fraction(0)
        for row in self.reserve_margin:
            if row.interval.start <= at < row.interval.end:
                return row.at(at)
        if at == self.reserve_margin[-1].interval.end:
            return Fraction(self.reserve_margin[-1].end_margin)
        raise ValueError("time outside reserve margin forecast")

    def margin_energy_at(self, at: datetime) -> Energy:
        """Express the interpolated margin in public energy units."""
        margin = self.margin_at(at)
        return Energy(Decimal(margin.numerator) / Decimal(margin.denominator))

    @property
    def initial_simulation_state(self) -> SimulationState:
        """Return the physical state at the start of this forecast horizon."""
        return SimulationState(
            at=self.simulator_params.horizon.start,
            battery_energy=self.state.battery_energy.value,
            ev_battery_energy=self.ev_state.battery_energy if self.ev_state is not None else None,
            qualified_grid_charging_until=None,
        )

    def __post_init__(self) -> None:
        """Check the observed states against the corresponding equipment."""
        params = self.simulator_params
        if not isinstance(self.reserve_margin, tuple):
            raise TypeError("reserve_margin must be a tuple")
        if self.reserve_margin:
            _validate_interval_sequence(items=self.reserve_margin, name="reserve_margin")
            if (self.reserve_margin[0].interval.start > params.horizon.start
                    or self.reserve_margin[-1].interval.end < params.horizon.end):
                raise ValueError("reserve_margin must cover the planning horizon")
        if (params.ev_parameters is None and self.ev_state is not None) or (
            params.ev_parameters is not None and params.ev_charge_limit is EVChargeLimit.BATTERY_CAPACITY
            and self.ev_state is None
        ):
            raise ValueError("EV state and EV parameters must be supplied together")
        if self.ev_state is not None and params.ev_parameters is not None:
            if self.ev_state.battery_energy > params.ev_parameters.battery_capacity:
                raise ValueError("EV battery energy exceeds battery capacity")
        if self.state.battery_energy.at > params.horizon.start:
            raise ValueError("state observation must not be after planning time")
        if self.state.battery_energy.value > params.battery_parameters.battery_capacity:
            raise ValueError("state battery energy must not exceed capacity")


def _validate_interval_sequence(
    *,
    items: (
        tuple[ScheduleInterval, ...]
        | tuple[SimulatedInterval, ...]
        | tuple[ForecastInterval, ...]
        | tuple[ReserveMarginInterval, ...]
    ),
    name: str,
) -> None:
    """Require a nonempty tuple of ordered, contiguous intervals.

    Args:
        items: Control, simulation or forecast intervals to validate.
        name: Field name used in validation errors.

    Raises:
        TypeError: The sequence is not a tuple.
        ValueError: The sequence is empty or its intervals are not contiguous.
    """
    if not isinstance(items, tuple):
        raise TypeError(f"{name} must be a tuple")
    if not items:
        raise ValueError(f"{name} must not be empty")
    for previous, current in zip(items, items[1:]):
        if previous.interval.end != current.interval.start:
            raise ValueError(f"{name} intervals must be ordered and contiguous")
