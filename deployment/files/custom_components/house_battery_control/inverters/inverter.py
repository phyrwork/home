"""Planning observations and replaceable, time-bounded inverter instructions."""

from dataclasses import dataclass
from typing import Protocol

from ..planners.types import Energy, EnergyTargetRange, Observation, Power, Schedule


@dataclass(frozen=True, slots=True)
class InverterObservation:
    """Inverter-derived planning inputs; unavailable values are absent."""

    battery_energy: Observation[Energy] | None
    """Stored kWh and device sample time."""
    maximum_charge_power: Power | None
    """Available maximum charge power in kW."""
    maximum_discharge_power: Power | None
    """Available maximum discharge power in kW."""
    charge_targets: EnergyTargetRange | None
    """Installable charge ceilings in kWh."""
    discharge_targets: EnergyTargetRange | None
    """Installable discharge floors in kWh."""


class Inverter(Protocol):
    """Device boundary for a controller supplying an authorised schedule prefix."""

    def observe(self) -> InverterObservation:
        """Read current planning inputs."""

    async def install(self, schedule: Schedule) -> None:
        """Accept responsibility for the authorised, time-bounded replacement schedule.

        Gaps and an empty schedule request unforced operation. Resubmitting
        the same schedule preserves work in progress. Return acknowledges
        acceptance while the adapter reconciles the hardware and readback.
        """
