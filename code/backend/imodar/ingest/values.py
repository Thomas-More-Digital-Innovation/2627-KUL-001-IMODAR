"""Parsing helpers shared by every importer, so plug-ins never re-implement them."""

from __future__ import annotations

import datetime as dt
import hashlib
import math
import re
from dataclasses import dataclass
from typing import Any

import pandas as pd

NULL_TOKENS = {"", "nvt", "n/a", "na", "nan", "none", "-", "--", "nd", "n.d."}
_IMO_ID = re.compile(r"IMO[\s_-]?(\d{3})[\s_-](\d{3})", re.I)


class IngestError(Exception):
    """A problem the admin can fix; the message is shown to them, so it must not contain paths."""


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


def to_date(value: Any) -> dt.date | None:
    if is_null(value):
        return None
    try:
        stamp = pd.to_datetime(value, dayfirst=True)
    except (ValueError, TypeError):
        return None
    return None if pd.isna(stamp) else stamp.date()


def normalise_patient_id(raw: Any, free_form: bool) -> str | None:
    """IMO studies use 'IMO-001-005'-style IDs; anything else is a footer or legend row unless free_form."""
    if is_null(raw):
        return None
    match = _IMO_ID.search(str(raw))
    if match:
        return f"IMO-{match.group(1)}-{match.group(2)}"
    return str(raw).strip() if free_form else None


def person_id_for(study_id: str, source_id: str) -> int:
    # IMO IDs keep the PoC formula so imported rows line up with the warehouse that was copied from it.
    match = _IMO_ID.fullmatch(source_id)
    if match:
        return int(match.group(1)) * 100_000 + int(match.group(2))
    digest = int(hashlib.md5(f"{study_id}:{source_id}".encode()).hexdigest()[:10], 16)
    return 500_000_000 + digest % 100_000_000
