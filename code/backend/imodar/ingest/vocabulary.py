"""Loads an OHDSI Athena vocabulary download into the warehouse.

Athena ships tab-separated CSVs without quoting. Only this trusted writer reads files; the query
engine keeps external access disabled.
"""

from __future__ import annotations

import tempfile
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

import duckdb

from ..engine import open_read_only
from .remap import remap_concepts
from .rewrite import rewrite, run
from .values import IngestError

REQUIRED = "CONCEPT.csv"
OPTIONAL = ("CONCEPT_SYNONYM.csv", "CONCEPT_ANCESTOR.csv", "CONCEPT_RELATIONSHIP.csv", "VOCABULARY.csv")


@dataclass
class VocabularyReport:
    vocabularies: dict[str, str | None] = field(default_factory=dict)  # vocabulary_id -> version
    concepts: int = 0
    synonyms: int = 0
    ancestors: int = 0
    relationships: int = 0
    remapped: dict[int, int] = field(default_factory=dict)  # old concept_id -> new concept_id

    def summary(self) -> dict:
        return {
            "vocabularies": self.vocabularies,
            "concepts": self.concepts,
            "synonyms": self.synonyms,
            "ancestors": self.ancestors,
            "relationships": self.relationships,
            "remapped": len(self.remapped),
        }


def _extract(archive: Path, target: Path) -> dict[str, Path]:
    """Extract only the known CSVs by base name; nothing else in the archive is touched."""
    wanted = {REQUIRED, *OPTIONAL}
    found: dict[str, Path] = {}
    try:
        with zipfile.ZipFile(archive) as zipped:
            for member in zipped.infolist():
                name = PurePosixPath(member.filename).name
                if name in wanted and not member.is_dir() and name not in found:
                    destination = target / name
                    with zipped.open(member) as source, destination.open("wb") as out:
                        while chunk := source.read(1024 * 1024):
                            out.write(chunk)
                    found[name] = destination
    except zipfile.BadZipFile as error:
        raise IngestError("The upload is not a valid zip file.") from error
    if REQUIRED not in found:
        raise IngestError("The zip has no CONCEPT.csv; upload the download from athena.ohdsi.org unchanged.")
    return found


def _csv(path: Path) -> str:
    # The path comes from our own temporary directory; DuckDB cannot bind table function arguments.
    escaped = str(path).replace("'", "''")
    return f"read_csv('{escaped}', delim='\\t', quote='', escape='', header=true, all_varchar=true)"


def _stage(con: duckdb.DuckDBPyConnection, files: dict[str, Path]) -> None:
    run(
        con,
        "CREATE TEMP TABLE incoming_concept AS SELECT CAST(concept_id AS BIGINT) AS concept_id, concept_name, "
        "domain_id, vocabulary_id, concept_class_id, nullif(standard_concept, '') AS standard_concept, concept_code "
        f"FROM {_csv(files[REQUIRED])} WHERE coalesce(invalid_reason, '') = ''",
    )
    if "CONCEPT_SYNONYM.csv" in files:
        run(
            con,
            "CREATE TEMP TABLE incoming_synonym AS SELECT DISTINCT CAST(concept_id AS BIGINT) AS concept_id, "
            f"concept_synonym_name FROM {_csv(files['CONCEPT_SYNONYM.csv'])} "
            "WHERE CAST(concept_id AS BIGINT) IN (SELECT concept_id FROM incoming_concept)",
        )
    if "CONCEPT_ANCESTOR.csv" in files:
        run(
            con,
            "CREATE TEMP TABLE incoming_ancestor AS SELECT CAST(ancestor_concept_id AS BIGINT) AS ancestor_concept_id, "
            "CAST(descendant_concept_id AS BIGINT) AS descendant_concept_id, "
            "CAST(min_levels_of_separation AS INTEGER) AS min_levels_of_separation "
            f"FROM {_csv(files['CONCEPT_ANCESTOR.csv'])}",
        )
    if "CONCEPT_RELATIONSHIP.csv" in files:
        run(
            con,
            "CREATE TEMP TABLE incoming_relationship AS SELECT CAST(concept_id_1 AS BIGINT) AS concept_id_1, "
            "CAST(concept_id_2 AS BIGINT) AS concept_id_2, relationship_id "
            f"FROM {_csv(files['CONCEPT_RELATIONSHIP.csv'])} "
            "WHERE relationship_id = 'Maps to' AND coalesce(invalid_reason, '') = ''",
        )
    if "VOCABULARY.csv" in files:
        run(
            con,
            "CREATE TEMP TABLE incoming_vocabulary AS SELECT vocabulary_id, vocabulary_name, vocabulary_version "
            f"FROM {_csv(files['VOCABULARY.csv'])} "
            "WHERE vocabulary_id IN (SELECT DISTINCT vocabulary_id FROM incoming_concept)",
        )


