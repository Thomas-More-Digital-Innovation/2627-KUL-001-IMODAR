"""The Cancer Imaging Archive (TCIA) collection metadata exported as JSON."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, Field

from ..context import ImportContext
from ..importer import FilePreview, Importer, widget
from ..values import IngestError, text, to_date

SERIES_FIELDS = {
    "series_uid": "SeriesInstanceUID",
    "study_uid": "StudyInstanceUID",
    "modality": "Modality",
    "body_part": "BodyPartExamined",
    "image_count": "ImageCount",
    "file_size_bytes": "FileSize",
    "manufacturer": "Manufacturer",
    "manufacturer_model": "ManufacturerModelName",
    "series_description": "SeriesDescription",
    "protocol_name": "ProtocolName",
}


class TciaOptions(BaseModel):
    condition_id: int | None = Field(
        None, description="Diagnosis shared by every patient in the collection", json_schema_extra=widget("concept")
    )


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise IngestError(f"{path.name}: not valid JSON.") from error
    if not isinstance(data, dict):
        raise IngestError(f"{path.name}: expected an object with 'studies' and 'series'.")
    return data


class TciaImporter(Importer):
    key = "tcia_archive"
    label = "TCIA imaging collection"
    description = "JSON with the 'studies' and 'series' of a TCIA collection."
    extensions = (".json",)
    Options = TciaOptions

    def preview(self, path: Path) -> FilePreview:
        data = _load(path)
        return FilePreview(items=sorted({str(s.get("Modality")) for s in data.get("series", []) if s.get("Modality")}))

    def parse(self, ctx: ImportContext, path: Path, options: TciaOptions) -> dict:
        data = _load(path)
        studies, series = data.get("studies", []), data.get("series", [])
        study_dates = {}
        diagnosed: set[int] = set()
        for study in studies:
            source_id = text(study.get("PatientID"))
            if not source_id:
                continue
            person = ctx.person(source_id)
            sex = str(study.get("PatientSex") or "")
            if sex:
                ctx.set_gender(person, sex, sex)
            age = str(study.get("PatientAge") or "").strip().rstrip("Y").lstrip("0")
            if age.isdigit():
                person["age_years"], person["age_basis"] = float(age), "TCIA study demographics"
            date = to_date(study.get("StudyDate"))
            if study.get("StudyInstanceUID"):
                study_dates[study["StudyInstanceUID"]] = date
            if options.condition_id is not None and person["person_id"] not in diagnosed:
                diagnosed.add(person["person_id"])
                ctx.add_condition(
                    person["person_id"], options.condition_id, "TCIA collection", date, "Primary study diagnosis"
                )

        for item in series:
            source_id = text(item.get("PatientID"))
            if not source_id:
                continue
            fields = {column: item.get(key) for column, key in SERIES_FIELDS.items()}
            fields["study_date"] = to_date(item.get("StudyDate")) or study_dates.get(item.get("StudyInstanceUID"))
            ctx.add_radiology_series(ctx.person(source_id)["person_id"], source_id, **fields)

        if not studies and not series:
            raise IngestError(f"{path.name}: no studies or series found.")
        ctx.log(path.name, f"TCIA archive: {len(studies)} patient studies, {len(series)} radiology series", "INFO")
        return {"n_studies": len(studies), "n_series": len(series)}
