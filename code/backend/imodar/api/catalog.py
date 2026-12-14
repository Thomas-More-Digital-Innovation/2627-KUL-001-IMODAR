"""The study overview, read from the warehouse catalog and projected through the user's access scope."""

from collections.abc import Callable
from typing import Any

import pandas as pd

from ..access import AccessScope, split_modalities
from ..engine import Warehouse
from .contracts import Study, StudyFile

# Older warehouses may lack some of these columns; a missing column reads as unknown.
_TEXT_COLUMNS = ("target_condition", "protocol_type", "description")
_COUNT_COLUMNS = ("n_participants", "n_cases", "n_controls")
_FILE_COLUMNS = ("file_name", "asset_type", "size_bytes")


def _select(warehouse: Warehouse, table: str, wanted: tuple[str, ...]) -> str:
    present = warehouse.schema.get("catalog", {}).get(table, {})
    return ", ".join(name if name in present else f"NULL AS {name}" for name in wanted)


def _known(value: Any) -> Any:
    return None if value is None or pd.isna(value) else value


def _count(value: Any) -> int | None:
    known = _known(value)
    return None if known is None else int(known)


def _shown_in(scope: AccessScope, study_id: str) -> Callable[[str, Any], Any]:
    def shown(column: str, value: Any) -> Any:
        return value if scope.allows(study_id, column=f"catalog.studies.{column}") else None

    return shown


def _visible_modalities(scope: AccessScope, study_id: str, raw: str) -> str:
    if not scope.allows(study_id, column="catalog.studies.modalities"):
        return ""
    return ", ".join(m for m in split_modalities(raw) if scope.allows(study_id, modality=m))


def _visible_files(warehouse: Warehouse, scope: AccessScope) -> dict[str, list[StudyFile]]:
    if "data_files" not in warehouse.schema.get("catalog", {}):
        return {}
    frame = warehouse.query_df(
        f"SELECT DISTINCT study_id, {_select(warehouse, 'data_files', _FILE_COLUMNS)} "
        "FROM catalog.data_files ORDER BY study_id, file_name"
    )
    files: dict[str, list[StudyFile]] = {}
    for row in frame.to_dict("records"):
        study_id = row["study_id"]
        name = _known(row["file_name"])
        if name is None or not scope.allows(study_id, column="catalog.data_files.file_name"):
            continue
        asset_type = _known(row["asset_type"])
        size = _count(row["size_bytes"])
        files.setdefault(study_id, []).append(
            StudyFile(
                file_name=name,
                asset_type=asset_type if scope.allows(study_id, column="catalog.data_files.asset_type") else None,
                size_bytes=size if scope.allows(study_id, column="catalog.data_files.size_bytes") else None,
            )
        )
    return files


def visible_studies(warehouse: Warehouse, scope: AccessScope) -> list[Study]:
    """Every study with data that ``scope`` grants, hiding each field and file column it restricts."""
    frame = warehouse.query_df(
        "SELECT study_id, study_name, coalesce(CAST(modalities AS VARCHAR), '') AS modalities, "
        f"{_select(warehouse, 'studies', _TEXT_COLUMNS + _COUNT_COLUMNS)} "
        "FROM catalog.studies WHERE has_data ORDER BY study_id"
    )
    files = _visible_files(warehouse, scope)
    visible: list[Study] = []
    for row in frame.to_dict("records"):
        study_id = row["study_id"]
        if not scope.allows(study_id):
            continue
        shown = _shown_in(scope, study_id)
        visible.append(
            Study(
                study_id=study_id,
                study_name=shown("study_name", row["study_name"]) or study_id,
                modalities=_visible_modalities(scope, study_id, row["modalities"]),
                **{column: shown(column, _known(row[column])) for column in _TEXT_COLUMNS},
                **{column: shown(column, _count(row[column])) for column in _COUNT_COLUMNS},
                files=files.get(study_id, []),
            )
        )
    return visible
