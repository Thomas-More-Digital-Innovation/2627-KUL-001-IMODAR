"""Deterministic recognition of common clinical columns, in Dutch and English."""

from __future__ import annotations

import re

from .profile import ColumnProfile

SEX = {
    "m": "M", "man": "M", "male": "M", "mannelijk": "M",
    "v": "F", "f": "F", "vrouw": "F", "female": "F", "vrouwelijk": "F",
}  # fmt: skip
YES_NO = {"ja": "Yes", "j": "Yes", "yes": "Yes", "y": "Yes", "nee": "No", "n": "No", "no": "No"}
COHORT = {
    "kanker": "case", "case": "case", "patiënt": "case", "patient": "case", "cases": "case",
    "controle": "control", "control": "control", "controls": "control", "gezond": "control",
}  # fmt: skip
_AGE = re.compile(r"^(leeftijd|age)\b", re.I)
_BIRTH = re.compile(r"geboorte|birth", re.I)


def value_map(values: list[str], table: dict[str, str]) -> dict[str, str] | None:
    """Map every value through ``table`` (case-insensitive), or None when any value is unknown."""
    mapped = {value: table.get(value.strip().lower()) for value in values}
    return mapped if values and all(mapped.values()) else None


def person_target(profile: ColumnProfile) -> tuple[str, dict | None, str] | None:
    """(target, value map, reason) for columns that describe the person rather than a fact."""
    if profile.kind == "categorical":
        if (sex := value_map(profile.values, SEX)) is not None:
            return "person.gender", sex, "Values are sex codes."
        if (groups := value_map(profile.values, COHORT)) is not None:
            return "person.cohort_group", groups, "Values are case/control groups."
    if profile.kind in ("numeric", "categorical") and _AGE.search(profile.term) and profile.numeric_share >= 0.8:
        return "person.age", None, "Header names an age."
    if profile.kind == "date" and _BIRTH.search(profile.term):
        return "person.birth_date", None, "Header names a birth date."
    return None
