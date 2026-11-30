"""Luminex / xPONENT plate exports: a preamble, an analyte header row, then one row per sample."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from pydantic import BaseModel, Field

from ..context import ImportContext
from ..importer import FilePreview, Importer, widget
from ..values import IngestError, is_null, parse_number


class LuminexOptions(BaseModel):
    analyte_map: dict[str, int] = Field(
        description="Analyte in the export to its concept; unmapped analytes are skipped",
        json_schema_extra=widget("analyte-map"),
    )
    specimen_type: str | None = Field(None, description="Specimen the panel was run on, such as Blood")


def _read(path: Path) -> tuple[pd.DataFrame, int, list[str | None], str | None]:
    frame = pd.read_excel(path, header=None, dtype=object)
    first = frame.iloc[:, 0].astype(str).str.strip()
    header = first[first.str.lower() == "description"].index
    if len(header) != 1 or header[0] == 0:
        raise IngestError(f"{path.name}: could not find the 'Description' header row of a Luminex export.")
    row = header[0]
    analytes = [None if is_null(a) else str(a).strip() for a in frame.iloc[row - 1].tolist()]
    unit = "pg/mL" if first.str.contains("pg/ml", case=False).any() else None
    return frame, row, analytes, unit


class LuminexImporter(Importer):
    key = "luminex"
    label = "Luminex cytokine panel"
    description = "xPONENT-style Luminex export with an analyte header row and one sample per row."
    extensions = (".xlsx", ".xls")
    Options = LuminexOptions

    def preview(self, path: Path) -> FilePreview:
        _, _, analytes, _ = _read(path)
        return FilePreview(items=[a for a in analytes[1:] if a])

    def parse(self, ctx: ImportContext, path: Path, options: LuminexOptions) -> None:
        name = path.name
        frame, header, analytes, unit = _read(path)
        for analyte in analytes[1:]:
            if analyte and analyte not in options.analyte_map:
                ctx.log(name, f"analyte '{analyte}' not mapped -> skipped", "ERROR")

        samples = 0
        for i in range(header + 1, len(frame)):
            source_id = ctx.patient(frame.iat[i, 0])
            if source_id is None:
                continue  # footer or legend rows
            samples += 1
            person_id = ctx.person(source_id)["person_id"]
            baseline = f"{source_id}_baseline"
            specimen = (
                baseline
                if baseline in ctx.specimens
                else ctx.specimen(person_id, f"{source_id}_luminex", options.specimen_type, "Baseline")
            )
            for j, analyte in enumerate(analytes):
                if j == 0 or analyte not in options.analyte_map:
                    continue
                number = parse_number(frame.iat[i, j])
                if number.value is None and number.flag is None:
                    continue
                ctx.add_measurement(
                    person_id=person_id,
                    concept_id=options.analyte_map[analyte],
                    source=analyte,
                    number=number,
                    unit=unit,
                    modality="luminex",
                    value_type="concentration",
                    specimen=specimen,
                    timepoint="Baseline",
                )
        ctx.log(name, f"luminex: {samples} samples x {sum(1 for a in analytes[1:] if a)} analytes", "INFO")
