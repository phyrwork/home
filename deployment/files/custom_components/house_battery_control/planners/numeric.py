"""Exact conversions for installable energy and power settings."""

from decimal import Decimal
from fractions import Fraction


def exact_decimal(value: Fraction) -> Decimal:
    """Convert a terminating fraction without rounding to ambient Decimal precision."""
    denominator = value.denominator
    twos = (denominator & -denominator).bit_length() - 1
    denominator >>= twos
    fives = 0
    while denominator % 5 == 0:
        denominator //= 5
        fives += 1
    if denominator != 1:
        raise ValueError("setting has no finite Decimal representation")
    places = max(twos, fives)
    coefficient = value.numerator * 2 ** (places - twos) * 5 ** (places - fives)
    number = Decimal(coefficient).as_tuple()
    return Decimal((number.sign, number.digits, -places))
