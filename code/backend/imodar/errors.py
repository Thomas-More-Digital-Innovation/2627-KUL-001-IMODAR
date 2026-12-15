"""Safe classification and formatting for warehouse query execution errors."""

from __future__ import annotations

import re
from typing import Literal

from . import access
from .access import AccessScope

ErrorKind = Literal["binder", "catalog", "parser", "conversion", "timeout", "out_of_memory", "other"]

MAX_RETRY_HINT_CHARS = 300

_USER_MESSAGES: dict[ErrorKind, str] = {
    "binder": "The query referred to a column or table that does not exist.",
    "catalog": "The query referred to a table or view that does not exist.",
    "parser": "The generated query had a syntax error and could not be parsed.",
    "conversion": "The query encountered a data type or value conversion error.",
    "timeout": "The query took too long and was cancelled.",
    "out_of_memory": "The query exceeded the available memory limit.",
    "other": "The query could not be executed.",
}

_MESSAGE_TO_KIND: dict[str, ErrorKind] = {msg: kind for kind, msg in _USER_MESSAGES.items()}

_CATEGORY_KIND: dict[str, ErrorKind] = {
    "binder error": "binder",
    "catalog error": "catalog",
    "parser error": "parser",
    "syntax error": "parser",
    "conversion error": "conversion",
    "invalid type error": "conversion",
    "type mismatch error": "conversion",
    "type error": "conversion",
    "out of range error": "conversion",
    "invalid input error": "conversion",
    "interrupt error": "timeout",
    "out of memory error": "out_of_memory",
}

_EXCEPTION_KIND: dict[str, ErrorKind] = {
    **_CATEGORY_KIND,
    "binderexception": "binder",
    "catalogexception": "catalog",
    "parserexception": "parser",
    "syntaxexception": "parser",
    "parseerror": "parser",
    "conversionexception": "conversion",
    "invalidtypeexception": "conversion",
    "typemismatchexception": "conversion",
    "outofrangeexception": "conversion",
    "invalidinputexception": "conversion",
    "dataerror": "conversion",
    "interruptexception": "timeout",
    "timeouterror": "timeout",
    "outofmemoryexception": "out_of_memory",
    "memoryerror": "out_of_memory",
}

# Only schema/syntax errors may include a scrubbed detail line in the LLM retry prompt;
# runtime errors such as ConversionException can embed participant cell values.
_HINT_CLASSES: frozenset[ErrorKind] = frozenset({"binder", "catalog", "parser"})

_EXCEPTION_NAME = re.compile(r"^(?:[A-Z][A-Za-z]{0,40})?(?:Exception|Error)$")
_LINE_PREFIX = re.compile(r"^\s*LINE(?:\s+\d+\s*:|\s+)", re.IGNORECASE)
_INLINE_LINE_TAIL = re.compile(r"\bLINE\s+\d+\s*:.*$", re.IGNORECASE)
_CARET_LINE = re.compile(r"^\s*\^[\s^]*$")

_SCRUB_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Remove URLs before Unix paths so scheme+host are not left behind.
    re.compile(r'"[A-Za-z][A-Za-z0-9+.-]*://[^"\n]+"'),
    re.compile(r"'[A-Za-z][A-Za-z0-9+.-]*://[^'\n]+'"),
    re.compile(r"""[A-Za-z][A-Za-z0-9+.-]*://[^\s)\]}'"`,;]+"""),
    # Windows drive and UNC paths.
    re.compile(r'"[A-Za-z]:[\\/][^"\n]+"'),
    re.compile(r"'[A-Za-z]:[\\/][^'\n]+'"),
    re.compile(r"""(?:^|(?<=[\s(\[{:=,]))[A-Za-z]:[\\/][^\s)\]}'"`,;]+"""),
    re.compile(r'"\\\\[^"\n]+"'),
    re.compile(r"'\\\\[^'\n]+'"),
    re.compile(r"""(?:^|(?<=[\s(\[{:=,]))\\\\[^\s)\]}'"`,;]+"""),
    # Unix absolute and relative-traversal paths without stripping unit ratios like mg/L.
    re.compile(r'"(?:\.{1,2})?/[^"\n]+"'),
    re.compile(r"'(?:\.{1,2})?/[^'\n]+'"),
    re.compile(r"""(?:^|(?<=[\s(\[{:=,]))(?:\.{1,2})?/[^\s)\]}'"`,;]+"""),
)


