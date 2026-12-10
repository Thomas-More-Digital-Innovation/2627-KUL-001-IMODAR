"""Write-once storage for uploaded study files."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from .. import config
from .importers import allowed_extensions
from .values import IngestError

_UNSAFE = re.compile(r"[^A-Za-z0-9._ ()-]+")
CHUNK = 1024 * 1024


@dataclass(frozen=True)
class StoredFile:
    file_name: str
    stored_name: str
    sha256: str
    size_bytes: int


class UnsupportedFile(IngestError):
    pass


class FileTooLarge(IngestError):
    pass


def safe_name(name: str) -> str:
    cleaned = _UNSAFE.sub("_", Path(name).name).strip(" .")
    return cleaned[-120:] or "upload"


def study_dir(study_id: str, root: Path | None = None) -> Path:
    # study_id is validated against a strict pattern, so it is safe as a directory name.
    return (root or config.SOURCES_DIR) / study_id


def path_of(study_id: str, stored_name: str, root: Path | None = None) -> Path:
    return study_dir(study_id, root) / stored_name


def store(study_id: str, name: str, stream: BinaryIO, root: Path | None = None) -> StoredFile:
    """Stream a study upload to disk, hashing it; an existing file is never replaced."""
    file_name = safe_name(name)
    if Path(file_name).suffix.lower() not in allowed_extensions():
        raise UnsupportedFile(f"{file_name}: no importer reads this file type.")
    return _write_once(study_dir(study_id, root), file_name, stream, config.MAX_UPLOAD_MB)


def store_vocabulary(name: str, stream: BinaryIO) -> StoredFile:
    """Keep an Athena download until it has been loaded."""
    file_name = safe_name(name)
    if Path(file_name).suffix.lower() != ".zip":
        raise UnsupportedFile(f"{file_name}: upload the .zip from athena.ohdsi.org.")
    return _write_once(config.VOCABULARY_DIR, file_name, stream, config.MAX_VOCAB_UPLOAD_MB)


def _write_once(directory: Path, file_name: str, stream: BinaryIO, limit_mb: int) -> StoredFile:
    directory.mkdir(parents=True, exist_ok=True)
    limit = limit_mb * 1024 * 1024
    digest, size = hashlib.sha256(), 0
    handle, temporary = tempfile.mkstemp(dir=directory, prefix=".upload-")
    try:
        with os.fdopen(handle, "wb") as out:
            while chunk := stream.read(CHUNK):
                size += len(chunk)
                if size > limit:
                    raise FileTooLarge(f"{file_name}: larger than {limit_mb} MB.")
                digest.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        stored_name = f"{digest.hexdigest()[:16]}_{file_name}"
        try:
            os.link(temporary, directory / stored_name)  # Fails instead of overwriting.
        except FileExistsError:
            raise IngestError(f"{file_name}: this file was already uploaded.") from None
        os.chmod(directory / stored_name, 0o440)
        return StoredFile(file_name, stored_name, digest.hexdigest(), size)
    finally:
        Path(temporary).unlink(missing_ok=True)


def discard(study_id: str, stored_name: str, root: Path | None = None) -> None:
    """Remove a file of an import that never reached the warehouse."""
    path_of(study_id, stored_name, root).unlink(missing_ok=True)


def discard_study(study_id: str, root: Path | None = None) -> None:
    """Remove every uploaded file of a study that was deleted."""
    shutil.rmtree(study_dir(study_id, root), ignore_errors=True)
