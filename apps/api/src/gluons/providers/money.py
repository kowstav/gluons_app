"""Provider decimal amounts as integer minor units.

Several providers report money as decimal strings ("13.00") or numbers in major units. Policy limits
and receipts use integer minor units, so the conversion must be exact: an amount with more decimal
places than the currency has, or one that is not a number at all, is reported as unknown (None)
instead of being rounded into something a policy check would trust.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

# ISO 4217 currencies whose minor unit is not cents. Anything not listed has two decimal places.
ZERO_DECIMAL = frozenset({"BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW", "PYG", "RWF", "UGX", "VND", "VUV",
                          "XAF", "XOF", "XPF"})
THREE_DECIMAL = frozenset({"BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND"})


def exponent(currency: str) -> int:
    code = currency.upper()
    return 0 if code in ZERO_DECIMAL else 3 if code in THREE_DECIMAL else 2


def to_minor(amount: Any, currency: str) -> int | None:
    """`"13.50"`, `13.5` or `13` in `currency` as minor units, or None if it is not exact."""
    if isinstance(amount, bool) or not isinstance(amount, str | int | float):
        return None
    try:
        value = Decimal(str(amount).strip()) * (Decimal(10) ** exponent(currency))
    except InvalidOperation:
        return None
    if not value.is_finite() or value != value.to_integral_value():
        return None
    return int(value)


def from_minor(amount_minor: int, currency: str) -> str:
    """Minor units as the plain decimal string most provider APIs accept."""
    places = exponent(currency)
    return str((Decimal(amount_minor) / (Decimal(10) ** places)).quantize(Decimal(1).scaleb(-places)))
