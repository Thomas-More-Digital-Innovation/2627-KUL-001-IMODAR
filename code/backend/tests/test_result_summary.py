import pandas as pd

from imodar.result_summary import summarize_result


def _parse_markdown_table(md: str) -> list[dict[str, str]]:
    table_lines = [line.strip() for line in md.splitlines() if line.strip().startswith("|")]
    headers = [cell.strip() for cell in table_lines[0].strip("|").split("|")]
    rows: list[dict[str, str]] = []
    for line in table_lines[2:]:
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        rows.append(dict(zip(headers, cells, strict=True)))
    return rows


def _make_survival_df() -> pd.DataFrame:
    specs = [
        ("IMO-001", "Control", 22, 10.0, 1.0, 11),
        ("IMO-001", "Treated", 24, 20.0, 1.0, 6),
        ("IMO-002", "Control", 20, 5.0, 2.0, 15),
        ("IMO-002", "Treated", 26, 30.0, 0.5, 13),
    ]
    records: list[dict[str, object]] = []
    pid = 1
    for study_id, group_label, count, start, step, n_events in specs:
        for idx in range(count):
            records.append(
                {
                    "person_id": pid,
                    "study_id": study_id,
                    "time_months": start + idx * step,
                    "event": 1 if idx < n_events else 0,
                    "group_label": group_label,
                }
            )
            pid += 1
    return pd.DataFrame(records)


def test_survival_df_summarises_all_rows_and_groups() -> None:
    df = _make_survival_df()
    assert len(df) == 92

    summary = summarize_result(df)
    assert summary.splitlines()[0] == "Computed over all 92 rows."

    rows = _parse_markdown_table(summary)
    assert len(rows) == 4
    by_key = {(r["study_id"], r["group_label"]): r for r in rows}

    assert list(by_key.keys()) == [
        ("IMO-001", "Control"),
        ("IMO-001", "Treated"),
        ("IMO-002", "Control"),
        ("IMO-002", "Treated"),
    ]

    expected = {
        ("IMO-001", "Control"): ("22", "20.50", "11", "50.00%"),
        ("IMO-001", "Treated"): ("24", "31.50", "6", "25.00%"),
        ("IMO-002", "Control"): ("20", "24.00", "15", "75.00%"),
        ("IMO-002", "Treated"): ("26", "36.25", "13", "50.00%"),
    }
    for key, (exp_n, exp_median, exp_ones, exp_pct) in expected.items():
        row = by_key[key]
        assert row["rows"] == exp_n
        assert row["distinct persons"] == exp_n
        assert row["time_months n"] == exp_n
        assert row["time_months median"] == exp_median
        assert row["event =1"] == exp_ones
        assert row["event %"] == exp_pct


def test_binary_column_count_and_percentage_with_nulls() -> None:
    df = pd.DataFrame(
        {
            "arm": ["A", "A", "A", "A", "A", "B", "B", "B"],
            "relapse": [1.0, 1.0, 0.0, 0.0, None, 0.0, 0.0, 0.0],
        }
    )

    summary = summarize_result(df)
    rows = {r["arm"]: r for r in _parse_markdown_table(summary)}

    assert rows["A"]["relapse =1"] == "2"
    assert rows["A"]["relapse %"] == "50.00%"
    assert rows["B"]["relapse =1"] == "0"
    assert rows["B"]["relapse %"] == "0.00%"


def test_identifier_columns_excluded_except_study_id() -> None:
    df = pd.DataFrame(
        {
            "person_id": [1, 1, 2, 3],
            "study_id": ["S1", "S1", "S1", "S2"],
            "person_source_value": ["P1", "P1", "P2", "P3"],
            "specimen_source_value": ["SP1", "SP2", "SP3", "SP4"],
            "patient_source_value": ["PT1", "PT1", "PT2", "PT3"],
            "series_uid": ["SER1", "SER2", "SER3", "SER4"],
            "study_uid": ["STU1", "STU1", "STU1", "STU2"],
            "measurement_id": [101, 102, 103, 104],
            "concept_id": [3000, 3000, 3001, 3001],
            "biomarker": [10.0, 20.0, 30.0, 40.0],
        }
    )

    summary = summarize_result(df)
    for excluded in (
        "person_id",
        "person_source_value",
        "specimen_source_value",
        "patient_source_value",
        "series_uid",
        "study_uid",
        "measurement_id",
        "concept_id",
    ):
        assert excluded not in summary

    rows = {r["study_id"]: r for r in _parse_markdown_table(summary)}
    assert set(rows.keys()) == {"S1", "S2"}
    assert rows["S1"]["rows"] == "3"
    assert rows["S1"]["distinct persons"] == "2"
    assert rows["S1"]["biomarker median"] == "20.00"
    assert rows["S2"]["biomarker sd"] == "—"


