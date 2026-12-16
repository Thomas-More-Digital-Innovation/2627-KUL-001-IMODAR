"""Result columns are labelled with the warehouse columns they are computed from, traced from the SQL."""

import pytest

from imodar.api.mapping import _table
from imodar.engine import ExecResult
from imodar.guard import validate


@pytest.mark.parametrize(
    "sql,expected",
    [
        (
            "SELECT person_id AS patient, age_years * 12 AS age_months FROM omop.person",
            [["omop.person.person_id"], ["omop.person.age_years"]],
        ),
        (
            "SELECT study_id, MEDIAN(age_years) AS median_age, COUNT(*) AS n FROM omop.person GROUP BY study_id",
            [["omop.person.study_id"], ["omop.person.age_years"], []],
        ),
        (
            "WITH ranked AS (SELECT p.person_id, s.study_name FROM omop.person p JOIN catalog.studies s USING (study_id))"
            " SELECT person_id, study_name AS label, 1 AS event FROM ranked",
            [["omop.person.person_id"], ["catalog.studies.study_name"], []],
        ),
        (
            "SELECT * FROM catalog.studies",
            [
                ["catalog.studies.study_id"],
                ["catalog.studies.study_name"],
                ["catalog.studies.n_participants"],
                ["catalog.studies.modalities"],
                ["catalog.studies.has_data"],
            ],
        ),
    ],
)
def test_guard_traces_each_result_column_to_its_sources(warehouse, sql, expected):
    report = validate(sql, warehouse.schema, set())
    assert report.ok, report.errors
    assert report.column_sources == expected


def test_table_omits_sources_that_do_not_line_up_with_the_columns(warehouse):
    result: ExecResult = warehouse.execute("SELECT person_id, age_years FROM omop.person")
    assert _table(result, [["omop.person.person_id"]]).column_sources == []
    sources = [["omop.person.person_id"], ["omop.person.age_years"]]
    assert _table(result, sources).column_sources == sources
