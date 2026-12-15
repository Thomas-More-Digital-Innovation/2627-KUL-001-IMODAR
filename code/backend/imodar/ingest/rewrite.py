"""Every change to the warehouse goes through ``rewrite``: change a new version, verify it, swap it in atomically.

Queries keep their own read-only connection; after a swap they keep reading the old file until the API
reopens it.
"""

from __future__ import annotations

import fcntl
import logging
import os
import shutil
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import duckdb

from ..engine import open_read_only
from .tables import COVERAGE_SQL, DDL, SCHEMAS, columns
from .values import IngestError

STUDY_TABLES = [table for table in DDL if "study_id" in columns(table)]
logger = logging.getLogger(__name__)


class Unsettled(Exception):
    """Postgres and the published warehouse may disagree; only startup recovery can tell, so stop serving."""


def run(con: duckdb.DuckDBPyConnection, sql: str, params: list | None = None) -> None:
    """Execute and drain: DuckDB refuses new work while a statement's result is still pending."""
    con.execute(sql, params or []).fetchall()


@contextmanager
def _write_lock(warehouse: Path) -> Iterator[None]:
    with open(warehouse.with_suffix(".lock"), "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def count_persons(path: Path, study_id: str) -> int:
    with open_read_only(path) as con:
        return con.execute("SELECT count(*) FROM omop.person WHERE study_id = ?", [study_id]).fetchall()[0][0]


def ensure_tables(con: duckdb.DuckDBPyConnection) -> None:
    """Warehouses built before a table was introduced get it on their next change."""
    for schema in SCHEMAS:
        run(con, f"CREATE SCHEMA IF NOT EXISTS {schema}")
    for table, ddl in DDL.items():
        run(con, f"CREATE TABLE IF NOT EXISTS {table} ({ddl})")


def has_study(con: duckdb.DuckDBPyConnection, study_id: str) -> bool:
    return bool(con.execute("SELECT 1 FROM catalog.studies WHERE study_id = ?", [study_id]).fetchall())


def _versions(warehouse: Path) -> list[Path]:
    return list(warehouse.parent.glob(f"{warehouse.stem}.*{warehouse.suffix}"))


def prune(warehouse: Path) -> None:
    """Delete versions other than the live one; open handles keep reading them until they close."""
    live = warehouse.resolve()
    for version in _versions(warehouse):
        if version.resolve() != live:
            version.unlink(missing_ok=True)
            version.with_name(version.name + ".wal").unlink(missing_ok=True)


def point_to(warehouse: Path, version: Path) -> None:
    """Atomically publish a staged version and persist the directory entry."""
    link = warehouse.with_name(warehouse.name + ".link")
    link.unlink(missing_ok=True)
    os.symlink(version.name, link)  # Relative, so the volume can be mounted anywhere.
    os.replace(link, warehouse)
    directory = os.open(warehouse.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _stage(
    warehouse: Path, change: Callable[[duckdb.DuckDBPyConnection], None], verify: Callable[[Path], bool]
) -> Path:
    version = warehouse.with_name(f"{warehouse.stem}.{time.time_ns()}{warehouse.suffix}")
    shutil.copyfile(warehouse.resolve(), version)
    try:
        with duckdb.connect(str(version)) as con:
            run(con, "BEGIN")
            ensure_tables(con)
            change(con)
            run(con, "DELETE FROM catalog.concept_coverage")
            run(con, COVERAGE_SQL)
            run(con, "COMMIT")
            run(con, "CHECKPOINT")
        if not verify(version):
            raise IngestError("The new warehouse failed verification; nothing was changed.")
    except BaseException:
        version.unlink(missing_ok=True)
        raise
    # The durable Postgres marker must never outlive the file it names after power loss.
    with version.open("rb") as handle:
        os.fsync(handle.fileno())
    directory = os.open(version.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    return version


def rewrite(
    warehouse: Path,
    change: Callable[[duckdb.DuckDBPyConnection], None],
    verify: Callable[[Path], bool],
    commit: Callable[[str], None] | None = None,
) -> None:
    """Apply ``change`` in one transaction on a new version; make it live only if ``verify`` accepts it.

    ``warehouse`` becomes a symlink to the newest version. Each version has its own path, which is
    what lets readers reopen the new data (DuckDB caches instances per path).

    ``commit`` receives the staged version's file name before anything is published; the API uses it
    to commit the matching access rules together with that name in Postgres, which makes Postgres the
    record of the live version. Once it returns, the change is decided: a failure to publish raises
    ``Unsettled`` instead of undoing it. Without ``commit`` (offline tools, tests) the version is
    published directly.
    """
    with _write_lock(warehouse):
        version = _stage(warehouse, change, verify)
        if commit is not None:
            # Keep the stage on every failure: an interrupted callback may already have committed.
            # Startup recovery alone decides which file the durable rules belong to.
            commit(version.name)
        try:
            point_to(warehouse, version)
        except Exception as error:
            if commit is None:
                version.unlink(missing_ok=True)
                raise
            raise Unsettled("The new warehouse was committed but could not be published.") from error
        try:
            prune(warehouse)
        except OSError:
            # The change is already live; a leftover version only costs disk space until the next prune.
            logger.exception("Pruning old warehouse versions failed")


# A created concept stays when anything else still depends on it.
_CONCEPT_IN_USE = """
SELECT EXISTS (SELECT 1 FROM omop.measurement WHERE measurement_concept_id = $id)
    OR EXISTS (SELECT 1 FROM omop.observation WHERE observation_concept_id = $id)
    OR EXISTS (SELECT 1 FROM omop.condition_occurrence WHERE condition_concept_id = $id)
    OR EXISTS (SELECT 1 FROM omop.concept_ancestor WHERE ancestor_concept_id = $id AND descendant_concept_id <> $id)
"""


def delete_study(
    study_id: str,
    warehouse: Path,
    created_concepts: list[int] | tuple[int, ...] = (),
    commit: Callable[[list[int], str], None] | None = None,
) -> list[int]:
    """Remove every row of a study, and the concepts its import created unless something else uses them.

    Returns the concept ids that were removed; ``commit`` receives them with the staged version (see ``rewrite``).
    """
    removed: list[int] = []

    def change(con: duckdb.DuckDBPyConnection) -> None:
        if not has_study(con, study_id):
            raise IngestError(f"Study {study_id} is not in the warehouse.")
        for table in STUDY_TABLES:
            run(con, f"DELETE FROM {table} WHERE study_id = ?", [study_id])
        # Newest first, so a child created by the same import no longer holds its parent.
        for concept_id in sorted(created_concepts, reverse=True):
            if con.execute(_CONCEPT_IN_USE, {"id": concept_id}).fetchall()[0][0]:
                continue
            run(con, "DELETE FROM omop.concept_ancestor WHERE descendant_concept_id = ?", [concept_id])
            run(con, "DELETE FROM omop.concept_synonym WHERE concept_id = ?", [concept_id])
            run(con, "DELETE FROM omop.concept WHERE concept_id = ?", [concept_id])
            removed.append(concept_id)

    rewrite(
        warehouse,
        change,
        lambda path: count_persons(path, study_id) == 0,
        None if commit is None else lambda version: commit(removed, version),
    )
    return removed
