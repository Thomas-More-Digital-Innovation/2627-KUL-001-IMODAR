"""Clinical spreadsheets with one row per patient and one column per variable."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal, get_args

import pandas as pd
from pydantic import BaseModel, Field, model_validator

from ..context import ImportContext
from ..importer import FilePreview, Importer, cohort_condition_field, preview_workbook, widget
from ..suggest import Suggester, Suggestion
from ..suggest.clinical import suggest_clinical
from ..values import IngestError, is_null, parse_number, to_date

Target = Literal[
    "ignore",
    "person.gender",
    "person.birth_date",
    "person.age",
    "person.cohort_group",
    "condition",
    "measurement",
    "observation",
    "specimen.type",
    "variant.gene_symbol",
    "variant.variant_type",
    "variant.vaf_percent",
    "variant.cnv_status",
    "variant.fusion_gene",
    "variant.ngs_panel",
]


class ColumnMapping(BaseModel):
    """Where one source column ends up in the OMOP-style model."""

    target: Target = "ignore"
    concept_id: int | None = Field(None, description="Concept of a measurement or observation")
    unit: str | None = None
    value_type: str = "value"
    value_map: dict[str, str | None] | None = Field(None, description="Raw value to normalised value; null drops it")
    concept_map: dict[str, int | None] | None = Field(None, description="Raw diagnosis to concept; null drops it")
    zero_is_null: bool = False

    @model_validator(mode="after")
    def _complete(self) -> ColumnMapping:
        if self.target in ("measurement", "observation") and self.concept_id is None:
            raise ValueError(f"A column mapped to {self.target} needs a concept.")
        if self.target == "condition" and not self.concept_map:
            raise ValueError("A column mapped to condition needs a diagnosis-to-concept map.")
        return self


class ClinicalWideOptions(BaseModel):
    sheet: str | None = Field(
        None, description="Sheet to read; the first when empty", json_schema_extra=widget("sheet")
    )
    id_column: str = Field(description="Column with the patient ID", json_schema_extra=widget("column"))
    columns: dict[str, ColumnMapping] = Field(default_factory=dict, json_schema_extra=widget("column-mapping"))
    condition_concept_id: int | None = cohort_condition_field()


class ClinicalWideImporter(Importer):
    key = "clinical_wide"
    label = "Clinical sheet (one row per patient)"
    description = "Spreadsheet with a patient ID column and one column per clinical variable."
    extensions = (".xlsx", ".xls")
    Options = ClinicalWideOptions

    def preview(self, path: Path) -> FilePreview:
        return preview_workbook(path)

    def suggest(self, path: Path, options: dict, suggester: Suggester) -> Suggestion:
        frame = pd.read_excel(path, sheet_name=options.get("sheet") or 0, dtype=object)
        frame.columns = [str(c).strip() for c in frame.columns]
        suggestion = suggest_clinical(frame, suggester, list(get_args(Target)))
        suggestion.options = {"sheet": options.get("sheet"), **suggestion.options}
        return suggestion

    def parse(self, ctx: ImportContext, path: Path, options: ClinicalWideOptions) -> None:
        name = path.name
        frame = pd.read_excel(path, sheet_name=options.sheet or 0, dtype=object)
        frame.columns = [str(c).strip() for c in frame.columns]
        if options.id_column not in frame.columns:
            raise IngestError(f"Patient ID column '{options.id_column}' not found in the sheet.", option="id_column")
        for column in frame.columns:
            if column not in options.columns and column != options.id_column:
                ctx.log(name, f"source column '{column}' not mapped -> skipped", option="columns", item=column)
        for column in options.columns:
            if column not in frame.columns:
                ctx.log(name, f"mapped column '{column}' not found in file", "ERROR", option="columns", item=column)
        mapped = [c for c, m in options.columns.items() if c in frame.columns and m.target != "ignore"]
        patients: list[int] = []

        for source_id, (_, row) in zip(ctx.patient_ids(frame[options.id_column]), frame.iterrows(), strict=True):
            if source_id is None:
                if not all(is_null(v) for v in row.values):
                    ctx.log(name, "row without a patient ID skipped", option="id_column")
                continue
            if all(is_null(row[column]) for column in mapped):
                # Footers, legends and notes sit in the ID column with nothing beside them.
                ctx.log(name, f"row '{source_id[:40]}' has no mapped values and is not a patient -> skipped")
                continue
            person = ctx.person(source_id)
            patients.append(person["person_id"])
            _Row(ctx, name, person, options).apply(row, frame.columns)
        ctx.add_cohort_condition(patients, options.condition_concept_id)


class _Row:
    """Applies the column mappings to one patient row."""

    # No event dates: calendar dates differ per study and are not compared across studies.
    def __init__(self, ctx: ImportContext, file_name: str, person: dict, options: ClinicalWideOptions):
        self.ctx, self.file_name, self.person, self.options = ctx, file_name, person, options
        self.specimen: str | None = None
        self.variant: dict[str, Any] = {}

    def apply(self, row: pd.Series, present: pd.Index) -> None:
        for column, mapping in self.options.columns.items():
            if column in present and mapping.target != "ignore":
                self._column(column, mapping, row[column])
        if self.variant:
            self.ctx.add_variant(self.person["person_id"], self.specimen, **self.variant)

    def _mapped(self, column: str, raw: Any, mapping: dict | None) -> Any:
        value, known = self.ctx.map_value(raw, mapping)
        if not known:
            self.ctx.log(self.file_name, f"value '{value}' not in value map, kept raw", option="columns", item=column)
        return value

    def _column(self, column: str, mapping: ColumnMapping, raw: Any) -> None:
        ctx, person, target = self.ctx, self.person, mapping.target
        if target == "measurement":
            number = parse_number(raw)
            if number.flag == "unparseable":
                ctx.log(self.file_name, "unparseable number -> NULL", option="columns", item=column)
            if (number.value is None and number.flag is None) or (mapping.zero_is_null and number.value == 0):
                return
            ctx.add_measurement(
                person_id=person["person_id"],
                concept_id=mapping.concept_id,
                source=column,
                number=number,
                unit=mapping.unit,
                modality="clinical",
                value_type=mapping.value_type,
            )
            return
        if is_null(raw):
            return
        if target == "person.gender":
            ctx.set_gender(person, self._mapped(column, raw, mapping.value_map), str(raw).strip())
        elif target == "person.birth_date":
            born = to_date(raw)
            person["birth_date"], person["year_of_birth"] = born, (born.year if born else None)
        elif target == "person.age":
            person["age_years"] = parse_number(raw).value
            person["age_basis"] = f"recorded ('{column}')"
        elif target == "person.cohort_group":
            person["cohort_group"] = self._mapped(column, raw, mapping.value_map)
        elif target == "condition":
            concept, known = ctx.map_value(raw, mapping.concept_map)
            if not known:
                ctx.log(
                    self.file_name,
                    f"diagnosis '{concept}' unmapped -> no condition row",
                    "ERROR",
                    option="columns",
                    item=column,
                )
            elif concept is not None:
                ctx.add_condition(person["person_id"], concept, str(raw).strip(), None, "Primary study diagnosis")
        elif target == "observation":
            value = self._mapped(column, raw, mapping.value_map)
            if value is not None:
                ctx.add_observation(person["person_id"], mapping.concept_id, column, str(value), str(raw).strip(), None)
        elif target == "specimen.type":
            kind = self._mapped(column, raw, mapping.value_map)
            source = f"{person['person_source_value']}_baseline"
            self.specimen = ctx.specimen(person["person_id"], source, kind, "Baseline")
        elif target == "variant.vaf_percent":
            self.variant["vaf_percent"] = parse_number(raw).value
        elif target.startswith("variant."):
            self.variant[target.split(".", 1)[1]] = self._mapped(column, raw, mapping.value_map)
