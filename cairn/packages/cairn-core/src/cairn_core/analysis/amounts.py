"""Amounts and month headings as finance exports write them.

An amount is read exactly or refused, never guessed: thousands separators, a leading pound
sign and accounting brackets for negatives are accepted, and anything else is an error the
caller reports with its row and column. Excel numbers arrive as floats, which are read through
their shortest text form, so 0.1 stays 0.1.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Final

_PLAIN: Final = re.compile(r"\d+(\.\d+)?")
_GROUPED: Final = re.compile(r"\d{1,3}(,\d{3})+(\.\d+)?")
_ISO_MONTH: Final = re.compile(r"(\d{4})-(\d{2})")
_SLASH_MONTH: Final = re.compile(r"(\d{2})/(\d{4})")
_NAMED_MONTH: Final = re.compile(r"([a-z]+)[ -](\d{2}|\d{4})")
_MONTHS: Final = {
    name: number
    for number, names in enumerate(
        (
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ),
        start=1,
    )
    for name in names
}


class AmountError(ValueError):
    """A cell holds something that is not an amount."""


def _from_number(value: object) -> Decimal:
    if isinstance(value, bool):
        raise AmountError("a true or false value is not an amount")
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, int):
        number = Decimal(value)
    elif isinstance(value, float):
        number = Decimal(str(value))
    else:
        raise AmountError(f"a {type(value).__name__} is not an amount")
    if not number.is_finite():
        raise AmountError("an amount must be a finite number")
    return number


def _from_text(text: str) -> Decimal:
    body, negative = text, False
    if body.startswith("(") and body.endswith(")"):
        body, negative = body[1:-1].strip(), True
    if body.startswith("-"):
        if negative:
            raise AmountError("an amount is negative twice")
        body, negative = body[1:], True
    body = body.removeprefix("£")
    if not (_PLAIN.fullmatch(body) or _GROUPED.fullmatch(body)):
        raise AmountError("the text is not an amount")
    try:
        number = Decimal(body.replace(",", ""))
    except InvalidOperation:  # pragma: no cover - the patterns only allow valid numbers
        raise AmountError("the text is not an amount") from None
    return -number if negative else number


def parse_amount(value: object) -> Decimal | None:
    """The amount in a cell, or ``None`` when the cell is empty."""
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        return _from_text(text) if text else None
    return _from_number(value)


def _month_label(year: int, month: int) -> str | None:
    if not 1 <= month <= 12:
        return None
    return f"{year:04d}-{month:02d}"


def parse_month(name: str) -> str | None:
    """A heading such as ``Jan-26`` or ``2026-01`` as ``YYYY-MM``, or ``None``."""
    text = name.strip().casefold()
    if match := _ISO_MONTH.fullmatch(text):
        return _month_label(int(match[1]), int(match[2]))
    if match := _SLASH_MONTH.fullmatch(text):
        return _month_label(int(match[2]), int(match[1]))
    if (match := _NAMED_MONTH.fullmatch(text)) and match[1] in _MONTHS:
        year = int(match[2])
        return _month_label(year + 2000 if year < 100 else year, _MONTHS[match[1]])
    return None
