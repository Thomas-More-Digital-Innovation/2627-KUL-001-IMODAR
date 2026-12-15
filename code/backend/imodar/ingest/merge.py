"""Adds one study to the warehouse: parse everything in memory first, then write it through ``rewrite``."""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import duckdb
import pandas as pd

from ..engine import open_read_only
from ..schema_docs import TABLES
from .context import ImportContext, LogEntry
from .importers import get_importer
from .manifest import FileEntry, StudyManifest
from .memory import concept_references, concept_terms
from .rewrite import count_persons, has_study, rewrite, run
from .tables import DDL, LOCAL_CONCEPT_BASE, SCHEMAS, SEQUENCES, columns
from .values import IngestError

logger = logging.getLogger(__name__)
EXISTS = "Study {study_id} already exists; delete it first to import it again."


@dataclass(frozen=True)
class SourceFile:
    file_id: int
    name: str
    path: Path


@dataclass
class ParsedStudy:
    manifest: StudyManifest
    context: ImportContext
    files: list[dict] = field(default_factory=list)
    new_concepts: list[dict] = field(default_factory=list)

    @property
    def log(self) -> list[LogEntry]:
        return self.context.log_entries

    @property
    def error_count(self) -> int:
        return sum(1 for entry in self.log if entry.level == "ERROR")

    @property
    def warning_count(self) -> int:
        return sum(1 for entry in self.log if entry.level == "WARN")

    def counts(self) -> dict[str, int]:
        ctx = self.context
        return {
            "omop.person": len(ctx.persons),
            "omop.condition_occurrence": len(ctx.conditions),
            "omop.measurement": len(ctx.measurements),
            "omop.observation": len(ctx.observations),
            "omop.specimen": len(ctx.specimens),
            "genomics.ngs_variant": len(ctx.variants),
            "imaging.radiology_series": len(ctx.radiology_series),
            "omop.concept": len(self.new_concepts),
            "catalog.data_files": len(self.files),
        }


def create_empty(path: Path) -> None:
    """A warehouse with every table but no studies, for new installations and tests."""
    with duckdb.connect(str(path)) as con:
        for schema in SCHEMAS:
            run(con, f"CREATE SCHEMA IF NOT EXISTS {schema}")
        for table, ddl in DDL.items():
            run(con, f"CREATE TABLE {table} ({ddl})")
        run(
            con,
            "INSERT INTO omop.concept VALUES (8507, 'MALE', 'Gender', 'Gender', 'Gender', 'S', 'M'), "
            "(8532, 'FEMALE', 'Gender', 'Gender', 'Gender', 'S', 'F')",
        )
        run(con, "INSERT INTO omop.concept_ancestor VALUES (8507, 8507, 0), (8532, 8532, 0)")
        # COMMENT does not take parameters; the docs are constants from schema_docs.py.
        for table, docs in TABLES.items():
            if table in DDL:
                run(con, f"COMMENT ON TABLE {table} IS $${docs['doc']}$$")
                for column, doc in docs["columns"].items():
                    run(con, f"COMMENT ON COLUMN {table}.{column} IS $${doc}$$")


def _read_vocabulary(con: duckdb.DuckDBPyConnection) -> tuple[set[int], dict[str, int], int]:
    rows = con.execute("SELECT concept_id, concept_code FROM omop.concept").fetchall()
    local = con.execute("SELECT max(concept_id) FROM omop.concept WHERE concept_id > ?", [LOCAL_CONCEPT_BASE])
    return {r[0] for r in rows}, {r[1]: r[0] for r in rows if r[1]}, local.fetchone()[0] or LOCAL_CONCEPT_BASE


def _slug(name: str) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in name.lower()).strip("_")[:60]


