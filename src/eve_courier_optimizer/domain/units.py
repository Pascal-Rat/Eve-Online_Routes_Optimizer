"""Exact conversion between displayed amounts and the planner’s integer units."""

from __future__ import annotations

import re
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Final

VOLUME_UNITS_PER_M3: Final = 1_000  # 0.001 m3; contract demand rounds upward.
ISK_UNITS_PER_ISK: Final = 100  # centi-ISK.
_ISK_SUFFIXES: Final[dict[str, Decimal]] = {
    "": Decimal(1),
    "isk": Decimal(1),
    "k": Decimal(1_000),
    "m": Decimal(1_000_000),
    "b": Decimal(1_000_000_000),
}
_ISK_PATTERN: Final = re.compile(
    r"^\s*([+]?(?:\d+(?:\.\d*)?|\.\d+))\s*([kKmMbB]?)\s*(?:ISK)?\s*$",
    re.IGNORECASE,
)


def _decimal(value: Decimal | int | float | str) -> Decimal:
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError("expected a decimal number") from error


def cargo_volume_to_units(value_m3: Decimal | int | float | str) -> int:
    """Convert contract volume to conservative integer units (round demand upward)."""

    value = _decimal(value_m3)
    if not value.is_finite() or value < 0:
        raise ValueError("cargo volume must be a finite non-negative number")
    return int((value * VOLUME_UNITS_PER_M3).to_integral_value(rounding=ROUND_CEILING))


def cargo_capacity_to_units(value_m3: Decimal | int | float | str) -> int:
    """Convert ship capacity to conservative integer units (round capacity downward)."""

    value = _decimal(value_m3)
    if not value.is_finite() or value < 0:
        raise ValueError("cargo capacity must be a finite non-negative number")
    return int((value * VOLUME_UNITS_PER_M3).to_integral_value(rounding=ROUND_FLOOR))


def isk_to_units(value_isk: Decimal | int | float | str) -> int:
    """Convert ISK to centi-ISK, removing harmless JSON floating-point residue."""

    value = _decimal(value_isk)
    if not value.is_finite() or value < 0:
        raise ValueError("ISK value must be a finite non-negative number")
    return int((value * ISK_UNITS_PER_ISK).to_integral_value(rounding=ROUND_HALF_UP))


def parse_human_isk(value: object, *, unit: str = "auto") -> Decimal:
    """Parse a human collateral amount such as ``750M`` or ``4B`` exactly.

    When the text contains a K/M/B suffix it is authoritative. Otherwise ``unit`` may be
    ``auto``/``isk`` or one of those suffixes. Commas and underscores are accepted as visual
    separators, so ``1,250M`` is valid without introducing binary floating-point arithmetic.
    """

    normalized_unit = unit.strip().casefold()
    if normalized_unit == "auto":
        normalized_unit = ""
    if normalized_unit not in _ISK_SUFFIXES:
        raise ValueError("collateral unit must be auto, ISK, K, M, or B")
    text = str(value).replace(",", "").replace("_", "")
    match = _ISK_PATTERN.fullmatch(text)
    if match is None:
        raise ValueError("collateral must be a number, optionally followed by K, M, or B")
    number = Decimal(match.group(1))
    suffix = match.group(2).casefold()
    multiplier = _ISK_SUFFIXES[suffix or normalized_unit]
    amount = number * multiplier
    if not amount.is_finite() or amount < 0:
        raise ValueError("collateral must be a finite non-negative amount")
    return amount


def volume_units_to_decimal(units: int) -> Decimal:
    return Decimal(units) / VOLUME_UNITS_PER_M3


def isk_units_to_decimal(units: int) -> Decimal:
    return Decimal(units) / ISK_UNITS_PER_ISK
