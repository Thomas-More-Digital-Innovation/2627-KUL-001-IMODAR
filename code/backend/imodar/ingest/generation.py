"""Keeps the published warehouse version and the Postgres access rules a matching pair.

Every warehouse change stages a new version file, then commits its rule changes in one Postgres
transaction together with that file's name. Only then is the version published. Postgres is
therefore the record of which version the rules belong to, and startup recovery publishes it.
"""

from __future__ import annotations

import logging
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..db.models import WarehouseGeneration
from .rewrite import Unsettled, point_to, prune

logger = logging.getLogger(__name__)


def _key(warehouse: Path) -> str:
    return str(warehouse.absolute())


def committed(db: Session, warehouse: Path) -> str | None:
    """Return the file name committed atomically with the access rules, if tracked."""
    return db.scalar(select(WarehouseGeneration.version).where(WarehouseGeneration.warehouse == _key(warehouse)))


def _record(db: Session, warehouse: Path, version: str) -> None:
    statement = insert(WarehouseGeneration).values(warehouse=_key(warehouse), version=version)
    db.execute(
        statement.on_conflict_do_update(
            index_elements=[WarehouseGeneration.warehouse],
            set_={"version": statement.excluded.version, "committed_at": statement.excluded.committed_at},
        )
    )


def commit(db: Session, warehouse: Path, version: str) -> None:
    """Commit the session's pending changes together with the warehouse version they belong to.

    Raises ``Unsettled`` when the outcome of the commit cannot be determined.
    """
    _record(db, warehouse, version)
    try:
        db.commit()
    except Exception as error:
        try:
            db.rollback()
            # A lost acknowledgement does not mean a lost commit; ask again on a fresh connection.
            with Session(db.get_bind()) as fresh:
                landed = committed(fresh, warehouse) == version
        except Exception as unknown:
            raise Unsettled("Could not tell whether the access rules were committed.") from unknown
        if not landed:
            raise
        logger.warning("Commit for warehouse version %s reported an error but landed", version, exc_info=error)


def recover(db: Session, warehouse: Path) -> None:
    """Publish the version the committed access rules belong to and delete every other one.

    Raises ``Unsettled`` when that version is gone, so the API must not serve queries.
    """
    version = committed(db, warehouse)
    live = warehouse.resolve().name if warehouse.exists() else None
    if live is None and version is None:
        return
    if version is None:
        _record(db, warehouse, live)
        db.commit()
    elif version != live:
        target = warehouse.with_name(version)
        if target.is_symlink() or not target.is_file():
            raise Unsettled(f"Warehouse version {version}, which the access rules belong to, is missing.")
        logger.warning("Publishing warehouse version %s, committed before the last shutdown", version)
        point_to(warehouse, target)
    try:
        prune(warehouse)
    except OSError:
        logger.exception("Pruning recovered warehouse versions failed")
