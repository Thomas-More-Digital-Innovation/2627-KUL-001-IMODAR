"""Adds one study to the warehouse: parse into memory, write a copy, verify it, swap it in atomically.

This is the only code that writes the warehouse. Queries keep using their own read-only connection;
after a swap they keep reading the old file until the API reopens it.
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
from collections import Counter
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import duckdb
import pandas as pd

from ..schema_docs import TABLES
from .context import ImportContext, LogEntry
from .importers import get_importer
from .manifest import StudyManifest
from .tables import COVERAGE_SQL, DDL, LOCAL_CONCEPT_BASE, SCHEMAS, SEQUENCES, columns
from .values import IngestError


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
            _run(con, f"CREATE SCHEMA IF NOT EXISTS {schema}")
        for table, ddl in DDL.items():
            _run(con, f"CREATE TABLE {table} ({ddl})")
        _run(
            con,
            "INSERT INTO omop.concept VALUES (8507, 'MALE', 'Gender', 'Gender', 'Gender', 'S', 'M'), "
            "(8532, 'FEMALE', 'Gender', 'Gender', 'Gender', 'S', 'F')",
        )
        _run(con, "INSERT INTO omop.concept_ancestor VALUES (8507, 8507, 0), (8532, 8532, 0)")
        # COMMENT does not take parameters; the docs are constants from schema_docs.py.
        for table, docs in TABLES.items():
            if table in DDL:
                _run(con, f"COMMENT ON TABLE {table} IS $${docs['doc']}$$")
                for column, doc in docs["columns"].items():
                    _run(con, f"COMMENT ON COLUMN {table}.{column} IS $${doc}$$")


def _read_vocabulary(con: duckdb.DuckDBPyConnection) -> tuple[set[int], dict[str, int], int]:
    rows = con.execute("SELECT concept_id, concept_code FROM omop.concept").fetchall()
    local = con.execute("SELECT max(concept_id) FROM omop.concept WHERE concept_id > ?", [LOCAL_CONCEPT_BASE])
    return {r[0] for r in rows}, {r[1]: r[0] for r in rows if r[1]}, local.fetchone()[0] or LOCAL_CONCEPT_BASE


def _slug(name: str) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in name.lower()).strip("_")[:60]


def parse_study(manifest: StudyManifest, files: Mapping[int, SourceFile], warehouse: Path) -> ParsedStudy:
    """Run every importer in memory. Nothing is written, so this doubles as the dry run."""
    if not warehouse.exists():
        raise IngestError("The warehouse does not exist yet.")
    with duckdb.connect(str(warehouse), read_only=True) as con:
        known = con.execute("SELECT 1 FROM catalog.studies WHERE study_id = ?", [manifest.study_id]).fetchone()
        if known:
            raise IngestError(f"Study {manifest.study_id} already exists; studies are never replaced.")
        concept_ids, codes, last_local = _read_vocabulary(con)
        existing_persons = {r[0] for r in con.execute("SELECT person_id FROM omop.person").fetchall()}

    ctx = ImportContext(manifest.study_id, concept_ids, codes, manifest.free_form_patient_ids)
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

    for entry in manifest.files:
        source = files.get(entry.file_id)
        if source is None:
            raise IngestError(f"File {entry.file_id} is mapped but was not uploaded.")
        importer = get_importer(entry.importer)
        try:
            details = importer.parse(ctx, source.path, entry.parsed_options())
        except IngestError:
            raise
        except Exception as error:  # A plug-in bug or an unreadable file must not take the API down.
            raise IngestError(
                f"{source.name}: could not be read as {importer.label} ({type(error).__name__})."
            ) from error
        options = entry.options
        parsed.files.append(
            dict(
                study_id=manifest.study_id,
                file_name=source.name,
                parser=importer.key,
                asset_type=options.get("asset_type", "tabular"),
                size_bytes=source.path.stat().st_size,
                details=json.dumps(details) if details else None,
                note=options.get("note"),
                relative_path=f"{manifest.study_id}/{source.name}",
            )
        )

    clashes = existing_persons & ctx.persons.keys()
    if clashes:
        raise IngestError(f"{len(clashes)} patient IDs already belong to another study.")
    return parsed


@contextmanager
def _write_lock(warehouse: Path) -> Iterator[None]:
    with open(warehouse.with_suffix(".lock"), "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _run(con: duckdb.DuckDBPyConnection, sql: str, params: list | None = None) -> None:
    """Execute and drain: DuckDB refuses new work while a statement's result is still pending."""
    con.execute(sql, params or []).fetchall()


def _insert(con: duckdb.DuckDBPyConnection, table: str, rows: list[dict]) -> None:
    if not rows:
        return
    cols = columns(table)
    frame = pd.DataFrame(rows).reindex(columns=cols)
    con.register("incoming", frame)
    try:
        _run(con, f"INSERT INTO {table} ({', '.join(cols)}) SELECT {', '.join(cols)} FROM incoming")
    finally:
        con.unregister("incoming")


def _number(con: duckdb.DuckDBPyConnection, table: str, rows: list[dict]) -> list[dict]:
    key = SEQUENCES[table]
    start = con.execute(f"SELECT coalesce(max({key}), 0) FROM {table}").fetchall()[0][0]
    return [{**row, key: start + i} for i, row in enumerate(rows, 1)]


def write_study(parsed: ParsedStudy, warehouse: Path) -> None:
    """Write a copy with the new study, verify it, and atomically replace the warehouse."""
    if parsed.error_count:
        raise IngestError("The import has errors; fix the mapping and run the dry run again.")
    ctx, manifest = parsed.context, parsed.manifest
    temporary = warehouse.with_name(warehouse.name + ".tmp")
    with _write_lock(warehouse):
        shutil.copyfile(warehouse, temporary)
        try:
            with duckdb.connect(str(temporary)) as con:
                _run(con, "BEGIN")
                if con.execute("SELECT 1 FROM catalog.studies WHERE study_id = ?", [manifest.study_id]).fetchall():
                    raise IngestError(f"Study {manifest.study_id} already exists; studies are never replaced.")
                _write_rows(con, parsed)
                _run(con, "COMMIT")
                _run(con, "CHECKPOINT")
            _verify(temporary, manifest.study_id, len(ctx.persons))
            os.replace(temporary, warehouse)
            directory = os.open(warehouse.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)


def _write_rows(con: duckdb.DuckDBPyConnection, parsed: ParsedStudy) -> None:
    ctx, manifest = parsed.context, parsed.manifest
    concepts = [{k: v for k, v in c.items() if k not in ("parent", "synonyms")} for c in parsed.new_concepts]
    _insert(con, "omop.concept", concepts)
    synonyms = [
        dict(concept_id=c["concept_id"], concept_synonym_name=s) for c in parsed.new_concepts for s in c["synonyms"]
    ]
    _insert(con, "omop.concept_synonym", synonyms + ctx.synonyms)
    for concept in parsed.new_concepts:
        _run(con, "INSERT INTO omop.concept_ancestor VALUES (?, ?, 0)", [concept["concept_id"]] * 2)
        if concept["parent"] is not None:
            _run(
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
    _run(con, "DELETE FROM catalog.concept_coverage")
    _run(con, COVERAGE_SQL)


def _verify(path: Path, study_id: str, persons: int) -> None:
    with duckdb.connect(str(path), read_only=True) as con:
        found = con.execute("SELECT count(*) FROM omop.person WHERE study_id = ?", [study_id]).fetchone()[0]
    if found != persons:
        raise IngestError("The new warehouse failed verification; nothing was changed.")
