"""Suggestions for clinical sheets with one row per patient."""

from __future__ import annotations

import re

import pandas as pd

from . import FieldNote, Suggester, Suggestion
from .candidates import Candidate
from .profile import ColumnProfile, id_column, profile_frame
from .review import ReviewItem, review
from .rules import YES_NO, person_target, value_map

_DIAGNOSIS = re.compile(r"diagno|ziekte|aandoening|condition|disease|tumou?r ?type|histolog", re.I)
FACT_DOMAINS = ["Measurement", "Observation"]
# A diagnosis is pre-filled only above this score: an exact name or synonym, or a very close one.
_AUTO_MAP = 0.85


def _ignore(reason: str) -> tuple[dict, FieldNote, None]:
    return {"target": "ignore"}, FieldNote(0.9, "rules", reason), None


def _best(candidates: list[Candidate]) -> Candidate | None:
    return candidates[0] if candidates else None


def _fact(profile: ColumnProfile, suggester: Suggester, targets: list[str]):
    candidates = suggester.finder.find(profile.term, FACT_DOMAINS, "IMODAR_COLUMN", source=profile.name)
    best = _best(candidates)
    if profile.kind == "numeric":
        mapping = {"target": "measurement", "concept_id": best.concept_id if best else None, "unit": profile.unit}
    else:
        values = value_map(profile.values, YES_NO) or suggester.remembered_values(profile.values)
        mapping = {
            "target": "observation",
            "concept_id": best.concept_id if best else None,
            "value_map": values or None,
        }
    reason = f"Best match: {best.concept_name}." if best else "No matching concept found; pick one."
    note = FieldNote(best.score if best else 0.2, best.source if best else "rules", reason, candidates)
    item = ReviewItem(
        key=profile.name,
        header=profile.name,
        kind=profile.kind,
        unit=profile.unit,
        values=profile.values,
        targets=[t for t in ("measurement", "observation", "ignore") if t in targets],
        candidates=candidates,
        proposal={k: v for k, v in mapping.items() if v is not None},
    )
    return mapping, note, item


def value_note_key(column: str, value: str) -> str:
    """Notes key of one value in a column's concept map."""
    return f"{column}: {value}"


def _diagnoses(
    profile: ColumnProfile, suggester: Suggester, notes: dict[str, FieldNote]
) -> tuple[dict, FieldNote, None] | None:
    """A categorical column whose values are diagnoses becomes condition rows, one concept per value.

    Every value gets a note with its candidates, so values left unmapped still offer them.
    """
    if not _DIAGNOSIS.search(profile.name):
        return None
    concept_map: dict[str, int | None] = {}
    value_notes: dict[str, FieldNote] = {}
    for value in profile.values:
        candidates = suggester.finder.find(value, ["Condition"], "IMODAR_VALUE", k=5)
        best = _best(candidates)
        if best and best.score >= _AUTO_MAP:
            concept_map[value] = best.concept_id
            note = FieldNote(min(best.score, 1.0), best.source, f"Best match: {best.concept_name}.", candidates)
        elif best:
            # Nothing is pre-filled, so confidence 0; the reason carries the closest candidate's real score.
            reason = (
                f"Closest is {best.concept_name} ({best.score:.0%}), below the {_AUTO_MAP:.0%} needed to "
                "map it automatically; pick a candidate or search."
            )
            note = FieldNote(0.0, best.source, reason, candidates)
        else:
            note = FieldNote(0.0, "lexical", "No similar condition found; search or drop it.", candidates)
        value_notes[value_note_key(profile.name, value)] = note
    if not concept_map:
        return None
    notes.update(value_notes)
    reason = f"{len(concept_map)} of {len(profile.values)} values match a condition; map the rest or drop them."
    return {"target": "condition", "concept_map": concept_map}, FieldNote(0.7, "lexical", reason), None


def _first_pass(profile: ColumnProfile, suggester: Suggester, targets: list[str], notes: dict[str, FieldNote]):
    if profile.kind == "empty":
        return _ignore("The column is empty.")
    if (rule := person_target(profile)) is not None:
        target, values, reason = rule
        mapping = {"target": target, "value_map": values} if values else {"target": target}
        return mapping, FieldNote(0.9, "rules", reason), None
    if profile.kind == "id":
        return _ignore("Looks like another identifier.")
    if profile.kind == "date":
        return _ignore("Dates are not imported; they cannot be compared across studies.")
    if profile.kind == "text":
        return _ignore("Free text is not imported.")
    if profile.kind == "categorical" and (diagnoses := _diagnoses(profile, suggester, notes)) is not None:
        return diagnoses
    return _fact(profile, suggester, targets)


def suggest_clinical(frame: pd.DataFrame, suggester: Suggester, targets: list[str]) -> Suggestion:
    profiles = profile_frame(frame)
    patient = id_column(profiles)
    columns: dict[str, dict] = {}
    notes: dict[str, FieldNote] = {}
    items: list[ReviewItem] = []
    for profile in profiles:
        if profile.name == patient:
            continue
        mapping, note, item = _first_pass(profile, suggester, targets, notes)
        columns[profile.name], notes[profile.name] = mapping, note
        if item is not None:
            items.append(item)

    for key, checked in review(suggester.llm, items).items():
        mapping, note = columns[key], notes[key]
        mapping["target"] = checked.target
        if checked.target == "ignore":
            columns[key] = {"target": "ignore"}
        else:
            mapping["concept_id"] = checked.concept_id
            if checked.target == "measurement":
                mapping["unit"] = checked.unit or mapping.get("unit")
                mapping.pop("value_map", None)
            elif checked.value_map:
                mapping["value_map"] = checked.value_map
        chosen = next((c for c in note.alternatives if c.concept_id == checked.concept_id), None)
        notes[key] = FieldNote(
            max(note.confidence, chosen.score) if chosen else 0.5,
            "llm",
            checked.reason or note.reason,
            note.alternatives,
        )
    return Suggestion({"id_column": patient, "columns": columns}, notes)