def _parse_entry(ctx: ImportContext, entry: FileEntry, source: SourceFile) -> dict | None | Literal[False]:
    """Parse one file mapping; problems become located log errors so every file is still checked."""
    importer = get_importer(entry.importer)
    missing = [
        (option, item, cid)
        for option, item, cid in concept_references(importer.Options, entry.options)
        if (cid < 0 and cid not in ctx.new_concepts) or (cid >= 0 and cid not in ctx.concept_ids)
    ]
    for option, item, cid in missing:
        reason = "is not defined as a new concept" if cid < 0 else "does not exist in the warehouse"
        ctx.log(source.name, f"concept {cid} {reason}", "ERROR", option=option, item=item)
    if missing:
        return False
    try:
        return importer.parse(ctx, source.path, entry.parsed_options())
    except IngestError as error:
        ctx.log(source.name, str(error), "ERROR", option=error.option, item=error.item)
    except Exception as error:  # A plug-in bug or an unreadable file must not take the API down.
        logger.warning("Importer %s failed", entry.importer, exc_info=True)
        ctx.log(source.name, f"could not be read as {importer.label} ({type(error).__name__}).", "ERROR")
    return False


def parse_study(manifest: StudyManifest, files: Mapping[int, SourceFile], warehouse: Path) -> ParsedStudy:
    """Run every importer in memory. Nothing is written, so this doubles as the dry run."""
    if not warehouse.exists():
        raise IngestError("The warehouse does not exist yet.")
    with open_read_only(warehouse) as con:
        known = con.execute("SELECT 1 FROM catalog.studies WHERE study_id = ?", [manifest.study_id]).fetchone()
        if known:
            raise IngestError(EXISTS.format(study_id=manifest.study_id))
        concept_ids, codes, last_local = _read_vocabulary(con)
        existing_persons = {r[0] for r in con.execute("SELECT person_id FROM omop.person").fetchall()}

    ctx = ImportContext(manifest.study_id, concept_ids, codes)
    parsed = ParsedStudy(manifest, ctx)
    for offset, concept in enumerate(manifest.new_concepts, 1):
        if _slug(concept.name) in codes:
            raise IngestError(f"A concept with code '{_slug(concept.name)}' already exists; pick it instead.")
        ctx.new_concepts[concept.placeholder_id] = last_local + offset
        codes[_slug(concept.name)] = last_local + offset
    for concept in manifest.new_concepts:
        parent = ctx.concept(concept.parent_id) if concept.parent_id is not None else None
        parsed.new_concepts.append(
            dict(
                concept_id=ctx.new_concepts[concept.placeholder_id],
                concept_name=concept.name,
                domain_id=concept.domain,
                vocabulary_id="IMO_LOCAL",
                concept_class_id=concept.concept_class,
                standard_concept="S",
                concept_code=_slug(concept.name),
                parent=parent,
                synonyms=[s for s in dict.fromkeys(concept.synonyms) if s.strip()],
            )
        )

    for index, entry in enumerate(manifest.files):
        ctx.current_entry = index
        source = files.get(entry.file_id)
        if source is None:
            ctx.log("", "This mapping refers to a file that was not uploaded.", "ERROR")
            continue
        details = _parse_entry(ctx, entry, source)
        if details is False:
            continue
        options = entry.options
        parsed.files.append(
            dict(
                study_id=manifest.study_id,
                file_name=source.name,
                parser=entry.importer,
                asset_type=options.get("asset_type", "tabular"),
                size_bytes=source.path.stat().st_size,
                details=json.dumps(details) if details else None,
                note=options.get("note"),
                relative_path=f"{manifest.study_id}/{source.name}",
            )
        )
    ctx.current_entry = None

    clashes = existing_persons & ctx.persons.keys()
    if clashes:
        raise IngestError(f"{len(clashes)} patient IDs already belong to another study.")
    return parsed


def _insert(con: duckdb.DuckDBPyConnection, table: str, rows: list[dict]) -> None:
    if not rows:
        return
    cols = columns(table)
    frame = pd.DataFrame(rows).reindex(columns=cols)
    con.register("incoming", frame)
    try:
        run(con, f"INSERT INTO {table} ({', '.join(cols)}) SELECT {', '.join(cols)} FROM incoming")
    finally:
        con.unregister("incoming")


def _number(con: duckdb.DuckDBPyConnection, table: str, rows: list[dict]) -> list[dict]:
    key = SEQUENCES[table]
    start = con.execute(f"SELECT coalesce(max({key}), 0) FROM {table}").fetchall()[0][0]
    return [{**row, key: start + i} for i, row in enumerate(rows, 1)]


