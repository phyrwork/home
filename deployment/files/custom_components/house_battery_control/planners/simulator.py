"""Deterministic AC energy simulation for the commissioned feed-in priority mode."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from fractions import Fraction
from math import ceil

from .types import (
    Energy, EVChargeLimit, EVState, ForecastInterval, Interval, Power, ScheduleInterval,
    SimulatedInterval, SimulationState, SimulatorParams,
)

_ZERO = Decimal(0)
_MICROSECOND = timedelta(microseconds=1)
_US_PER_HOUR = Decimal(3_600_000_000)
_EV_QUALIFICATION_POWER = Decimal("0.05")  # kW, strictly above the guard threshold


def _hours(start: datetime, end: datetime) -> Decimal:
    """Return elapsed hours without a float conversion."""
    return Decimal((end - start) // _MICROSECOND) / _US_PER_HOUR


def _limit_time(start: datetime, end: datetime, available: Decimal, rate: Decimal) -> datetime:
    """Return the first representable time at a stored-energy limit, or end."""
    if rate <= 0 or available >= rate * _hours(start, end):
        return end
    micros = (available * _US_PER_HOUR / rate).to_integral_value(rounding=ROUND_CEILING)
    return start + timedelta(microseconds=max(1, int(micros)))


class Simulator:
    """Simulate household energy flows using fixed equipment and forecasts.

    PV offsets site demand, including EV charging. Unforced operation supplies
    residual demand and exports surplus PV. Reaching a target releases forced
    operation for the rest of the control interval. A blocked charge uses
    unforced operation.
    """

    def __init__(self, params: SimulatorParams) -> None:
        """Bind the conditions shared by every step and simulation branch."""
        self._params = params

    def _available_ev_charge(self, stored: Fraction | None) -> Fraction | None:
        """Return available AC kWh, or None when charger demand is unlimited."""
        ev = self._params.ev_parameters
        if ev is None:
            if stored is not None:
                raise ValueError("EV presence differs from simulation context")
            return Fraction(0)
        if stored is not None and not 0 <= stored <= ev.battery_capacity:
            raise ValueError("EV battery energy outside capacity bounds")
        if self._params.ev_charge_limit is EVChargeLimit.UNLIMITED:
            return None
        if stored is None:
            raise ValueError("capacity-limited charging requires EV stored energy")
        return (Fraction(ev.battery_capacity) - stored) / Fraction(ev.charge_efficiency)

    def _ev_charge_end(self, start: datetime, end: datetime, available: Fraction | None) -> datetime:
        """Return the last boundary of draw before the opportunity ends or capacity is reached."""
        if available is not None:
            ticks = ceil(available * 3_600_000_000 / Fraction(self._params.ev_charging_power))
            if ticks < (end - start) // _MICROSECOND:
                return start + ticks * _MICROSECOND
        return end

    def expected_ev_charging(self, state: EVState | None) -> tuple[Interval, ...]:
        """Project charger draw within the horizon from the initial EV stored energy."""
        available = self._available_ev_charge(Fraction(state.battery_energy) if state else None)
        horizon = self._params.horizon
        periods = []
        for opportunity in self._params.ev_charging_intervals:
            if available == 0:
                break
            start = max(horizon.start, opportunity.start)
            end = min(horizon.end, opportunity.end)
            if start >= end:
                continue
            end = self._ev_charge_end(start, end, available)
            periods.append(Interval(start, end))
            if available is not None:
                available -= self._ev_transfer(start, end, self._params.ev_charging_power, available)
        return tuple(periods)

    @staticmethod
    def _ev_transfer(start: datetime, end: datetime, power: Power, available: Fraction | None) -> Fraction:
        """Return AC kWh drawn at the given power, capped by remaining AC demand."""
        energy = Fraction(power) * ((end - start) // _MICROSECOND) / 3_600_000_000
        return energy if available is None else min(energy, available)

    @staticmethod
    def _stored_ev_energy(state: SimulationState) -> Fraction | None:
        """Read stored EV energy including the precision retained across boundaries."""
        if state.ev_battery_energy is None:
            return None
        return Fraction(state.ev_battery_energy) + state.ev_energy_remainder

    def ev_charging_power(self, state: SimulationState) -> Power:
        """Return active charger power at the state's timestamp."""
        available = self._available_ev_charge(self._stored_ev_energy(state))
        return self._ev_power_at(state.at, available)

    def _ev_power_at(self, at: datetime, available: Fraction | None) -> Power:
        if available != 0 and any(i.start <= at < i.end for i in self._params.ev_charging_intervals):
            return self._params.ev_charging_power
        return Power(_ZERO)

    def ev_consumption(self, state: SimulationState, end: datetime) -> Fraction:
        """Return exact AC demand from state.at to end across all charging opportunities."""
        horizon = self._params.horizon
        if not horizon.start <= state.at <= end <= horizon.end:
            raise ValueError("EV consumption interval must lie within the simulation horizon")
        available = self._available_ev_charge(self._stored_ev_energy(state))
        demand = Fraction(0)
        for opportunity in self._params.ev_charging_intervals:
            start = max(state.at, opportunity.start)
            stop = min(end, opportunity.end)
            if start < stop:
                demand += self._ev_transfer(start, stop, self._params.ev_charging_power, None)
        return demand if available is None else min(demand, available)

    def grid_charging_permission(self, state: SimulationState) -> tuple[bool, datetime | None]:
        """Return present authorisation and the expiry of any qualified dynamic slot."""
        return self._permission(state, self.ev_charging_power(state))

    def _permission(self, state: SimulationState, ev_power: Power) -> tuple[bool, datetime | None]:
        at = state.at
        window = next((w for w in self._params.grid_charging_windows if w.interval.start <= at < w.interval.end), None)
        expiry = state.qualified_grid_charging_until
        if expiry is not None and expiry <= at:
            expiry = None
        if window is not None and not window.confirmed and ev_power > _EV_QUALIFICATION_POWER:
            expiry = at.replace(minute=30 * (at.minute // 30), second=0, microsecond=0) + timedelta(minutes=30)
        return expiry is not None or (window is not None and window.confirmed), expiry

    def step(self, state: SimulationState, control: ScheduleInterval) -> tuple[SimulatedInterval, ...]:
        """Apply one control, splitting at forecast, permission and energy boundaries.

        Args:
            state: Initial state, including any qualification from earlier steps.
            control: Signed AC power to request over the specified interval.

        Returns:
            Contiguous transitions covering the control interval.

        Raises:
            ValueError: The time, horizon or stored energy is incompatible with the context.
        """
        return tuple(self.transitions(state, control))

    def transitions(self, state: SimulationState, control: ScheduleInterval) -> Iterator[SimulatedInterval]:
        """Yield successive constant-rate transitions while the control remains installed."""
        params = self._params
        horizon = params.horizon
        interval = control.interval
        if state.at != interval.start or not horizon.start <= state.at < interval.end <= horizon.end:
            raise ValueError("control must start at state.at and lie within the simulation horizon")
        if state.battery_energy > params.battery_parameters.battery_capacity:
            raise ValueError("house battery energy exceeds capacity")
        self._available_ev_charge(self._stored_ev_energy(state))

        battery = params.battery_parameters
        target = control.target_energy
        requested = control.forced_battery_power
        if target is not None and requested is not None:
            targets = battery.charge_targets if requested > 0 else battery.discharge_targets
            if targets.at_most(target) != target:
                raise ValueError("target_energy is not installable for this direction")

        if requested not in battery.installable_powers:
            raise ValueError("forced power must equal the equipment maximum for its direction")

        boundaries = {interval.start, interval.end}
        sources = (
            *params.ev_charging_intervals,
            *(window.interval for window in params.grid_charging_windows),
            *(forecast.interval for forecast in params.forecast),
        )
        for source in sources:
            boundaries.update(t for t in (source.start, source.end) if interval.start < t < interval.end)
        if state.qualified_grid_charging_until is not None and state.at < state.qualified_grid_charging_until < interval.end:
            boundaries.add(state.qualified_grid_charging_until)
        active_control = control
        for boundary in sorted(boundaries)[1:]:
            forecast = next(f for f in params.forecast if f.interval.start <= state.at < f.interval.end)
            while state.at < boundary:
                if active_control.target_energy is not None and requested is not None:
                    reached = (
                        state.battery_energy >= active_control.target_energy if requested > 0
                        else state.battery_energy <= active_control.target_energy
                    )
                    if reached:
                        active_control = ScheduleInterval(interval, None)
                transition = self._advance(state, active_control, forecast, boundary)
                yield transition
                state = transition.end

    def _advance(
        self, state: SimulationState, control: ScheduleInterval, forecast: ForecastInterval, end: datetime
    ) -> SimulatedInterval:
        """Integrate constant rates up to the earliest change in this segment."""
        params = self._params
        battery = params.battery_parameters
        ev = params.ev_parameters
        at = state.at
        duration = _hours(forecast.interval.start, forecast.interval.end)
        pv_power = forecast.pv_generation / duration
        house_power = forecast.house_consumption / duration
        ev_energy = state.ev_battery_energy
        remainder = state.ev_energy_remainder
        stored = self._stored_ev_energy(state)
        available = self._available_ev_charge(stored)
        ev_power = self._ev_power_at(at, available)
        if ev_power:
            end = self._ev_charge_end(at, end, available)
        authorized, expiry = self._permission(state, ev_power)
        if expiry is not None:
            end = min(end, expiry)

        requested = control.forced_battery_power
        if requested is None or (requested > 0 and not authorized):
            requested_power = -max(_ZERO, house_power + ev_power - pv_power)
        else:
            requested_power = requested
        charge = min(max(requested_power, _ZERO), battery.maximum_charge_power)
        discharge = min(max(-requested_power, _ZERO), battery.maximum_discharge_power)
        ceiling = battery.battery_capacity
        floor = battery.minimum_energy
        if control.target_energy is not None and requested is not None:
            if requested > 0:
                ceiling = control.target_energy
            else:
                floor = max(floor, control.target_energy)
        headroom = ceiling - state.battery_energy
        usable = max(_ZERO, state.battery_energy - floor)
        if headroom == 0:
            charge = _ZERO
        if usable == 0:
            discharge = _ZERO
        end = _limit_time(at, end, headroom, charge * battery.charge_efficiency)
        end = _limit_time(at, end, usable, discharge / battery.discharge_efficiency)

        hours = _hours(at, end)
        pv = pv_power * hours
        house = house_power * hours
        ac = self._ev_transfer(at, end, ev_power, available)
        ev_load = Decimal(ac.numerator) / Decimal(ac.denominator)
        if ac and stored is not None and ev is not None:
            exact_energy = min(Fraction(ev.battery_capacity), stored + ac * Fraction(ev.charge_efficiency))
            ev_energy = Energy(Decimal(exact_energy.numerator) / Decimal(exact_energy.denominator))
            remainder = exact_energy - Fraction(ev_energy)
        ac_to_full = headroom / battery.charge_efficiency
        ac_to_floor = usable * battery.discharge_efficiency
        charged = min(ac_to_full, charge * hours)
        discharged = min(ac_to_floor, discharge * hours)
        # Keep the input precision for a hold and the installable endpoint
        # for saturation. Even adding Decimal(0) can round an observation
        # beyond the specified capacity under the active Decimal context.
        energy = state.battery_energy
        if charged > 0:
            if charged == ac_to_full:
                energy = ceiling
            else:
                energy = Energy(min(ceiling, max(energy, energy + charged * battery.charge_efficiency)))
        elif discharged > 0:
            if discharged == ac_to_floor:
                energy = floor
            else:
                energy = Energy(max(floor, min(energy, energy - discharged / battery.discharge_efficiency)))
        grid = house + ev_load + charged - pv - discharged
        next_state = SimulationState(
            at=end, battery_energy=energy,
            ev_battery_energy=ev_energy, ev_energy_remainder=remainder, qualified_grid_charging_until=expiry if expiry and expiry > end else None,
        )
        return SimulatedInterval(
            start=state, end=next_state, pv_generation=Energy(pv), house_consumption=Energy(house),
            ev_consumption=Energy(ev_load), battery_charge=Energy(charged), battery_discharge=Energy(discharged),
            grid_import=Energy(max(grid, _ZERO)), grid_export=Energy(max(-grid, _ZERO)),
        )
