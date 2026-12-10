"""Example plug-in kept outside the built-ins: proves a third-party importer works end to end."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from pydantic import BaseModel, Field

from imodar.ingest.context import ImportContext
from imodar.ingest.importer import FilePreview, Importer, widget
from imodar.ingest.values import parse_number


class CsvLongOptions(BaseModel):
    analyte_map: dict[str, int] = Field(json_schema_extra=widget("analyte-map"))


class CsvLongImporter(Importer):
    key = "csv_long"
    label = "Analyser CSV (patient, analyte, value, unit)"
    description = "Example machine export used by the tests."
    extensions = (".csv",)
    Options = CsvLongOptions

    def preview(self, path: Path) -> FilePreview:
        return FilePreview(items=sorted(pd.read_csv(path, dtype=str)["analyte"].dropna().unique()))

    def parse(self, ctx: ImportContext, path: Path, options: CsvLongOptions) -> None:
        frame = pd.read_csv(path, dtype=str)
        for source_id, row in zip(ctx.patient_ids(frame["patient"]), frame.itertuples(), strict=True):
            if source_id is None or row.analyte not in options.analyte_map:
                continue
            ctx.add_measurement(
                person_id=ctx.person(source_id)["person_id"],
                concept_id=options.analyte_map[row.analyte],
                source=row.analyte,
                number=parse_number(row.value),
                unit=row.unit,
                modality="analyser",
            )
