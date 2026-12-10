"""Mapping suggestions: rules first, then concept search, then a review by the local model.

Suggestions only pre-fill the mapping form; the admin reviews and saves them, and the import itself
stays deterministic.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ...llm import OllamaClient
from .candidates import Candidate, CandidateFinder, Source


@dataclass
class FieldNote:
    """Why one column or analyte got its suggestion."""

    confidence: float
    source: Source
    reason: str
    alternatives: list[Candidate] = field(default_factory=list)


@dataclass
class Suggestion:
    options: dict
    notes: dict[str, FieldNote] = field(default_factory=dict)


@dataclass
class Suggester:
    finder: CandidateFinder
    llm: OllamaClient | None = None
    # Raw value -> normalised value, as approved in earlier imports.
    value_memory: dict[str, str] = field(default_factory=dict)

    def remembered_values(self, values: list[str]) -> dict[str, str]:
        return {value: self.value_memory[value] for value in values if value in self.value_memory}
