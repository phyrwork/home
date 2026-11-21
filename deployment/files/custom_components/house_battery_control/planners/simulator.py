"""Deterministic AC energy simulation for the commissioned feed-in priority mode."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from fractions import Fraction
from math import ceil

from .types import Energy, ForecastInterval, SimulatorParams, ScheduleInterval, SimulatedInterval, SimulationState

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
        ev = params.ev_parameters
        interval = control.interval
        if state.at != interval.start or not horizon.start <= state.at < interval.end <= horizon.end:
            raise ValueError("control must start at state.at and lie within the simulation horizon")
        if state.battery_energy > params.battery_parameters.battery_capacity:
            raise ValueError("house battery energy exceeds capacity")
        if (ev is None) != (state.ev_battery_energy is None):
            raise ValueError("EV presence differs from simulation context")
        if ev is not None and state.ev_battery_energy is not None:
            exact_energy = Fraction(state.ev_battery_energy) + state.ev_energy_remainder
            if not 0 <= exact_energy <= ev.battery_capacity:
                raise ValueError("EV battery energy outside capacity bounds")

        battery = params.battery_parameters
        target = control.target_energy
        requested = control.forced_battery_power
        if target is not None and requested is not None:
            targets = battery.charge_targets if requested > 0 else battery.discharge_targets
            if targets.at_most(target) != target:
                raise ValueError("target_energy is not installable for this direction")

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
        ev_power = _ZERO
        remainder = state.ev_energy_remainder
        rate = Fraction(0)
        remaining = Fraction(0)
        if ev is not None and ev_energy is not None:
            remaining = Fraction(ev.battery_capacity) - Fraction(ev_energy) - remainder
            if remaining and any(i.start <= at < i.end for i in params.ev_charging_intervals):
                ev_power = params.ev_charging_power
                rate = Fraction(ev_power) * Fraction(ev.charge_efficiency) / 3_600_000_000
                ticks = ceil(remaining / rate)
                if ticks < (end - at) // _MICROSECOND:
                    end = at + ticks * _MICROSECOND

        window = next((w for w in params.grid_charging_windows if w.interval.start <= at < w.interval.end), None)
        expiry = state.qualified_grid_charging_until
        if expiry is not None and expiry <= at:
            expiry = None
        if window is not None and not window.confirmed and ev_power > _EV_QUALIFICATION_POWER:
            expiry = at.replace(minute=30 * (at.minute // 30), second=0, microsecond=0) + timedelta(minutes=30)
        if expiry is not None:
            end = min(end, expiry)
        authorized = expiry is not None or (window is not None and window.confirmed)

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
        ev_load = ev_power * hours
        if rate and ev is not None:
            added = min(remaining, rate * ((end - at) // _MICROSECOND))
            ac = added / Fraction(ev.charge_efficiency)
            ev_load = Decimal(ac.numerator) / Decimal(ac.denominator)
            exact_energy = Fraction(ev.battery_capacity) - remaining + added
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