def _staged(con: duckdb.DuckDBPyConnection, name: str) -> bool:
    return bool(
        con.execute("SELECT count(*) FROM duckdb_tables() WHERE table_name = ? AND temporary", [name]).fetchall()[0][0]
    )


def _replace(con: duckdb.DuckDBPyConnection, table: str, key: str, incoming: str, report_field: str, report) -> None:
    if not _staged(con, incoming):
        return
    run(con, f"DELETE FROM {table} WHERE {key} IN (SELECT concept_id FROM incoming_concept)")
    run(con, f"INSERT INTO {table} SELECT * FROM {incoming}")
    setattr(report, report_field, con.execute(f"SELECT count(*) FROM {incoming}").fetchall()[0][0])


def load_vocabularies(
    archive: Path, warehouse: Path, commit: Callable[[VocabularyReport, str], None] | None = None
) -> VocabularyReport:
    """Upsert the Athena concepts; earlier PoC concepts that clash are merged or renumbered first.

    ``commit`` receives the report, including renumbered concepts, with the staged version (see ``rewrite``).
    """
    report = VocabularyReport()
    with tempfile.TemporaryDirectory(dir=warehouse.parent, prefix=".athena-") as scratch:
        files = _extract(archive, Path(scratch))

        def change(con: duckdb.DuckDBPyConnection) -> None:
            _stage(con, files)
            report.remapped = remap_concepts(con)
            run(con, "DELETE FROM omop.concept WHERE concept_id IN (SELECT concept_id FROM incoming_concept)")
            run(con, "INSERT INTO omop.concept SELECT * FROM incoming_concept")
            report.concepts = con.execute("SELECT count(*) FROM incoming_concept").fetchall()[0][0]
            if _staged(con, "incoming_synonym"):
                # Added, never replaced: merged PoC concepts bring Dutch synonyms Athena does not have.
                run(
                    con,
                    "INSERT INTO omop.concept_synonym SELECT * FROM incoming_synonym "
                    "EXCEPT SELECT * FROM omop.concept_synonym",
                )
                report.synonyms = con.execute("SELECT count(*) FROM incoming_synonym").fetchall()[0][0]
            _replace(con, "omop.concept_ancestor", "descendant_concept_id", "incoming_ancestor", "ancestors", report)
            _replace(con, "omop.concept_relationship", "concept_id_1", "incoming_relationship", "relationships", report)
            if _staged(con, "incoming_vocabulary"):
                run(
                    con,
                    "DELETE FROM omop.vocabulary WHERE vocabulary_id IN (SELECT vocabulary_id FROM incoming_vocabulary)",
                )
                run(con, "INSERT INTO omop.vocabulary SELECT * FROM incoming_vocabulary")
                report.vocabularies = dict(
                    con.execute("SELECT vocabulary_id, vocabulary_version FROM incoming_vocabulary").fetchall()
                )

        rewrite(
            warehouse,
            change,
            lambda path: _verify(path, report.concepts),
            None if commit is None else lambda version: commit(report, version),
        )
    return report


def _verify(path: Path, expected: int) -> bool:
    with open_read_only(path) as con:
        return con.execute("SELECT count(*) FROM omop.concept").fetchall()[0][0] >= expected
