from __future__ import annotations

import io
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pandas as pd

"""
Bronze-stage CSV cleaning helpers.

This module contains small utilities used by the pipeline to normalize raw landing CSVs
before they are written to Bronze. The functions are intentionally conservative:
they fix a few known ingestion issues and avoid "smart" transformations that might
silently change meaning.

Main responsibilities
---------------------
- Repair a specific "missing delimiter" defect for known tables (stream-based fix).
- Apply NA overrides (table-wide, per-column, and common Date/Time sentinels).
- Build a timestamp column from a `time_profile` configuration.
- Enforce "hard" timestamp validity rules (sentinel strings, min/max bounds).

These helpers are typically called from the Bronze CLI / ops layer.
"""


# --- Special fixer for a known missing delimiter pair (from your original helper) ---
def repair_missing_delimiter_stream(
    path: Path,
    expected_cols: list[str],
    merge_between: tuple[str, str],
    sep: str = ";",
    split_regex: str = r"\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"
    r"\s+([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*$",
    encoding: str = "utf-8-sig",
    skiprows: int = 0,
) -> io.StringIO:
    """Repair a known "missing delimiter" defect and return a read-ready text stream.

    Some landing CSVs are known to occasionally miss a delimiter between two numeric
    columns, resulting in one merged cell and one fewer column than expected.

    This function:
    - reads the file line-by-line (streaming)
    - corrects the header if it contains one fewer column than expected
    - for data rows with exactly one missing column, attempts to split the merged
      cell at `left_pos` into two numeric values using `split_regex`
    - returns an in-memory `StringIO` stream suitable for passing to CSV readers

    Parameters
    ----------
    path:
        Path to the landing CSV file.
    expected_cols:
        Full expected column list for the table (used to detect "one missing column").
    merge_between:
        Pair of column names (left, right) where the delimiter is known to be missing.
        The function locates the split position using the index of the left column.
    sep:
        CSV delimiter used in the file (default ';').
    split_regex:
        Regex that splits a single merged cell into two numeric groups.
        The default expects two numbers separated by whitespace.
    encoding:
        File encoding (default 'utf-8-sig' to tolerate BOM).
    skiprows:
        Number of initial rows to skip before processing the header.

    Returns
    -------
    io.StringIO
        A text stream containing the repaired CSV content.
    """
    left, right = merge_between
    left_pos = expected_cols.index(left)
    n_expected = len(expected_cols)
    rx = re.compile(split_regex)
    buf = io.StringIO()
    with path.open("r", encoding=encoding, newline="") as f:
        for _ in range(skiprows):
            next(f, None)

        # Header line: if it's short by one column, expand at the left_pos.
        header = next(f, "")
        parts = header.rstrip("\r\n").split(sep)
        if len(parts) == n_expected - 1:
            parts[left_pos : left_pos + 1] = [left, right]
        buf.write(sep.join(h.strip() for h in parts) + "\n")

        # Data lines: if short by one, attempt numeric split at left_pos.
        for raw in f:
            row = raw.rstrip("\r\n")
            cells = row.split(sep)
            if len(cells) == n_expected - 1 and 0 <= left_pos < len(cells):
                m = rx.match(cells[left_pos])
                if m:
                    cells[left_pos : left_pos + 1] = [m.group(1), m.group(2)]
            buf.write(sep.join(cells) + "\n")

    buf.seek(0)
    return buf


# --- NA handling ---
def _to_list(x) -> list:
    """Normalize scalars/None/iterables into a list; treat strings as scalars.

    This helper is used to normalize configuration values into a form suitable for
    `Series.replace(...)`. It accepts:
    - None -> []
    - list/tuple/set -> list(x)
    - str -> [str] (strings are iterables, but should be treated as scalar tokens)
    - everything else -> [x]

    Returns
    -------
    list
        Normalized list of tokens.
    """
    if x is None:
        return []
    if isinstance(x, (list, tuple, set)):
        return list(x)
    if isinstance(x, str):
        return [x]
    return [x]


def apply_na_overrides(
    df: pd.DataFrame,
    na_globals: Iterable = (),
    na_values: Iterable | None = None,
    na_values_by_column: dict[str, Any] | None = None,
    null_dates: Iterable | None = None,
    null_times: Iterable | None = None,
) -> pd.DataFrame:
    """Replace configured sentinel values with pandas NA.

    This is used early in ingestion to standardize missing values before further
    parsing (especially timestamp composition).

    Supported override types
    ------------------------
    - `na_values`: table-wide tokens replaced in all columns
    - `na_values_by_column`: per-column tokens replaced only for that column
    - `null_dates` / `null_times`: sentinels applied to "Date" / "Time" columns
      before `build_timestamp()` composes a timestamp

    Notes
    -----
    `na_globals` is accepted for backwards compatibility but currently unused.

    Parameters
    ----------
    df:
        Input DataFrame.
    na_globals:
        Deprecated/unused placeholder for legacy configs.
    na_values:
        Table-wide NA tokens (applied to all columns).
    na_values_by_column:
        Dict mapping column name -> token(s) to mark as NA in that column.
    null_dates, null_times:
        Tokens considered "null" in the Date/Time columns.

    Returns
    -------
    pandas.DataFrame
        The input DataFrame with NA replacements applied (in-place modifications
        to the passed DataFrame).
    """
    # table-wide extra NA tokens (rare)
    for col in df.columns:
        vals = _to_list(na_values)
        if vals:
            df[col] = df[col].replace(vals, pd.NA)

    # column-specific numeric/string sentinels
    for col, vals in (na_values_by_column or {}).items():
        if col in df.columns:
            df[col] = df[col].replace(_to_list(vals), pd.NA)

    # date/time sentinels before composing timestamp
    if "Date" in df.columns:
        nd = _to_list(null_dates)
        if nd:
            df["Date"] = df["Date"].replace(nd, pd.NA)
    if "Time" in df.columns:
        nt = _to_list(null_times)
        if nt:
            df["Time"] = df["Time"].replace(nt, pd.NA)

    return df


