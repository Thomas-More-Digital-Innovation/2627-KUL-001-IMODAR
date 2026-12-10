"""Approved mappings become the memory later suggestions start from (OMOP's source_to_concept_map)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator
from typing import Any

# (source_vocabulary_id, source term, concept id, context)
Term = tuple[str, str, int, str | None]


def _hint(field: Any) -> str | None:
    extra = field.json_schema_extra
    return extra.get("x-widget") if isinstance(extra, dict) else None


def concept_terms(options_model: Any, options: dict) -> Iterator[Term]:
    """Source terms the admin mapped to concepts, found through the importer's widget hints."""
    for name, field in options_model.model_fields.items():
        value = options.get(name)
        if not value:
            continue
        if _hint(field) == "analyte-map":
            for analyte, concept_id in value.items():
                if concept_id is not None:
                    yield "IMODAR_ANALYTE", analyte, concept_id, None
        elif _hint(field) == "column-mapping":
            for column, mapping in value.items():
                if mapping.get("concept_id") is not None and mapping.get("target") in ("measurement", "observation"):
                    yield "IMODAR_COLUMN", column, mapping["concept_id"], mapping["target"]
                for raw, concept_id in (mapping.get("concept_map") or {}).items():
                    if concept_id is not None:
                        yield "IMODAR_VALUE", raw, concept_id, column


def value_memory(manifests: Iterable[dict], options_models: dict[str, Any]) -> dict[str, str]:
    """Raw value -> the normalised value earlier imports used most often."""
    seen: dict[str, Counter] = {}
    for manifest in manifests:
        for entry in manifest.get("files", []):
            model = options_models.get(entry.get("importer"))
            if model is None:
                continue
            for name, field in model.model_fields.items():
                if _hint(field) != "column-mapping":
                    continue
                for mapping in (entry.get("options", {}).get(name) or {}).values():
                    for raw, normalised in (mapping.get("value_map") or {}).items():
                        if normalised:
                            seen.setdefault(raw, Counter())[normalised] += 1
    return {raw: counts.most_common(1)[0][0] for raw, counts in seen.items()}


def concept_references(options_model: Any, options: dict) -> Iterator[tuple[str, str | None, int]]:
    """Every concept id in one file's options, with the setting and column or analyte it belongs to."""
    for name, field in options_model.model_fields.items():
        value = options.get(name)
        if value is None:
            continue
        hint = _hint(field)
        if hint == "concept":
            yield name, None, value
        elif hint == "analyte-map":
            yield from ((name, item, cid) for item, cid in value.items() if cid is not None)
        elif hint == "column-mapping":
            for column, mapping in value.items():
                if mapping.get("concept_id") is not None:
                    yield name, column, mapping["concept_id"]
                yield from (
                    (name, column, cid) for cid in (mapping.get("concept_map") or {}).values() if cid is not None
                )
