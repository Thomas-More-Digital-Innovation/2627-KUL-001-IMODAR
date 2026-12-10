"""Mass-spectrometry proteomics in long format: a samples sheet and a results sheet."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from pydantic import BaseModel, Field

from ..context import ImportContext
from ..importer import FilePreview, Importer, preview_workbook, widget
from ..suggest import Suggester, Suggestion
from ..suggest.analytes import suggest_analytes
from ..values import IngestError, parse_number, text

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
    protein_map: dict[str, int] = Field(
        default_factory=dict,
        description="Protein to its concept; a protein not listed is matched to a concept whose code is its gene symbol",
        json_schema_extra=widget("analyte-map"),
    )
    specimen_type: str | None = None


class MassSpecImporter(Importer):
    key = "mass_spec_long"
    label = "Mass spectrometry (long format)"
    description = "Workbook with a samples sheet and a protein results sheet; proteins match concept codes."
    extensions = (".xlsx", ".xls")
    Options = MassSpecOptions

    def preview(self, path: Path) -> FilePreview:
        preview = preview_workbook(path)
        # Proteins under the default column name, for the protein map; a renamed column still imports by code.
        default = MassSpecOptions.model_fields["protein_column"].default
        sheets = pd.read_excel(path, sheet_name=None, dtype=object)
        proteins = {
            protein
            for frame in sheets.values()
            if default in frame.columns
            for protein in (text(value) for value in frame[default])
            if protein
        }
        preview.items = sorted(proteins)
        return preview

    def suggest(self, path: Path, options: dict, suggester: Suggester) -> Suggestion:
        return suggest_analytes(self.preview(path).items, suggester, field="protein_map")

    def parse(self, ctx: ImportContext, path: Path, options: MassSpecOptions) -> None:
        name = path.name
        sheets = pd.read_excel(path, sheet_name=None, dtype=object)
        for sheet in (options.samples_sheet, options.results_sheet):
            if sheet and sheet not in sheets:
                field = "samples_sheet" if sheet == options.samples_sheet else "results_sheet"
                raise IngestError(f"Sheet '{sheet}' not found in the workbook.", option=field)
        samples, results = sheets[options.samples_sheet], sheets[options.results_sheet]

        for source_id, (_, row) in zip(
            ctx.patient_ids(samples[options.patient_column]), samples.iterrows(), strict=True
        ):
            if source_id is None:
                continue
            timepoint = text(row[options.timepoint_column])
            person_id = ctx.person(source_id)["person_id"]
            sample = text(row[options.sample_column])
            if sample:
                ctx.specimen(person_id, sample, options.specimen_type, timepoint)

        for source_id, (_, row) in zip(
            ctx.patient_ids(results[options.patient_column]), results.iterrows(), strict=True
        ):
            protein = text(row[options.protein_column])
            if source_id is None or protein is None:
                continue
            concept_id = options.protein_map.get(protein) or ctx.concept_by_code(protein)
            if concept_id is None:
                ctx.log(
                    name,
                    f"protein '{protein}' has no concept; map it -> skipped",
                    "ERROR",
                    option="protein_map",
                    item=protein,
                )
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
                    specimen=text(row[options.sample_column]),
                    timepoint=timepoint,
                )
        ctx.log(name, f"mass spec: {len(samples)} samples, {len(results)} protein results", "INFO")
