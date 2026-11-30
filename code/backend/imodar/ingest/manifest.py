"""What an admin configured for one study import."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, model_validator

from .importers import get_importer

Domain = Literal["Condition", "Measurement", "Observation", "Specimen"]


class NewConcept(BaseModel):
    """A concept the warehouse lacks; options refer to it by its negative placeholder id until merge."""

    placeholder_id: int = Field(lt=0)
    name: str = Field(min_length=1, max_length=200)
    domain: Domain
    concept_class: str = Field("Clinical Observation", max_length=60)
    synonyms: list[str] = []
    parent_id: int | None = None


class FileEntry(BaseModel):
    file_id: int
    importer: str
    options: dict[str, Any] = {}

    @model_validator(mode="after")
    def _options_match_importer(self) -> FileEntry:
        importer = get_importer(self.importer)
        if importer is None:
            raise ValueError(f"Unknown importer '{self.importer}'.")
        try:
            self.options = importer.Options.model_validate(self.options).model_dump(mode="json")
        except ValidationError as error:
            raise ValueError(f"Invalid settings for {importer.label}: {error.errors(include_url=False)}") from None
        return self

    def parsed_options(self) -> BaseModel:
        return get_importer(self.importer).Options.model_validate(self.options)


class StudyMetadata(BaseModel):
    study_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{1,39}$")
    study_name: str = Field(min_length=1, max_length=200)
    target_condition: str | None = Field(None, max_length=500)
    protocol_type: str | None = Field(None, max_length=200)
    modalities: list[str] = []
    description: str | None = Field(None, max_length=4000)
    free_form_patient_ids: bool = Field(
        False, description="Accept any patient ID; otherwise only IMO-xxx-yyy IDs are read"
    )


class StudyManifest(StudyMetadata):
    files: list[FileEntry] = []
    new_concepts: list[NewConcept] = []

    # One workbook may be listed twice with different importers (clinical sheet plus mass-spec sheets).
    @model_validator(mode="after")
    def _unique_placeholders(self) -> StudyManifest:
        placeholders = [c.placeholder_id for c in self.new_concepts]
        if len(set(placeholders)) != len(placeholders):
            raise ValueError("Two new concepts share a placeholder id.")
        return self
