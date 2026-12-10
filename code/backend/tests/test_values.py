"""Unit tests for value parsing and normalisation helpers."""

import pytest

from imodar.ingest.values import duration_in_months


@pytest.mark.parametrize(
    "value,unit,expected",
    [
        (365.25, "days", 12.0),
        (30, "d", 0.99),
        (60, "dagen", 1.97),
        (52, "weeks", 11.96),
        (4, "  Weken ", 0.92),
        (18.5, "maanden", 18.5),
        (6, "MONTHS", 6.0),
        (2.5, "years", 30.0),
        (1, "jaar", 12.0),
        (10, "fortnights", None),
        (10, "", None),
        (10, "   ", None),
        (10, None, None),
    ],
)
def test_duration_in_months(value, unit, expected):
    assert duration_in_months(value, unit) == expected
