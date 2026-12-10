"""Parsing helpers shared by every importer, so plug-ins never re-implement them."""

from __future__ import annotations

import datetime as dt
import hashlib
import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import pandas as pd

NULL_TOKENS = {"", "nvt", "n/a", "na", "nan", "none", "-", "--", "nd", "n.d."}
_HASHED_ID_BASE = 10**15
_HASHED_ID_SPAN = 8 * 10**15
_DAYS_PER_MONTH = 30.4375  # 365.25 / 12, average month length over a 4-year leap cycle
_DURATION_TO_MONTHS: dict[str, float] = {
    **dict.fromkeys(("day", "days", "d", "dag", "dagen"), 1 / _DAYS_PER_MONTH),
    **dict.fromkeys(("week", "weeks", "wk", "wks", "w", "weken"), 7 / _DAYS_PER_MONTH),
    **dict.fromkeys(("month", "months", "mo", "mth", "maand", "maanden"), 1.0),
    **dict.fromkeys(("year", "years", "yr", "yrs", "y", "jaar", "jaren"), 12.0),
}


class IngestError(Exception):
    """A problem the admin can fix; the message is shown to them, so it must not contain paths.

    ``option`` names the importer setting at fault and ``item`` the column or analyte within it, so
    the mapping form can point at the exact place.
    """

    def __init__(self, message: str, *, option: str | None = None, item: str | None = None):
        super().__init__(message)
        self.option, self.item = option, item


def is_null(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    return isinstance(value, str) and value.strip().lower() in NULL_TOKENS


def text(value: Any) -> str | None:
    return None if is_null(value) else str(value).strip()


@dataclass
class ParsedNumber:
    value: float | None
    operator: str = "="  # '=', '<', '>'
    flag: str | None = None  # below_range | above_range | extrapolated | unparseable
    raw: str | None = None


def parse_number(value: Any) -> ParsedNumber:
    """Parse lab-style numbers: '45,24', '1062900', '50.54', '<', '>', '*0,89' (extrapolated)."""
    if is_null(value):
        return ParsedNumber(None, raw=None if value is None else str(value))
    if isinstance(value, int | float) and not isinstance(value, bool):
        return ParsedNumber(float(value), raw=str(value))
    raw = str(value).strip()
    rest, flag, operator = raw, None, "="
    if rest.startswith("*"):
        flag, rest = "extrapolated", rest[1:].strip()
    if rest[:1] in ("<", ">"):
        operator = rest[0]
        rest = rest[1:].lstrip("=").strip()
        flag = "below_range" if operator == "<" else "above_range"
        if not rest:  # A bare '<' or '>' means out of range without a reported value.
            return ParsedNumber(None, operator, flag, raw)
    if "," in rest and "." in rest:
        rest = rest.replace(".", "").replace(",", ".")
    elif "," in rest:
        rest = rest.replace(",", ".")
    try:
        return ParsedNumber(float(rest), operator, flag, raw)
    except ValueError:
        return ParsedNumber(None, operator, "unparseable", raw)


def duration_in_months(value: float, unit: str | None) -> float | None:
    if not unit:
        return None
    factor = _DURATION_TO_MONTHS.get(unit.strip().lower())
    return None if factor is None else round(value * factor, 2)


def to_date(value: Any) -> dt.date | None:
    if is_null(value):
        return None
    try:
        stamp = pd.to_datetime(value, dayfirst=True)
    except (ValueError, TypeError):
        return None
    return None if pd.isna(stamp) else stamp.date()


def normalise_patient_ids(values: Iterable[Any]) -> list[str | None]:
    """Take patient IDs as written, whatever the study's scheme; blank cells become None."""
    return [_patient_id(value) for value in values]


def _patient_id(value: Any) -> str | None:
    if is_null(value):
        return None
    # One sheet stores 12 as a number and another as text; spreadsheets often turn it into 12.0.
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip() or None


def person_id_for(study_id: str, source_id: str) -> int:
    # A 10^8 range collided by chance once tens of thousands of IDC patients were loaded. This one keeps
    # collisions negligible while staying below 2^53, so IDs survive JSON in the browser. It sits above
    # every earlier scheme (small numbers derived from IMO IDs, then a 500M-600M hash range), so rows
    # imported under those can never clash with new ones.
    digest = int(hashlib.md5(f"{study_id}:{source_id}".encode()).hexdigest()[:15], 16)
    return _HASHED_ID_BASE + digest % _HASHED_ID_SPAN
