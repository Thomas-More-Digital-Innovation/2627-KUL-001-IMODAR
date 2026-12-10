"""Luminex / xPONENT plate exports: a preamble, an analyte header row, then one row per sample."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from pydantic import BaseModel, Field

from ..context import ImportContext
from ..importer import FilePreview, Importer, widget
from ..suggest import Suggester, Suggestion
from ..suggest.analytes import suggest_analytes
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

    def suggest(self, path: Path, options: dict, suggester: Suggester) -> Suggestion:
        return suggest_analytes(self.preview(path).items, suggester)

    def parse(self, ctx: ImportContext, path: Path, options: LuminexOptions) -> None:
        name = path.name
        frame, header, analytes, unit = _read(path)
        for analyte in analytes[1:]:
            if analyte and analyte not in options.analyte_map:
                ctx.log(name, "analyte not mapped -> skipped", "ERROR", option="analyte_map", item=analyte)

        samples = 0
        ids = ctx.patient_ids(frame.iloc[header + 1 :, 0])
        for i, source_id in enumerate(ids, start=header + 1):
            readings = [parse_number(frame.iat[i, j]) for j in range(1, len(analytes))]
            if source_id is None or all(n.value is None and n.flag is None for n in readings):
                if source_id is not None:  # footers and legends have text in the first column only
                    ctx.log(name, f"row '{source_id[:40]}' has no readings and is not a sample -> skipped")
                continue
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
                number = readings[j - 1]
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
