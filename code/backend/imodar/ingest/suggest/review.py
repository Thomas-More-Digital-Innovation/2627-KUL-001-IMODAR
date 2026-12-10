"""The local model reviews rule- and search-based suggestions and may pick better ones.

It only chooses: concept ids are restricted to each item's candidates by the output schema, value maps
may only use values found in the file, and the admin reviews every suggestion before it is saved.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from ...llm import OllamaClient
from .candidates import Candidate

logger = logging.getLogger(__name__)

SYSTEM = (
    "You map the columns of a clinical study spreadsheet onto the OMOP common data model. "
    "Headers and values are often Dutch. For every item, check the proposed target and concept and "
    "improve them when a better choice exists. Choose concept_id only from that item's candidates, "
    "or null when none fits; never invent ids. For categorical values, give a value_map from each raw "
    "value to a short English normalised value (for example 'Ja' to 'Yes', 'Vrouw' to 'F' for sex). "
    "Use the units given, or derive a UCUM unit from the header. Keep the reason to one short sentence."
)


@dataclass
class ReviewItem:
    key: str
    header: str
    kind: str
    unit: str | None
    values: list[str]
    targets: list[str]
    candidates: list[Candidate]
    proposal: dict[str, Any] = field(default_factory=dict)


@dataclass
class Review:
    target: str
    concept_id: int | None
    unit: str | None
    value_map: dict[str, str | None]
    reason: str


def _schema(items: list[ReviewItem]) -> dict:
    properties = {}
    for index, item in enumerate(items):
        properties[f"c{index}"] = {
            "type": "object",
            "properties": {
                "target": {"type": "string", "enum": item.targets},
                "concept_id": {"enum": [c.concept_id for c in item.candidates] + [None]},
                "unit": {"type": ["string", "null"]},
                "value_map": {"type": "object", "additionalProperties": {"type": ["string", "null"]}},
                "reason": {"type": "string"},
            },
            "required": ["target", "concept_id", "unit", "value_map", "reason"],
        }
    return {"type": "object", "properties": properties, "required": list(properties)}


def _describe(items: list[ReviewItem]) -> str:
    return json.dumps(
        {
            f"c{index}": {
                "header": item.header,
                "kind": item.kind,
                "unit_from_header": item.unit,
                "values": item.values,
                "proposal": item.proposal,
                "candidates": [
                    {
                        "concept_id": c.concept_id,
                        "name": c.concept_name,
                        "vocabulary": c.vocabulary_id,
                        "domain": c.domain_id,
                    }
                    for c in item.candidates
                ],
            }
            for index, item in enumerate(items)
        },
        ensure_ascii=False,
    )


def review(llm: OllamaClient | None, items: list[ReviewItem]) -> dict[str, Review]:
    """Model reviews keyed by item key; empty when the model is unavailable or answers out of bounds."""
    if llm is None or not items:
        return {}
    try:
        answer = llm.chat_json(
            [{"role": "system", "content": SYSTEM}, {"role": "user", "content": _describe(items)}],
            json_schema=_schema(items),
            think=False,
        )
    except RuntimeError:
        logger.warning("Mapping review by the model failed; keeping the search results", exc_info=True)
        return {}
    reviews: dict[str, Review] = {}
    for index, item in enumerate(items):
        raw = answer.get(f"c{index}")
        if isinstance(raw, dict):
            checked = _check(item, raw)
            if checked is not None:
                reviews[item.key] = checked
    return reviews


def _check(item: ReviewItem, raw: dict) -> Review | None:
    """Discard anything outside what the model was offered; the schema is not trusted on its own."""
    target = raw.get("target")
    concept_id = raw.get("concept_id")
    if target not in item.targets:
        return None
    if concept_id is not None and concept_id not in {c.concept_id for c in item.candidates}:
        return None
    value_map = raw.get("value_map") if isinstance(raw.get("value_map"), dict) else {}
    allowed = set(item.values)
    cleaned = {
        key: (str(value)[:100] if value is not None else None) for key, value in value_map.items() if key in allowed
    }
    unit = raw.get("unit")
    return Review(
        target=target,
        concept_id=concept_id,
        unit=str(unit)[:40] if isinstance(unit, str) and unit.strip() else None,
        value_map=cleaned,
        reason=str(raw.get("reason") or "")[:300],
    )