def write_study(parsed: ParsedStudy, warehouse: Path, commit: Callable[[str], None] | None = None) -> None:
    """Add the parsed study to a copy of the warehouse, verify it, and swap it in; ``commit`` as in ``rewrite``."""
    if parsed.error_count:
        first = next(entry for entry in parsed.log if entry.level == "ERROR")
        where = " › ".join(part for part in (first.file_name, first.item) if part)
        more = f" (and {parsed.error_count - 1} more)" if parsed.error_count > 1 else ""
        raise IngestError(
            f"The import has errors, first: {where}: {first.text}{more}. Run the dry run to see them all."
        )
    study_id = parsed.manifest.study_id

    def change(con: duckdb.DuckDBPyConnection) -> None:
        if has_study(con, study_id):
            raise IngestError(EXISTS.format(study_id=study_id))
        _write_rows(con, parsed)

    rewrite(warehouse, change, lambda path: count_persons(path, study_id) == len(parsed.context.persons), commit)


def _write_rows(con: duckdb.DuckDBPyConnection, parsed: ParsedStudy) -> None:
    ctx, manifest = parsed.context, parsed.manifest
    concepts = [{k: v for k, v in c.items() if k not in ("parent", "synonyms")} for c in parsed.new_concepts]
    _insert(con, "omop.concept", concepts)
    synonyms = [
        dict(concept_id=c["concept_id"], concept_synonym_name=s) for c in parsed.new_concepts for s in c["synonyms"]
    ]
    _insert(con, "omop.concept_synonym", synonyms + ctx.synonyms)
    for concept in parsed.new_concepts:
        run(con, "INSERT INTO omop.concept_ancestor VALUES (?, ?, 0)", [concept["concept_id"]] * 2)
        if concept["parent"] is not None:
            run(
                con,
                "INSERT INTO omop.concept_ancestor SELECT ancestor_concept_id, ?, min_levels_of_separation + 1 "
                "FROM omop.concept_ancestor WHERE descendant_concept_id = ?",
                [concept["concept_id"], concept["parent"]],
            )

    _insert(con, "omop.person", list(ctx.persons.values()))
    for table, rows in (
        ("omop.condition_occurrence", ctx.conditions),
        ("omop.measurement", ctx.measurements),
        ("omop.observation", ctx.observations),
        ("omop.specimen", list(ctx.specimens.values())),
    ):
        _insert(con, table, _number(con, table, rows))
    _insert(con, "genomics.ngs_variant", ctx.variants)
    _insert(con, "imaging.radiology_series", ctx.radiology_series)

    groups = Counter(person["cohort_group"] for person in ctx.persons.values())
    _insert(
        con,
        "catalog.studies",
        [
            dict(
                study_id=manifest.study_id,
                study_name=manifest.study_name,
                target_condition=manifest.target_condition,
                protocol_type=manifest.protocol_type,
                modalities=", ".join(manifest.modalities),
                description=manifest.description,
                n_participants=len(ctx.persons),
                n_cases=groups["case"] or None,
                n_controls=groups["control"] or None,
                has_data=bool(ctx.persons or parsed.files),
                folder=manifest.study_id,
            )
        ],
    )
    _insert(con, "catalog.data_files", parsed.files)
    log = [dict(study_id=manifest.study_id, file_name=e.file_name, level=e.level, message=e.text) for e in parsed.log]
    _insert(con, "catalog.ingest_log", log)
    _remember(con, parsed)


def _remember(con: duckdb.DuckDBPyConnection, parsed: ParsedStudy) -> None:
    """Record the approved term-to-concept mappings so later imports are suggested the same."""
    rows = []
    for entry in parsed.manifest.files:
        for kind, term, concept_id, context in concept_terms(get_importer(entry.importer).Options, entry.options):
            rows.append(
                dict(
                    source_code=term,
                    source_vocabulary_id=kind,
                    source_code_description=context,
                    target_concept_id=parsed.context.concept(concept_id),
                    study_id=parsed.manifest.study_id,
                )
            )
    _insert(con, "omop.source_to_concept_map", rows)
    run(
        con,
        "UPDATE omop.source_to_concept_map m SET target_vocabulary_id = c.vocabulary_id FROM omop.concept c "
        "WHERE m.target_concept_id = c.concept_id AND m.target_vocabulary_id IS NULL",
    )
