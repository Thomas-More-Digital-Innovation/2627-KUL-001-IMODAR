"""Clinical spreadsheets with one row per patient and one column per variable."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

import pandas as pd
from pydantic import BaseModel, Field, model_validator

from ..context import ImportContext
from ..importer import FilePreview, Importer, preview_workbook, widget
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
_IMO_STUDY = re.compile(r"IMO-(\d{3})")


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
    date_column: str | None = Field(
        None, description="Column with the inclusion or diagnosis date", json_schema_extra=widget("column")
    )
    fixed_condition_id: int | None = Field(
        None, description="Diagnosis shared by every patient in the file", json_schema_extra=widget("concept")
    )
    columns: dict[str, ColumnMapping] = Field(default_factory=dict, json_schema_extra=widget("column-mapping"))


class ClinicalWideImporter(Importer):
    key = "clinical_wide"
    label = "Clinical sheet (one row per patient)"
    description = "Spreadsheet with a patient ID column and one column per clinical variable."
    extensions = (".xlsx", ".xls")
    Options = ClinicalWideOptions

    def preview(self, path: Path) -> FilePreview:
        return preview_workbook(path)

    def parse(self, ctx: ImportContext, path: Path, options: ClinicalWideOptions) -> None:
        name = path.name
        frame = pd.read_excel(path, sheet_name=options.sheet or 0, dtype=object)
        frame.columns = [str(c).strip() for c in frame.columns]
        if options.id_column not in frame.columns:
            raise IngestError(f"{name}: patient ID column '{options.id_column}' not found.")
        for column in frame.columns:
            if column not in options.columns and column != options.id_column:
                ctx.log(name, f"source column '{column}' not mapped -> skipped")
        for column in options.columns:
            if column not in frame.columns:
                ctx.log(name, f"mapped column '{column}' not found in file", "ERROR")
        study = _IMO_STUDY.fullmatch(ctx.study_id)

        for _, row in frame.iterrows():
            source_id = ctx.patient(row[options.id_column])
            if source_id is None:
                if not all(is_null(v) for v in row.values):
                    ctx.log(name, "row with unparseable patient id skipped")
                continue
            if study and not source_id.startswith(f"IMO-{study.group(1)}"):
                ctx.log(name, f"patient id {source_id} does not match study {ctx.study_id}")
            person = ctx.person(source_id)
            date = to_date(row[options.date_column]) if options.date_column in frame.columns else None
            if options.fixed_condition_id is not None:
                ctx.add_condition(
                    person["person_id"],
                    options.fixed_condition_id,
                    "(study-level diagnosis)",
                    date,
                    "Primary study diagnosis",
                )
            _Row(ctx, name, person, date, options).apply(row, frame.columns)


class _Row:
    """Applies the column mappings to one patient row."""

    def __init__(self, ctx: ImportContext, file_name: str, person: dict, date, options: ClinicalWideOptions):
        self.ctx, self.file_name, self.person, self.date, self.options = ctx, file_name, person, date, options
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
            self.ctx.log(self.file_name, f"column '{column}': value '{value}' not in value map, kept raw")
        return value

    def _column(self, column: str, mapping: ColumnMapping, raw: Any) -> None:
        ctx, person, target = self.ctx, self.person, mapping.target
        if target == "measurement":
            number = parse_number(raw)
            if number.flag == "unparseable":
                ctx.log(self.file_name, f"column '{column}': unparseable number -> NULL")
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
                date=self.date,
            )
            return
        if is_null(raw):
            return
        if target == "person.gender":
            ctx.set_gender(person, self._mapped(column, raw, mapping.value_map), str(raw).strip())
        elif target == "person.birth_date":
            born = to_date(raw)
            person["birth_date"], person["year_of_birth"] = born, (born.year if born else None)
            if born and self.date:
                person["age_years"] = (self.date - born).days // 365.2425
                person["age_basis"] = f"computed from birth date at '{self.options.date_column}'"
        elif target == "person.age":
            person["age_years"] = parse_number(raw).value
            person["age_basis"] = f"recorded ('{column}')"
        elif target == "person.cohort_group":
            person["cohort_group"] = self._mapped(column, raw, mapping.value_map)
        elif target == "condition":
            concept, known = ctx.map_value(raw, mapping.concept_map)
            if not known:
                ctx.log(self.file_name, f"diagnosis '{concept}' unmapped -> no condition row", "ERROR")
            elif concept is not None:
                ctx.add_condition(person["person_id"], concept, str(raw).strip(), self.date, "Primary study diagnosis")
        elif target == "observation":
            value = self._mapped(column, raw, mapping.value_map)
            if value is not None:
                ctx.add_observation(
                    person["person_id"], mapping.concept_id, column, str(value), str(raw).strip(), self.date
                )
        elif target == "specimen.type":
            kind = self._mapped(column, raw, mapping.value_map)
            source = f"{person['person_source_value']}_baseline"
            self.specimen = ctx.specimen(person["person_id"], source, kind, "Baseline", self.date)
        elif target == "variant.vaf_percent":
            self.variant["vaf_percent"] = parse_number(raw).value
        elif target.startswith("variant."):
            self.variant[target.split(".", 1)[1]] = self._mapped(column, raw, mapping.value_map)
