"""Admin endpoints that help map a file: importers, concept search and suggested mappings."""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from ..db.session import get_session
from ..ingest import service
from ..ingest.importers import get_importer, importers
from ..ingest.storage import path_of
from ..ingest.suggest import Suggester
from ..ingest.suggest.candidates import CandidateFinder, QdrantCandidates
from ..ingest.values import IngestError
from ..llm import OllamaClient
from .auth import require_admin
from .contracts import (
    Concept,
    ImporterInfo,
    MappingNote,
    SuggestedConcept,
    SuggestionRequest,
    SuggestionResponse,
)
from .runner import to_http
from .studies import load_import, open_warehouse

logger = logging.getLogger(__name__)
router = APIRouter(
    prefix="/api/admin",
    tags=["study imports"],
    dependencies=[Depends(require_admin)],
    responses={401: {"description": "Not authenticated"}, 403: {"description": "Not an administrator"}},
)
Db = Annotated[Session, Depends(get_session)]


@router.get("/importers")
def list_importers() -> list[ImporterInfo]:
    """List the importer plug-ins and the JSON Schema of their options."""
    return [
        ImporterInfo(
            key=importer.key,
            label=importer.label,
            description=importer.description,
            extensions=list(importer.extensions),
            options_schema=importer.Options.model_json_schema(),
            suggests=importer.suggests(),
        )
        for importer in sorted(importers().values(), key=lambda item: item.label)
    ]


@router.get("/concepts", responses={503: {"description": "Warehouse unavailable"}})
def search_concepts(
    q: Annotated[str, Query(max_length=100)] = "",
    ids: Annotated[list[int] | None, Query()] = None,
    domain: Annotated[str | None, Query(max_length=40)] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> list[Concept]:
    """Search the warehouse vocabulary by name, synonym or code, or look concepts up by id."""
    warehouse = open_warehouse()
    if warehouse is None:
        return []
    columns = "concept_id, concept_name, domain_id, vocabulary_id, concept_code"
    if ids:
        frame = warehouse.query_df(f"SELECT {columns} FROM omop.concept WHERE concept_id IN ?", [ids[:200]])
    else:
        pattern = f"%{q.strip()}%"
        frame = warehouse.query_df(
            f"SELECT {columns} FROM omop.concept "
            "WHERE (concept_name ILIKE ? OR concept_code ILIKE ? OR concept_id IN "
            "(SELECT concept_id FROM omop.concept_synonym WHERE concept_synonym_name ILIKE ?)) "
            "AND (? IS NULL OR domain_id = ?) "
            "ORDER BY vocabulary_id = 'IMO_LOCAL' ASC, coalesce(standard_concept, '') = 'S' DESC, "
            "lower(concept_name) = lower(?) DESC, length(concept_name) "
            "LIMIT ?",
            [pattern, pattern, pattern, domain, domain, q.strip(), limit],
        )
    return [Concept.model_validate(row) for row in frame.to_dict("records")]


@router.post("/study-imports/{import_id}/files/{file_id}/suggest")
def suggest_mapping(import_id: int, file_id: int, importer: str, body: SuggestionRequest, db: Db) -> SuggestionResponse:
    """Pre-fill the mapping from earlier imports, concept search and a review by the local model."""
    study_import = load_import(db, import_id)
    found = get_importer(importer)
    if found is None or not found.suggests():
        raise HTTPException(404, "This importer cannot suggest a mapping.")
    warehouse = open_warehouse()
    if warehouse is None:
        raise HTTPException(409, "Load the vocabularies first; the warehouse is empty.")
    try:
        record = service.get_file(study_import, file_id)
        suggester = Suggester(CandidateFinder(warehouse, _vectors()), OllamaClient(), service.remembered_values(db))
        suggestion = found.suggest(path_of(study_import.study_id, record.stored_name), body.options, suggester)
    except IngestError as error:
        raise to_http(error) from None
    except Exception:
        logger.exception("Suggestion failed")
        raise HTTPException(422, f"The file cannot be read as {found.label}.") from None
    return SuggestionResponse(
        options=suggestion.options,
        notes={
            key: MappingNote(
                confidence=min(max(note.confidence, 0.0), 1.0),
                source=note.source,
                reason=note.reason,
                alternatives=[SuggestedConcept(**vars(c)) for c in note.alternatives],
            )
            for key, note in suggestion.notes.items()
        },
    )


def _vectors() -> QdrantCandidates | None:
    try:
        return QdrantCandidates()
    except Exception:  # Name matching still works without Qdrant.
        logger.warning("Qdrant unavailable for mapping suggestions", exc_info=True)
        return None
