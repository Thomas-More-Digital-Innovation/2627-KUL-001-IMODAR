"""Moves earlier concepts out of the way of standard vocabulary ids.

The PoC numbered NCIt, MONDO and OncoTree concepts itself, in ranges that real OMOP ids also use.
Before Athena concepts are loaded, each earlier concept is merged onto the Athena concept with the
same vocabulary and code, or renumbered into the site-local range when its id is taken by another one.
"""

from __future__ import annotations

from typing import Any

import duckdb

from .rewrite import run
from .tables import LOCAL_CONCEPT_BASE

# Every column that holds a concept id, outside the vocabulary tables themselves.
CONCEPT_COLUMNS = (
    ("omop.condition_occurrence", "condition_concept_id"),
    ("omop.measurement", "measurement_concept_id"),
    ("omop.observation", "observation_concept_id"),
    ("omop.person", "gender_concept_id"),
    ("omop.source_to_concept_map", "target_concept_id"),
    ("omop.concept_synonym", "concept_id"),
    ("omop.concept_relationship", "concept_id_1"),
    ("omop.concept_relationship", "concept_id_2"),
    ("omop.concept_ancestor", "ancestor_concept_id"),
    ("omop.concept_ancestor", "descendant_concept_id"),
)


def remap_concepts(con: duckdb.DuckDBPyConnection) -> dict[int, int]:
    """Needs ``incoming_concept``; returns old id -> new id for everything that moved."""
    run(
        con,
        "CREATE TEMP TABLE concept_remap AS SELECT e.concept_id AS old_id, i.concept_id AS new_id "
        "FROM omop.concept e JOIN incoming_concept i USING (vocabulary_id, concept_code) "
        "WHERE e.concept_id <> i.concept_id",
    )
    base = con.execute(
        "SELECT greatest(coalesce(max(concept_id), 0), ?) FROM omop.concept WHERE concept_id > ?",
        [LOCAL_CONCEPT_BASE, LOCAL_CONCEPT_BASE],
    ).fetchall()[0][0]
    run(
        con,
        "INSERT INTO concept_remap SELECT e.concept_id, ? + row_number() OVER (ORDER BY e.concept_id) "
        "FROM omop.concept e JOIN incoming_concept i USING (concept_id) "
        "WHERE (e.vocabulary_id, e.concept_code) IS DISTINCT FROM (i.vocabulary_id, i.concept_code) "
        "AND e.concept_id NOT IN (SELECT old_id FROM concept_remap)",
        [base],
    )
    moved = dict(con.execute("SELECT old_id, new_id FROM concept_remap").fetchall())
    if not moved:
        return moved

    for table, column in CONCEPT_COLUMNS:
        run(
            con,
            f"UPDATE {table} SET {column} = r.new_id FROM concept_remap r WHERE {table}.{column} = r.old_id",
        )
    # Merged concepts are replaced by the incoming row; renumbered ones keep their own row under a new id.
    run(
        con,
        "DELETE FROM omop.concept WHERE concept_id IN (SELECT old_id FROM concept_remap WHERE new_id <= ?)",
        [LOCAL_CONCEPT_BASE],
    )
    run(
        con,
        "UPDATE omop.concept SET concept_id = r.new_id FROM concept_remap r "
        "WHERE omop.concept.concept_id = r.old_id AND r.new_id > ?",
        [LOCAL_CONCEPT_BASE],
    )
    # Merging can make two hierarchy rows identical; keep the shortest path.
    run(
        con,
        "CREATE TEMP TABLE ancestor_dedup AS SELECT ancestor_concept_id, descendant_concept_id, "
        "min(min_levels_of_separation) AS min_levels_of_separation FROM omop.concept_ancestor GROUP BY ALL",
    )
    run(con, "DELETE FROM omop.concept_ancestor")
    run(con, "INSERT INTO omop.concept_ancestor SELECT * FROM ancestor_dedup")
    run(con, "CREATE TEMP TABLE synonym_dedup AS SELECT DISTINCT * FROM omop.concept_synonym")
    run(con, "DELETE FROM omop.concept_synonym")
    run(con, "INSERT INTO omop.concept_synonym SELECT * FROM synonym_dedup")
    return moved


def remap_options(options_model: Any, options: dict, moved: dict[int, int | None]) -> dict:
    """Rewrite the concept ids in one file's saved options, found through the importer's widget hints.

    A concept moved to ``None`` was removed: its mapping is cleared so the admin maps it again.
    """
    remapped = dict(options)
    for name, field in options_model.model_fields.items():
        hint = (field.json_schema_extra or {}).get("x-widget") if isinstance(field.json_schema_extra, dict) else None
        value = remapped.get(name)
        if value is None:
            continue
        if hint == "concept":
            remapped[name] = moved.get(value, value)
        elif hint == "analyte-map":
            remapped[name] = {
                key: moved.get(cid, cid) for key, cid in value.items() if cid is None or moved.get(cid, cid) is not None
            }
        elif hint == "column-mapping":
            remapped[name] = {column: _remap_mapping(mapping, moved) for column, mapping in value.items()}
    return remapped


def _remap_mapping(mapping: dict, moved: dict[int, int | None]) -> dict:
    result = dict(mapping)
    if result.get("concept_id") is not None:
        result["concept_id"] = moved.get(result["concept_id"], result["concept_id"])
    if result.get("concept_map"):
        # null already means "drop this value", so a removed concept's entry goes instead of becoming null.
        result["concept_map"] = {
            k: moved.get(v, v) if v is not None else None
            for k, v in result["concept_map"].items()
            if v is None or moved.get(v, v) is not None
        }
    return result
