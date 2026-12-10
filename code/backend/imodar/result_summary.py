"""Deterministic query-result summaries computed over every row.

The synthesis model must never compute statistics itself or read a truncated
slice of rows; this module computes all counts and summary figures in Python
over the full DataFrame so the model only narrates verified numbers.
"""

from __future__ import annotations

import math

import pandas as pd

_IDENTIFIER_NAMES = frozenset(
    {
        "person_id",
        "person_source_value",
        "specimen_source_value",
        "patient_source_value",
        "series_uid",
        "study_uid",
    }
)
_MAX_COMBINED_STAT_COLS = 12
_MISSING_LABEL = "(missing)"
_CONTINUOUS_STATS = ("mean", "sd", "median", "Q1", "Q3", "min", "max")


def _fmt(value: float | int | None) -> str:
    if value is None or pd.isna(value):
        return "—"
    fval = float(value)
    if not math.isfinite(fval):
        return str(fval)
    rounded = round(fval, 2)
    return f"{0.0 if rounded == 0 else rounded:.2f}"


def _is_numeric(series: pd.Series) -> bool:
    return bool(pd.api.types.is_numeric_dtype(series) and not pd.api.types.is_bool_dtype(series))


def _is_grouping_dtype(series: pd.Series) -> bool:
    return bool(
        pd.api.types.is_bool_dtype(series)
        or pd.api.types.is_string_dtype(series)
        or pd.api.types.is_object_dtype(series)
        or isinstance(series.dtype, pd.CategoricalDtype)
    )


def _is_identifier_name(col: str) -> bool:
    lower = col.lower()
    return lower in _IDENTIFIER_NAMES or (lower.endswith("_id") and lower != "study_id")


def _is_binary(series: pd.Series) -> bool:
    non_null = series.dropna()
    return not non_null.empty and set(non_null.unique()).issubset({0, 1})


def _normalize_group_col(series: pd.Series) -> pd.Series:
    as_obj = series.astype(object)
    return as_obj.where(as_obj.notna(), _MISSING_LABEL).astype(str)


def _classify_columns(df: pd.DataFrame, max_groups: int) -> tuple[list[str], list[tuple[str, bool]], str | None]:
    n_rows = len(df)
    person_col = next((c for c in df.columns if c.lower() == "person_id"), None)
    group_cols: list[str] = []
    numeric_specs: list[tuple[str, bool]] = []

    for col in df.columns:
        if _is_identifier_name(col):
            continue
        series = df[col]
        is_study_id = col.lower() == "study_id"
        if _is_numeric(series) and not is_study_id:
            numeric_specs.append((col, _is_binary(series)))
        elif is_study_id or _is_grouping_dtype(series):
            n_unique = int(series.nunique(dropna=True))
            if n_unique > 0.5 * n_rows and n_unique > 20:
                continue
            if n_unique <= max_groups:
                group_cols.append(col)

    return group_cols, numeric_specs, person_col


def _column_stats(series: pd.Series, col: str, binary: bool) -> dict[str, int | str]:
    non_null = series.dropna()
    n = len(non_null)
    if binary:
        ones = int((non_null == 1).sum())
        pct = f"{_fmt(ones / n * 100)}%" if n else _fmt(None)
        return {f"{col} =1": ones, f"{col} %": pct}
    if n == 0:
        return {f"{col} n": 0, **{f"{col} {stat}": _fmt(None) for stat in _CONTINUOUS_STATS}}
    values = (
        non_null.mean(),
        non_null.std(),
        non_null.median(),
        non_null.quantile(0.25),
        non_null.quantile(0.75),
        non_null.min(),
        non_null.max(),
    )
    return {f"{col} n": n, **{f"{col} {stat}": _fmt(val) for stat, val in zip(_CONTINUOUS_STATS, values, strict=True)}}


def _build_table(
    groups: list[tuple[tuple[str, ...], pd.DataFrame]],
    group_cols: list[str],
    person_col: str | None,
    numeric_specs: list[tuple[str, bool]],
) -> str:
    records: list[dict[str, int | str]] = []
    for key, sub in groups:
        row: dict[str, int | str] = dict(zip(group_cols, key, strict=True))
        row["rows"] = len(sub)
        if person_col is not None:
            row["distinct persons"] = int(sub[person_col].nunique(dropna=True))
        for col, binary in numeric_specs:
            row.update(_column_stats(sub[col], col, binary))
        records.append(row)
    return pd.DataFrame(records).to_markdown(index=False, disable_numparse=True)


def summarize_result(df: pd.DataFrame, max_groups: int = 50) -> str:
    """Markdown summary of a query result, computed over every row."""
    if df.empty:
        return "Computed over all 0 rows."

    group_cols, numeric_specs, person_col = _classify_columns(df, max_groups)
    header = [f"Computed over all {len(df)} rows."]

    if group_cols:
        keys = [_normalize_group_col(df[col]) for col in group_cols]
        grouped = df.groupby(keys, sort=True, dropna=False)
        if grouped.ngroups > max_groups:
            header.append(
                f"Grouping by {', '.join(group_cols)} was skipped because there were {grouped.ngroups} groups."
            )
            group_cols = []
            groups: list[tuple[tuple[str, ...], pd.DataFrame]] = [((), df)]
        else:
            groups = [(key if isinstance(key, tuple) else (key,), sub) for key, sub in grouped]
    else:
        groups = [((), df)]

    total_stat_cols = sum(2 if binary else 8 for _, binary in numeric_specs)
    if total_stat_cols <= _MAX_COMBINED_STAT_COLS or len(numeric_specs) <= 1:
        tables = [_build_table(groups, group_cols, person_col, numeric_specs)]
    else:
        tables = [
            f"### {col}\n\n{_build_table(groups, group_cols, person_col, [(col, binary)])}"
            for col, binary in numeric_specs
        ]

    return "\n\n".join(["\n".join(header), *tables])