def classify(error: str | None) -> ErrorKind:
    """Classify a raw warehouse error string by its leading exception name or DuckDB category."""
    if not error:
        return "other"
    text = error.strip()
    if not text:
        return "other"
    if text in _MESSAGE_TO_KIND:
        return _MESSAGE_TO_KIND[text]
    if text.lower().startswith("query exceeded timeout"):
        return "timeout"

    head, sep, rest = text.partition(":")
    head_clean = head.strip()
    if kind := _EXCEPTION_KIND.get(head_clean.lower()):
        return kind

    if sep and _EXCEPTION_NAME.match(head_clean):
        sub_head, sub_sep, _ = rest.lstrip().partition(":")
        if sub_sep and (sub_kind := _CATEGORY_KIND.get(sub_head.strip().lower())):
            return sub_kind

    return "other"


def error_class(error: str | None) -> str:
    """Return a short, safe error label for server-side logs.

    Guarantees:
    - Never echoes SQL, filesystem paths, URLs, or participant data values.
    - Returns only a recognized leading exception identifier (e.g. ``BinderException``)
      or a fixed category label (e.g. ``timeout``, ``other``).
    """
    if not error:
        return "other"
    text = error.strip()
    if not text:
        return "other"
    head, sep, _ = text.partition(":")
    head_clean = head.strip()
    if sep and _EXCEPTION_NAME.match(head_clean):
        return head_clean
    return classify(text)


def user_message(error: str | None) -> str:
    """Map a warehouse error to a fixed client-safe message.

    Guarantees:
    - Never echoes raw database error text, internal paths, hosts, SQL, policy values,
      or participant data to clients.
    - Always returns one of the fixed per-class messages defined in this module.
    - Idempotent when passed an already-mapped fixed message.
    """
    return _USER_MESSAGES[classify(error)]


def _first_detail_line(text: str) -> str:
    for line in text.splitlines():
        if _LINE_PREFIX.match(line) or _CARET_LINE.match(line):
            continue
        cleaned = _INLINE_LINE_TAIL.sub("", line)
        for pattern in _SCRUB_PATTERNS:
            cleaned = pattern.sub("", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if cleaned:
            return cleaned
    return ""


def retry_hint(error: str | None, scope: AccessScope | None) -> str:
    """Build a bounded diagnostic hint for the LLM planner retry prompt.

    Guarantees:
    - Always starts with the fixed error-class message.
    - Only Binder, Catalog, and Parser errors include a scrubbed detail line; all other
      classes (including Conversion/type, timeout, out-of-memory, and unknown errors)
      return the fixed message only, preventing participant values or engine internals
      from reaching the model.
    - For Binder, Catalog, and Parser errors, passes the text through ``access.redact``
      for ``scope``, drops ``LINE n:`` and caret lines, keeps only the first remaining
      line, strips filesystem paths and URLs, and truncates the total hint to at most
      300 characters.
    """
    kind = classify(error)
    base = _USER_MESSAGES[kind]
    if not error or kind not in _HINT_CLASSES or error.strip() in _MESSAGE_TO_KIND:
        return base

    scrubbed = access.redact(error, scope)
    detail = _first_detail_line(scrubbed)
    if not detail:
        return base

    combined = f"{base} {detail}"
    if len(combined) > MAX_RETRY_HINT_CHARS:
        return combined[: MAX_RETRY_HINT_CHARS - 3].rstrip() + "..."
    return combined
