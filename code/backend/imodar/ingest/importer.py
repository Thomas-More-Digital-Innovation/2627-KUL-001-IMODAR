"""The plug-in contract for study importers.

Every data type (a machine export, a clinical sheet, an archive manifest, ...) is one ``Importer``
subclass in a module under ``imodar/ingest/importers/``. The registry discovers it automatically:
adding a file is all it takes to make the type uploadable and mappable in the admin UI.

Writing an importer
-------------------
1. Subclass ``Importer`` and set ``key`` (stable, stored in manifests), ``label``, ``description``
   and ``extensions`` (lower-case, with dot; they also form the upload allowlist).
2. Describe the per-file settings as a Pydantic model and assign it to ``Options``. The admin UI
   renders a form from its JSON Schema, so no frontend code is needed. Plain fields (str, int,
   float, bool, Literal) become inputs; give a field ``json_schema_extra=widget(...)`` to use a
   richer control fed by the file preview:

   * ``sheet``           pick a sheet of the uploaded workbook
   * ``column``          pick a column (of ``sheet_field``'s sheet, if given)
   * ``concept``         search the warehouse vocabulary; the value is a concept_id
   * ``value-map``       map raw values to text (``dict[str, str | None]``)
   * ``analyte-map``     map ``FilePreview.items`` to concept ids (``dict[str, int]``)
   * ``column-mapping``  the clinical column editor (``dict[str, ColumnMapping]``)

   Unknown widgets fall back to a plain input in the UI.
3. Implement ``preview`` (what the form needs to know about the file; use ``preview_workbook``
   for spreadsheets) and ``parse``, which writes rows only through the ``ImportContext``. Never
   touch the warehouse, other files or the network: the merge step owns every write.
4. Raise ``IngestError`` for problems the admin must fix; log recoverable anomalies with
   ``ctx.log``. Messages are shown in the UI, so never include file system paths.
5. Optionally implement ``suggest`` to pre-fill the options. Use ``suggester.finder.find(term,
   domains, kind)`` for standard concept candidates (earlier approved mappings come first) and
   ``imodar.ingest.suggest.review.review`` to let the local model pick among them; return a
   ``Suggestion`` with a ``FieldNote`` per column or item. The admin always reviews it.

TODO: importers can only fill the existing warehouse tables; a new table needs changes to
``tables.py``, ``schema_docs.py`` and the guard's whitelist.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal

import pandas as pd
from pydantic import BaseModel, Field

from .context import ImportContext
from .values import is_null

if TYPE_CHECKING:
    from .suggest import Suggester, Suggestion

Widget = Literal["sheet", "column", "concept", "value-map", "analyte-map", "column-mapping"]
# Columns with more distinct values are identifiers or free text: useless for value maps, and showing
# them would only expose patient data in the editor.
MAX_PREVIEW_VALUES = 50


def widget(kind: Widget, **options: str) -> dict[str, str]:
    return {"x-widget": kind, **{f"x-{name.replace('_', '-')}": value for name, value in options.items()}}


def cohort_condition_field() -> Any:
    """Option for files whose cohort shares one diagnosis that no column states, such as an imaging collection."""
    return Field(
        None,
        description="Condition every patient in this file has, when no column states it",
        json_schema_extra=widget("concept"),
    )


class ColumnPreview(BaseModel):
    name: str
    distinct_count: int
    values: list[str]  # empty when distinct_count exceeds MAX_PREVIEW_VALUES


class SheetPreview(BaseModel):
    name: str
    row_count: int
    columns: list[ColumnPreview]


class FilePreview(BaseModel):
    sheets: list[SheetPreview] = []
    items: list[str] = []  # entities detected in the file, such as analytes, for ``analyte-map``


class Importer(ABC):
    key: ClassVar[str]
    label: ClassVar[str]
    description: ClassVar[str]
    extensions: ClassVar[tuple[str, ...]]
    Options: ClassVar[type[BaseModel]]

    @abstractmethod
    def preview(self, path: Path) -> FilePreview:
        """Describe the file so the admin can fill in ``Options``."""

    @abstractmethod
    def parse(self, ctx: ImportContext, path: Path, options: Any) -> dict | None:
        """Write the file's rows into ``ctx``; return details for ``catalog.data_files`` or None."""

    def suggest(self, path: Path, options: dict, suggester: Suggester) -> Suggestion | None:
        """Optionally pre-fill ``Options`` for this file; ``options`` holds what the admin chose so far."""
        return None

    @classmethod
    def suggests(cls) -> bool:
        return cls.suggest is not Importer.suggest


def preview_frame(name: str, frame: pd.DataFrame) -> SheetPreview:
    columns = []
    for column in frame.columns:
        values = sorted({str(v).strip() for v in frame[column] if not is_null(v)})
        shown = values if len(values) <= MAX_PREVIEW_VALUES else []
        columns.append(ColumnPreview(name=str(column).strip(), distinct_count=len(values), values=shown))
    return SheetPreview(name=name, row_count=len(frame), columns=columns)


def preview_workbook(path: Path) -> FilePreview:
    sheets = pd.read_excel(path, sheet_name=None, dtype=object)
    return FilePreview(sheets=[preview_frame(str(name), frame) for name, frame in sheets.items()])