# --- Timestamp build from time_profile ---
def build_timestamp(df: pd.DataFrame, profile: dict[str, Any]) -> pd.DataFrame:
    """Create/normalize a timestamp column using a `time_profile` configuration.

    A time profile describes how timestamps are represented in a table. This function:
    - if `timestamp_out` already exists, coerces it to datetime and returns
    - otherwise composes a datetime from configured `time_columns`
      - two columns: (date_col, time_col) -> parse as datetime
      - one column: (date_col) + default_time -> parse as datetime
      - no usable columns: set timestamp column to NaT

    Parameters
    ----------
    df:
        Input DataFrame to modify.
    profile:
        Configuration mapping, typically loaded from `time_profiles.json`.
        Common keys:
        - timestamp_out: output column name (default "timestamp")
        - time_columns: list of column names (e.g. ["Date","Time"] or ["Date"])
        - datetime_format / date_format: parsing format strings (optional)
        - default_time: used when only a date column is present (default "00:00:00")
        - dayfirst / yearfirst: forwarded to pandas to_datetime
        - emit_has_time_flag: if True, add a boolean "has time-of-day" flag column
        - has_time_flag_name: name of that flag column (default "timestamp_has_time")

    Returns
    -------
    pandas.DataFrame
        The input DataFrame with a datetime column `timestamp_out` added/normalized.
        The DataFrame is modified in-place and also returned for convenience.
    """
    ts_out = profile.get("timestamp_out", "timestamp")
    if ts_out in df.columns:
        df[ts_out] = pd.to_datetime(df[ts_out], errors="coerce")
        return df

    cols = profile.get("time_columns", [])
    date_fmt = profile.get("date_format")
    dt_fmt = profile.get("datetime_format")
    default_time = profile.get("default_time", "00:00:00")

    if len(cols) >= 2 and all(c in df.columns for c in cols[:2]):
        composed = df[cols[0]].astype(str) + " " + df[cols[1]].astype(str)
        df[ts_out] = pd.to_datetime(
            composed,
            errors="coerce",
            format=dt_fmt,
            dayfirst=profile.get("dayfirst", False),
            yearfirst=profile.get("yearfirst", True),
        )
    elif len(cols) == 1 and cols[0] in df.columns:
        composed = df[cols[0]].astype(str) + " " + default_time
        df[ts_out] = pd.to_datetime(
            composed,
            errors="coerce",
            format=f"{date_fmt} %H:%M:%S",
            dayfirst=profile.get("dayfirst", False),
            yearfirst=profile.get("yearfirst", True),
        )
    else:
        df[ts_out] = pd.NaT

    # Optional flag to indicate whether time-of-day was present
    if profile.get("emit_has_time_flag"):
        df[profile.get("has_time_flag_name", "timestamp_has_time")] = bool(len(cols) >= 2)

    return df


# --- Timestamp hard rules (global + overrides) ---
def apply_timestamp_rules(df: pd.DataFrame, ts_col: str, rules: dict[str, Any], table_name: str) -> pd.DataFrame:
    """Apply "hard" timestamp validity rules to a timestamp column.

    This function is meant as a last defensive layer after timestamp parsing. It:
    - coerces the timestamp column to datetime (errors -> NaT)
    - masks sentinel patterns (e.g. string prefixes like "1899-12-30")
    - optionally enforces absolute minimum timestamp (`min`)
    - optionally enforces a maximum relative to "now" (`max_relative_now_days`)

    Rules format
    -----------
    The `rules` mapping typically comes from `timestamp_rules.json` and contains:
    - `hard_defaults`: base rules applied to all tables
    - `overrides`: per-table overrides keyed by table name

    Each rule set may contain:
    - sentinels: list of strings; values starting with a sentinel are masked to NaT
    - min: ISO timestamp/date string used as a lower bound
    - max_relative_now_days: integer days; timestamps beyond now+days are masked

    Parameters
    ----------
    df:
        Input DataFrame to modify.
    ts_col:
        Name of the timestamp column to validate.
    rules:
        Rules mapping with hard_defaults and overrides.
    table_name:
        Table identifier used to select per-table overrides.

    Returns
    -------
    pandas.DataFrame
        The input DataFrame with invalid timestamps masked to NaT.
        The DataFrame is modified in-place and also returned for convenience.
    """
    if ts_col not in df.columns:
        return df

    cfg = (rules.get("hard_defaults") or {}).copy()
    cfg.update((rules.get("overrides") or {}).get(table_name, {}))

    s = pd.to_datetime(df[ts_col], errors="coerce")

    for v in cfg.get("sentinels", []):
        s = s.mask(s.astype(str).str.startswith(str(v)))

    if "min" in cfg:
        s = s.mask(s < pd.Timestamp(cfg["min"]))

    if "max_relative_now_days" in cfg:
        now = pd.Timestamp.utcnow().tz_localize(None)
        s = s.mask(s > now + pd.Timedelta(days=int(cfg["max_relative_now_days"])))

    df[ts_col] = s
    return df
