"""Suggestions for files that list analytes or proteins, such as Luminex panels."""

from __future__ import annotations

from . import FieldNote, Suggester, Suggestion
from .review import ReviewItem, review


def suggest_analytes(analytes: list[str], suggester: Suggester, field: str = "analyte_map") -> Suggestion:
    mapping: dict[str, int] = {}
    notes: dict[str, FieldNote] = {}
    items: list[ReviewItem] = []
    for analyte in analytes:
        candidates = suggester.finder.find(analyte, ["Measurement"], "IMODAR_ANALYTE")
        if candidates:
            best = candidates[0]
            mapping[analyte] = best.concept_id
            notes[analyte] = FieldNote(best.score, best.source, f"Best match: {best.concept_name}.", candidates)
            items.append(
                ReviewItem(
                    analyte, analyte, "analyte", None, [], ["measurement"], candidates, {"concept_id": best.concept_id}
                )
            )
        else:
            notes[analyte] = FieldNote(0.2, "rules", "No matching concept found; pick one or leave it unmapped.")
    for key, checked in review(suggester.llm, items).items():
        if checked.concept_id is None:
            mapping.pop(key, None)
        else:
            mapping[key] = checked.concept_id
        notes[key] = FieldNote(
            notes[key].confidence, "llm", checked.reason or notes[key].reason, notes[key].alternatives
        )
    return Suggestion({field: mapping}, notes)
