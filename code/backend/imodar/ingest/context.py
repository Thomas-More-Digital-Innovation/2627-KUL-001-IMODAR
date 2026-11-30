"""The rows one study import produces; importers write only through this class."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any, Literal

from .values import IngestError, ParsedNumber, normalise_patient_id, person_id_for

LogLevel = Literal["INFO", "WARN", "ERROR"]
GENDER_CONCEPTS = {"M": 8507, "F": 8532}


@dataclass
class LogEntry:
    file_name: str
    level: LogLevel
    message: str
    count: int = 1

    @property
    def text(self) -> str:
        return self.message if self.count == 1 else f"{self.message} (x{self.count})"


@dataclass
class ImportContext:
    """Collects the rows of one study; ids that must be unique warehouse-wide are assigned at merge time."""

    study_id: str
    concept_ids: set[int]
    concept_codes: dict[str, int]
    free_form_patient_ids: bool = False
    new_concepts: dict[int, int] = field(default_factory=dict)  # placeholder (< 0) -> assigned concept_id
    persons: dict[int, dict] = field(default_factory=dict)
    specimens: dict[str, dict] = field(default_factory=dict)
    conditions: list[dict] = field(default_factory=list)
    measurements: list[dict] = field(default_factory=list)
    observations: list[dict] = field(default_factory=list)
    variants: list[dict] = field(default_factory=list)
    radiology_series: list[dict] = field(default_factory=list)
    synonyms: list[dict] = field(default_factory=list)
    log_entries: list[LogEntry] = field(default_factory=list)

    def log(self, file_name: str, message: str, level: LogLevel = "WARN") -> None:
        """Record an anomaly; repeats collapse into one entry with a counter."""
        for entry in self.log_entries:
            if (entry.file_name, entry.level, entry.message) == (file_name, level, message):
                entry.count += 1
                return
        self.log_entries.append(LogEntry(file_name, level, message))

    # ---------------------------------------------------------------- vocabulary
    def concept(self, concept_id: int) -> int:
        """Validate a concept id from the manifest; negative ids refer to concepts created by this import."""
        if concept_id < 0:
            if concept_id not in self.new_concepts:
                raise IngestError(f"New concept {concept_id} is used but not defined.")
            return self.new_concepts[concept_id]
        if concept_id not in self.concept_ids:
            raise IngestError(f"Concept {concept_id} does not exist in the warehouse.")
        return concept_id

    def concept_by_code(self, code: str) -> int | None:
        return self.concept_codes.get(code)

    def add_synonym(self, concept_id: int, name: str) -> None:
        row = dict(concept_id=concept_id, concept_synonym_name=name)
        if row not in self.synonyms:
            self.synonyms.append(row)

    @staticmethod
    def map_value(raw: Any, mapping: dict[str, Any] | None) -> tuple[Any, bool]:
        """Return (value, was_mapped); without a mapping the stripped raw value is kept."""
        key = str(raw).strip()
        if mapping is None:
            return (key if isinstance(raw, str) else raw), True
        if key in mapping:
            return mapping[key], True
        return key, False

    # ---------------------------------------------------------------- people and samples
    def patient(self, raw: Any) -> str | None:
        return normalise_patient_id(raw, self.free_form_patient_ids)

    def person(self, source_id: str) -> dict:
        person_id = person_id_for(self.study_id, source_id)
        if person_id not in self.persons:
            self.persons[person_id] = dict(
                person_id=person_id,
                person_source_value=source_id,
                study_id=self.study_id,
                gender_concept_id=None,
                gender_source_value=None,
                year_of_birth=None,
                birth_date=None,
                age_years=None,
                age_basis=None,
                cohort_group=None,
            )
        return self.persons[person_id]

    def set_gender(self, person: dict, code: Any, source: str) -> None:
        """``code`` is the mapped value: M/F or MALE/FEMALE in any case; anything else leaves it unknown."""
        person["gender_source_value"] = source
        normalised = str(code).strip().upper() if code is not None else ""
        person["gender_concept_id"] = GENDER_CONCEPTS.get({"MALE": "M", "FEMALE": "F"}.get(normalised, normalised))

    def specimen(
        self,
        person_id: int,
        source_value: str,
        specimen_type: str | None,
        timepoint: str | None = None,
        date: dt.date | None = None,
    ) -> str:
        if source_value not in self.specimens:
            self.specimens[source_value] = dict(
                person_id=person_id,
                study_id=self.study_id,
                specimen_source_value=source_value,
                specimen_type=specimen_type,
                timepoint=timepoint,
                specimen_date=date,
            )
        elif specimen_type and not self.specimens[source_value]["specimen_type"]:
            self.specimens[source_value]["specimen_type"] = specimen_type
        return source_value

    # ---------------------------------------------------------------- facts
    def add_condition(
        self, person_id: int, concept_id: int, source_value: str, start_date: dt.date | None, status: str
    ) -> None:
        self.conditions.append(
            dict(
                person_id=person_id,
                study_id=self.study_id,
                condition_concept_id=self.concept(concept_id),
                condition_source_value=source_value,
                condition_start_date=start_date,
                condition_status=status,
            )
        )

    def add_measurement(
        self,
        *,
        person_id: int,
        concept_id: int,
        source: str,
        number: ParsedNumber,
        unit: str | None,
        modality: str,
        value_type: str = "value",
        date: dt.date | None = None,
        specimen: str | None = None,
        timepoint: str | None = None,
    ) -> None:
        self.measurements.append(
            dict(
                person_id=person_id,
                study_id=self.study_id,
                measurement_concept_id=self.concept(concept_id),
                measurement_source_value=source,
                measurement_date=date,
                value_as_number=number.value,
                value_source_value=number.raw,
                operator=number.operator,
                range_flag=number.flag,
                unit_source_value=unit,
                value_type=value_type,
                modality=modality,
                specimen_source_value=specimen,
                timepoint=timepoint,
            )
        )

    def add_observation(
        self, person_id: int, concept_id: int, source: str, value: str, raw: str, date: dt.date | None
    ) -> None:
        self.observations.append(
            dict(
                person_id=person_id,
                study_id=self.study_id,
                observation_concept_id=self.concept(concept_id),
                observation_source_value=source,
                value_as_string=value,
                value_source_value=raw,
                observation_date=date,
            )
        )

    def add_variant(self, person_id: int, specimen: str | None, **fields: Any) -> None:
        self.variants.append(
            dict(
                person_id=person_id,
                study_id=self.study_id,
                specimen_source_value=specimen,
                gene_symbol=fields.get("gene_symbol"),
                variant_type=fields.get("variant_type"),
                vaf_percent=fields.get("vaf_percent"),
                cnv_status=fields.get("cnv_status"),
                fusion_gene=fields.get("fusion_gene"),
                ngs_panel=fields.get("ngs_panel"),
            )
        )

    def add_radiology_series(self, person_id: int, patient_source: str, **fields: Any) -> None:
        self.radiology_series.append(
            dict(person_id=person_id, study_id=self.study_id, patient_source_value=patient_source, **fields)
        )
