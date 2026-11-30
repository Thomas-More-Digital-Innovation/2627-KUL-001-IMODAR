"""Binary files (microscopy, reads, documents) that are registered in the catalog but not queryable."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field

from ..context import ImportContext
from ..importer import FilePreview, Importer


class RawAssetOptions(BaseModel):
    asset_type: str = Field("raw_asset", description="Kind of asset, such as microscopy_image or fastq_reads")
    note: str | None = Field(None, description="Shown in the catalog next to the file")


class RawAssetImporter(Importer):
    key = "raw_asset"
    label = "Raw asset (catalog only)"
    description = "Registers the file in the catalog; its contents are not queryable."
    extensions = (".czi", ".fastq", ".fq", ".tif", ".tiff", ".svs", ".ndpi", ".pdf", ".zip")
    Options = RawAssetOptions

    def preview(self, path: Path) -> FilePreview:
        return FilePreview()

    def parse(self, ctx: ImportContext, path: Path, options: RawAssetOptions) -> dict | None:
        if path.suffix.lower() not in (".fastq", ".fq"):
            return None
        reads = total = 0
        with path.open(errors="replace") as handle:
            for i, line in enumerate(handle):
                if i % 4 == 1:
                    reads += 1
                    total += len(line.strip())
        return {"n_reads": reads, "mean_read_length": round(total / reads, 1) if reads else None}
