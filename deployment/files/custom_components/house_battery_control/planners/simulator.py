"""Interface for simulating individual battery-control intervals."""

from typing import Protocol

from .types import ScheduleInterval, SimulatedInterval, SimulationState


class Simulator(Protocol):
    """Simulate battery operation against fixed equipment and forecasts.

    Implementations receive shared battery parameters, forecasts, optional EV
    parameters, EV charging power and intervals, and grid-charging windows at
    construction. Calls perform no I/O, read no wall clock, and do not mutate
    branch state. Identical inputs and context produce identical results.

    The simulator calculates effects, including EV charging and dynamic-window
    qualification; it does not choose controls or minimize cost.
    """

    def step(
        self,
        state: SimulationState,
        control: ScheduleInterval,
    ) -> tuple[SimulatedInterval, ...]:
        """Apply one control interval from the supplied state.

        Args:
            state: Initial branch state, at the control interval's start.
            control: Battery operation and the period over which to apply it.

        Returns:
            Nonempty, contiguous simulated intervals covering the entire
            control period, split at relevant changes such as forecast
            boundaries or a battery reaching full. The first start state
            equals the supplied state, and adjacent end and start states
            match. The last end state can initialize the next step.

        Raises:
            ValueError: State time differs from the control interval's start,
                or the control period extends beyond the supplied context.
        """
        ...
