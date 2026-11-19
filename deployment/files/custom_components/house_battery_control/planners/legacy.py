"""Continuation state for the existing full-SOC cycling strategy."""

from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class CyclePhase(Enum):
    """Direction of the active full-SOC cycle leg."""

    DISCHARGING = "discharging"
    RECHARGING = "recharging"


@dataclass(frozen=True, slots=True)
class CycleProgress:
    """Active cycle leg retained across planning requests."""

    phase: CyclePhase
    """Leg currently selected by the strategy."""

    ends_at: datetime
    """Original deadline for this leg."""


@dataclass(frozen=True, slots=True)
class CycleMemory:
    """Continuation state carried by the existing strategy's planning result."""

    cycle: CycleProgress | None
    """Active cycle leg, or None outside a cycle."""

    last_cycle_observation_at: datetime | None
    """Device observation last used to enter cycle discharge."""
