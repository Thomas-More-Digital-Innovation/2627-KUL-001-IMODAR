"""Import one study from the command line, for testing importers without the UI.

    uv run python -m imodar.ingest.import_study manifest.json file1.xlsx [file2 ...] [--dry-run]

Files get ids 1, 2, ... in the order given; the manifest refers to them by those ids.
Pass --create to start an empty warehouse when none exists.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .. import config
from .manifest import StudyManifest
from .merge import SourceFile, create_empty, parse_study, write_study
from .values import IngestError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("files", nargs="*", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--create", action="store_true", help="create an empty warehouse if missing")
    parser.add_argument("--warehouse", type=Path, default=config.DB_PATH)
    args = parser.parse_args(argv)

    if args.create and not args.warehouse.exists():
        args.warehouse.parent.mkdir(parents=True, exist_ok=True)
        create_empty(args.warehouse)
    manifest = StudyManifest.model_validate(json.loads(args.manifest.read_text()))
    files = {i: SourceFile(i, path.name, path) for i, path in enumerate(args.files, 1)}
    try:
        parsed = parse_study(manifest, files, args.warehouse)
        for entry in parsed.log:
            print(f"  {entry.level:<5} {entry.file_name}: {entry.text}")
        for table, count in parsed.counts().items():
            print(f"  {table:<28} {count:>7} rows")
        if not args.dry_run:
            write_study(parsed, args.warehouse)
            print(f"Imported {manifest.study_id}.")
    except IngestError as error:
        print(f"Import failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
