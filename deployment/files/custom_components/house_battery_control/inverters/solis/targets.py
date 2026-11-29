"""Common SOC target grid across Solis slot allocations."""

from collections.abc import Sequence
from decimal import Decimal
from fractions import Fraction
from math import gcd, lcm

from ...planners.numeric import exact_decimal
from ...model import MINIMUM_SOC_PERCENT, ObservedCapability


def common_soc_range(requested: Decimal, capabilities: Sequence[ObservedCapability]) -> tuple[Decimal, Decimal, Decimal]:
    """Return the first, last and spacing of shared installable SOC percentages."""

    if not isinstance(requested, Decimal) or not requested.is_finite() or not capabilities:
        raise ValueError("reserve target capabilities are unavailable")
    return common_settings(max(requested, Decimal(MINIMUM_SOC_PERCENT)), Decimal(100), capabilities)


def common_settings(minimum: Decimal, maximum: Decimal,
                    capabilities: Sequence[ObservedCapability]) -> tuple[Decimal, Decimal, Decimal]:
    """Intersect native control grids within the supplied inclusive limits."""
    if not capabilities:
        raise ValueError("missing control capabilities")
    decimals = [minimum, maximum]
    for capability in capabilities:
        decimals.extend((capability.minimum, capability.maximum, capability.step))
    scale = lcm(*(Fraction(value).denominator for value in decimals))
    lower = _scale_decimal(max(minimum, *(cap.minimum for cap in capabilities)), scale)
    upper = _scale_decimal(min(maximum, *(cap.maximum for cap in capabilities)), scale)
    if lower > upper:
        raise ValueError("no common representable control setting")

    first = capabilities[0]
    residue = _scale_decimal(first.minimum, scale) % _scale_decimal(first.step, scale)
    modulus = _scale_decimal(first.step, scale)
    for capability in capabilities[1:]:
        residue, modulus = _merge_congruences(
            residue,
            modulus,
            _scale_decimal(capability.minimum, scale),
            _scale_decimal(capability.step, scale),
        )
    candidate = residue
    if candidate < lower:
        candidate += ((lower - candidate + modulus - 1) // modulus) * modulus
    if candidate > upper or any(
        (candidate - _scale_decimal(capability.minimum, scale))
        % _scale_decimal(capability.step, scale)
        != 0
        for capability in capabilities
    ):
        raise ValueError("reserve target capabilities have no common representable SOC")
    last = candidate + (upper - candidate) // modulus * modulus
    return (exact_decimal(Fraction(candidate, scale)), exact_decimal(Fraction(last, scale)),
            exact_decimal(Fraction(modulus, scale)))


def _scale_decimal(value: Decimal, scale: int) -> int:
    return int(Fraction(value) * scale)


def _merge_congruences(
    residue: int,
    modulus: int,
    other_residue: int,
    other_modulus: int,
) -> tuple[int, int]:
    common = gcd(modulus, other_modulus)
    difference = other_residue - residue
    if difference % common:
        raise ValueError("reserve target capabilities have no common representable SOC")
    left = modulus // common
    right = other_modulus // common
    offset = 0 if right == 1 else (difference // common * pow(left, -1, right)) % right
    combined = lcm(modulus, other_modulus)
    return (residue + modulus * offset) % combined, combined