def test_high_cardinality_string_excluded_as_identifier() -> None:
    df = pd.DataFrame(
        {
            "cohort": ["A", "B"] * 25,
            "sample_code": [f"SMP-{i:03d}" for i in range(50)],
            "value": [float(i) for i in range(50)],
        }
    )

    summary = summarize_result(df)
    assert "sample_code" not in summary

    rows = {r["cohort"]: r for r in _parse_markdown_table(summary)}
    assert set(rows.keys()) == {"A", "B"}
    assert rows["A"]["rows"] == "25"
    assert rows["B"]["rows"] == "25"


def test_small_distinct_string_column_not_treated_as_identifier() -> None:
    df = pd.DataFrame({"site": [f"Site-{i:02d}" for i in range(10)], "score": list(range(10))})
    summary = summarize_result(df)
    rows = _parse_markdown_table(summary)
    assert len(rows) == 10
    assert rows[0]["site"] == "Site-00"


def test_no_numeric_columns_reports_counts_only() -> None:
    df = pd.DataFrame(
        {
            "person_id": [1, 1, 2, 3, 4],
            "study_id": ["S2", "S2", "S1", "S1", "S1"],
            "modality": ["CT", "CT", "MRI", "MRI", None],
        }
    )

    summary = summarize_result(df)
    assert summary.splitlines()[0] == "Computed over all 5 rows."
    rows = _parse_markdown_table(summary)
    assert list(rows[0].keys()) == ["study_id", "modality", "rows", "distinct persons"]

    by_key = {(r["study_id"], r["modality"]): r for r in rows}
    assert by_key[("S1", "(missing)")]["rows"] == "1"
    assert by_key[("S1", "MRI")]["rows"] == "2"
    assert by_key[("S2", "CT")]["rows"] == "2"
    assert by_key[("S2", "CT")]["distinct persons"] == "1"


def test_too_many_groups_falls_back_to_overall() -> None:
    df = pd.DataFrame(
        {
            "study_id": [f"S{i % 8}" for i in range(64)],
            "cohort": [f"C{i // 8}" for i in range(64)],
            "value": [float(i) for i in range(64)],
        }
    )

    summary = summarize_result(df, max_groups=20)
    lines = summary.splitlines()
    assert lines[0] == "Computed over all 64 rows."
    assert "skipped" in lines[1].lower()
    assert "64" in lines[1]

    rows = _parse_markdown_table(summary)
    assert len(rows) == 1
    assert "study_id" not in rows[0]
    assert "cohort" not in rows[0]
    assert rows[0]["rows"] == "64"
    assert rows[0]["value n"] == "64"
    assert rows[0]["value median"] == "31.50"


def test_many_numeric_columns_split_into_separate_tables() -> None:
    df = pd.DataFrame(
        {
            "study_id": ["S1", "S1", "S2", "S2"],
            "age": [50.0, 60.0, 70.0, 80.0],
            "bmi": [22.0, 26.0, 24.0, 28.0],
        }
    )

    summary = summarize_result(df)
    assert "### age" in summary
    assert "### bmi" in summary
    assert "age median" in summary
    assert "bmi median" in summary


def test_bool_and_categorical_grouping_with_missing_values() -> None:
    df = pd.DataFrame(
        {
            "flag": pd.Series([True, False, pd.NA, True], dtype="boolean"),
            "stage": pd.Categorical(["II", "I", None, "II"], categories=["I", "II", "III"]),
            "score": [10.0, 20.0, None, 30.0],
        }
    )

    summary = summarize_result(df)
    rows = _parse_markdown_table(summary)
    assert len(rows) == 3
    by_key = {(r["flag"], r["stage"]): r for r in rows}
    assert by_key[("(missing)", "(missing)")]["score n"] == "0"
    assert by_key[("(missing)", "(missing)")]["score median"] == "—"
    assert by_key[("True", "II")]["score mean"] == "20.00"


def test_empty_dataframe() -> None:
    assert summarize_result(pd.DataFrame()) == "Computed over all 0 rows."
    typed_empty = pd.DataFrame(columns=["person_id", "study_id", "time_months", "event"])
    assert summarize_result(typed_empty) == "Computed over all 0 rows."
