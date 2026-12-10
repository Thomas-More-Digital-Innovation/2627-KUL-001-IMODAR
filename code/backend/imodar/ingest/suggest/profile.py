"""What a column looks like, decided from its header and values alone (no model involved)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

import pandas as pd

from ..values import is_null, parse_number, to_date

Kind = Literal["id", "numeric", "categorical", "date", "text", "empty"]
MAX_CATEGORIES = 20  # more distinct values than this is free text, an ID or a measurement

# Header suffixes and bracketed units, in the spellings study sheets use.
_UNITS = {
    "mg_l": "mg/L",
    "mg/l": "mg/L",
    "g_dl": "g/dL",
    "g/dl": "g/dL",
    "u_ml": "U/mL",
    "u/ml": "U/mL",
    "pg_ml": "pg/mL",
    "pg/ml": "pg/mL",
    "x10^9_l": "10^9/L",
    "10^9/l": "10^9/L",
    "kg": "kg",
    "cm": "cm",
    "cm3": "cm3",
    "kg/m2": "kg/m2",
    "maanden": "months",
    "months": "months",
    "jaar": "years",
    "years": "years",
    "%": "%",
}
_BRACKET = re.compile(r"\s*[(\[]([^)\]]+)[)\]]\s*$")
_ID_HEADER = re.compile(r"(^|[\s_-])(id|nr|nummer|number|studienummer|studienr|patient|subject)([\s_-]|$)", re.I)


@dataclass
class ColumnProfile:
    name: str
    term: str  # the header without its unit, used to search concepts
    kind: Kind
    unit: str | None
    distinct_count: int
    numeric_share: float
    values: list[str] = field(default_factory=list)  # only for categorical columns


def split_unit(header: str) -> tuple[str, str | None]:
    """'CRP_mg_L' -> ('CRP', 'mg/L'); 'Gewicht (kg)' -> ('Gewicht', 'kg')."""
    text = header.strip()
    bracket = _BRACKET.search(text)
    if bracket and bracket.group(1).strip().lower() in _UNITS:
        return text[: bracket.start()].strip(), _UNITS[bracket.group(1).strip().lower()]
    lowered = text.lower()
    for suffix in sorted(_UNITS, key=len, reverse=True):
        for joiner in ("_", " "):
            if lowered.endswith(joiner + suffix):
                return text[: -len(suffix) - 1].strip(" _"), _UNITS[suffix]
    return text, None


def _readable(term: str) -> str:
    return re.sub(r"[_\s]+", " ", term).strip()


def profile_column(name: str, series: pd.Series) -> ColumnProfile:
    present = [v for v in series if not is_null(v)]
    term, unit = split_unit(str(name))
    term = _readable(term)
    if not present:
        return ColumnProfile(name, term, "empty", unit, 0, 0.0)
    texts = [str(v).strip() for v in present]
    distinct = sorted(set(texts))
    numeric = sum(1 for v in present if parse_number(v).value is not None) / len(present)
    dated = sum(1 for v in present if not isinstance(v, int | float) and to_date(v) is not None) / len(present)
    unique = len(distinct) == len(texts)

    looks_like_codes = numeric < 0.5 and all(any(ch.isdigit() for ch in t) for t in texts)
    if unique and len(distinct) >= 5 and (_ID_HEADER.search(str(name)) or looks_like_codes):
        kind: Kind = "id"
    elif dated >= 0.8:
        kind = "date"
    elif numeric >= 0.8 and len(distinct) > 5:
        kind = "numeric"
    elif len(distinct) <= MAX_CATEGORIES:
        kind = "categorical"
    elif numeric >= 0.8:
        kind = "numeric"
    else:
        kind = "text"
    values = distinct if kind == "categorical" else []
    return ColumnProfile(name, term, kind, unit, len(distinct), round(numeric, 2), values)


def profile_frame(frame: pd.DataFrame) -> list[ColumnProfile]:
    return [profile_column(str(column).strip(), frame[column]) for column in frame.columns]


def id_column(profiles: list[ColumnProfile]) -> str | None:
    """The patient ID column: an ID-like column, preferring one whose header says so."""
    ids = [p for p in profiles if p.kind == "id"]
    preferred = [p for p in ids if _ID_HEADER.search(p.name)] or ids
    return preferred[0].name if preferred else None
