"""Mass-spectrometry proteomics in long format: a samples sheet and a results sheet."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from pydantic import BaseModel, Field

from ..context import ImportContext
from ..importer import FilePreview, Importer, preview_workbook, widget
from ..values import IngestError, parse_number, text, to_date

# (result column, value_type, unit) per protein result row
MEASURES = (
    ("Intensity", "intensity", "AU"),
    ("Log2_Intensity", "log2_intensity", "log2(AU)"),
    ("Fold_Change_vs_Dx", "fold_change_vs_diagnosis", "ratio"),
)


class MassSpecOptions(BaseModel):
    samples_sheet: str = Field(json_schema_extra=widget("sheet"))
    results_sheet: str = Field(json_schema_extra=widget("sheet"))
    patient_column: str = Field("Patient_ID", json_schema_extra=widget("column", sheet_field="samples_sheet"))
    sample_column: str = Field("Sample_ID", json_schema_extra=widget("column", sheet_field="samples_sheet"))
    timepoint_column: str = Field("Timepoint", json_schema_extra=widget("column", sheet_field="samples_sheet"))
    protein_column: str = Field(
        "Protein",
        description="Gene symbol, matched to the concept code",
        json_schema_extra=widget("column", sheet_field="results_sheet"),
    )
    uniprot_column: str | None = Field(
        "UniProt_ID",
        description="Added to the protein concept as a synonym",
        json_schema_extra=widget("column", sheet_field="results_sheet"),
    )
    specimen_type: str | None = None
    timepoint_sheet: str | None = Field(
        None, description="Sheet with a date per patient and timepoint", json_schema_extra=widget("sheet")
    )
    timepoint_id_column: str | None = Field(None, json_schema_extra=widget("column", sheet_field="timepoint_sheet"))
    timepoint_date_columns: dict[str, str] = Field(
        default_factory=dict,
        description="Timepoint name to the column holding its date",
        json_schema_extra=widget("value-map"),
    )


class MassSpecImporter(Importer):
    key = "mass_spec_long"
    label = "Mass spectrometry (long format)"
    description = "Workbook with a samples sheet and a protein results sheet; proteins match concept codes."
    extensions = (".xlsx", ".xls")
    Options = MassSpecOptions

    def preview(self, path: Path) -> FilePreview:
        return preview_workbook(path)

    def parse(self, ctx: ImportContext, path: Path, options: MassSpecOptions) -> None:
        name = path.name
        sheets = pd.read_excel(path, sheet_name=None, dtype=object)
        for sheet in (options.samples_sheet, options.results_sheet, options.timepoint_sheet):
            if sheet and sheet not in sheets:
                raise IngestError(f"{name}: sheet '{sheet}' not found.")
        samples, results = sheets[options.samples_sheet], sheets[options.results_sheet]

        dates = {}
        if options.timepoint_sheet and options.timepoint_id_column:
            for _, row in sheets[options.timepoint_sheet].iterrows():
                source_id = ctx.patient(row[options.timepoint_id_column])
                for timepoint, column in options.timepoint_date_columns.items():
                    dates[(source_id, timepoint)] = to_date(row.get(column))

        for _, row in samples.iterrows():
            source_id = ctx.patient(row[options.patient_column])
            if source_id is None:
                continue
            timepoint = text(row[options.timepoint_column])
            person_id = ctx.person(source_id)["person_id"]
            sample = text(row[options.sample_column])
            if sample:
                ctx.specimen(person_id, sample, options.specimen_type, timepoint, dates.get((source_id, timepoint)))

        for _, row in results.iterrows():
            source_id = ctx.patient(row[options.patient_column])
            protein = text(row[options.protein_column])
            if source_id is None or protein is None:
                continue
            concept_id = ctx.concept_by_code(protein)
            if concept_id is None:
                ctx.log(name, f"protein '{protein}' has no concept -> skipped", "ERROR")
                continue
            uniprot = text(row.get(options.uniprot_column)) if options.uniprot_column else None
            if uniprot:
                ctx.add_synonym(concept_id, uniprot)
            timepoint = text(row[options.timepoint_column])
            for column, value_type, unit in MEASURES:
                number = parse_number(row.get(column))
                if number.value is None and number.flag is None:
                    continue
                ctx.add_measurement(
                    person_id=ctx.person(source_id)["person_id"],
                    concept_id=concept_id,
                    source=protein,
                    number=number,
                    unit=unit,
                    modality="mass_spec",
                    value_type=value_type,
                    date=dates.get((source_id, timepoint)),
                    specimen=text(row[options.sample_column]),
                    timepoint=timepoint,
                )
        ctx.log(name, f"mass spec: {len(samples)} samples, {len(results)} protein results", "INFO")
