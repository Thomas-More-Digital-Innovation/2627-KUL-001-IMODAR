"""Registry of importers; every module in this package is scanned, so a new data type is one new file."""

from __future__ import annotations

import importlib
import inspect
import pkgutil
from functools import cache

from ..importer import Importer


@cache
def _builtin() -> dict[str, Importer]:
    found: dict[str, Importer] = {}
    for module_info in pkgutil.iter_modules(__path__):
        module = importlib.import_module(f"{__name__}.{module_info.name}")
        for _, cls in inspect.getmembers(module, inspect.isclass):
            if issubclass(cls, Importer) and not inspect.isabstract(cls) and cls.__module__ == module.__name__:
                _add(found, cls)
    return found


_extra: dict[str, Importer] = {}


def _add(registry: dict[str, Importer], cls: type[Importer]) -> None:
    if cls.key in registry:
        raise RuntimeError(f"Two importers use the key '{cls.key}'.")
    registry[cls.key] = cls()


def register(cls: type[Importer]) -> type[Importer]:
    """Register an importer that lives outside this package (usable as a class decorator)."""
    if cls.key in _builtin():
        raise RuntimeError(f"Two importers use the key '{cls.key}'.")
    _add(_extra, cls)
    return cls


def unregister(key: str) -> None:
    _extra.pop(key, None)


def importers() -> dict[str, Importer]:
    return {**_builtin(), **_extra}


def get_importer(key: str) -> Importer | None:
    return importers().get(key)


def allowed_extensions() -> set[str]:
    return {ext for importer in importers().values() for ext in importer.extensions}
