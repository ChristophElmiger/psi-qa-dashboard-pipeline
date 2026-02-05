from __future__ import annotations

from typing import Any, cast

import pandas as pd

"""
Metadata-driven Silver-stage dataframe transforms.

This module contains small, composable operations used by the Silver CLI to
transform Bronze tables into cleaned, typed, validated Silver tables.

Design goals
------------
- **Metadata-driven**: behavior is controlled by per-table JSON specs.
- **Pandas-safe**: avoids chained-assignment pitfalls by copying where needed and
  using `.loc[...]` for in-place writes.
- **Resilient casting**: coercion uses pandas nullable dtypes where possible
  (e.g. `Int64`, `Float64`, `boolean`, `string`).
- **Soft validation**: range checks mark rows invalid (via `is_valid` /
  `validation_code`) and can escalate to errors when too many violations occur.

Expected spec keys (conventions)
--------------------------------
The `spec` dictionaries passed to functions typically come from
`metadata/silver/transforms/<table>.json` and may include:

- `keep_cols`: list[str] – keep only these columns (in order)
- `drop_cols`: list[str] – drop these columns
- `rename`: dict[str, str] – rename columns
- `coerce`: dict[str, str] – map column -> dtype label
- `required`: list[str] – required columns
- `dedupe`: dict with:
    - `keys`: list[str] – group keys
    - `tie_break`: "row_hash" | "first" | "last"
- `ranges_soft`: dict[str, dict] – validation rules per column
- `sort_by`: list[str] – final sort columns

Note: This module deliberately does not do I/O. It is used by the Silver CLI
after tables are loaded from Bronze parquet.
"""


def _safe_cast(series: pd.Series, target: str) -> pd.Series:
    """Cast a Series to a target dtype with "best effort" numeric/time coercion.

    The function prefers pandas nullable extension dtypes for ints/floats/bools/strings
    to preserve missing values (NA) without forcing object dtype.

    Parameters
    ----------
    series:
        Input series to cast.
    target:
        Target dtype label. Common values:
        - ints: "int", "int64", "int32", ...
        - floats: "float", "float64", ...
        - "boolean" / "bool"
        - "string" / "str"
        - "datetime64[ns]" / any string starting with "datetime"

    Returns
    -------
    pandas.Series
        Casted series. Invalid parses become NA/NaT where applicable.
    """
    t = (target or "").lower()
    if t in ("int64", "int32", "int16", "int8", "int"):
        return pd.to_numeric(series, errors="coerce").astype("Int64")
    if t in ("float64", "float32", "float16", "float"):
        return pd.to_numeric(series, errors="coerce").astype("Float64")
    if t in ("boolean", "bool"):
        return series.astype("boolean")
    if t in ("string", "str"):
        return series.astype("string")
    if t.startswith("datetime"):
        return pd.to_datetime(series, errors="coerce")
    return series.astype(cast(Any, target))


def apply_coerce(df: pd.DataFrame, spec: dict[str, Any]) -> pd.DataFrame:
    """Coerce column dtypes based on `spec["coerce"]`.

    Parameters
    ----------
    df:
        Input dataframe.
    spec:
        Transform spec containing an optional `coerce` mapping.

    Returns
    -------
    pandas.DataFrame
        The same dataframe with coerced columns (in-place modifications).
    """
    for col, dt in spec.get("coerce", {}).items():
        if col in df.columns:
            df[col] = _safe_cast(df[col], dt)
    return df


def enforce_required(df: pd.DataFrame, cols: list[str], on_missing: str = "error") -> pd.DataFrame:
    """Enforce presence (and optionally non-nullness) of required columns.

    This check is intentionally lightweight:
    - Missing required columns can either raise (`on_missing="error"`) or print a warning.
    - If a required column exists but contains nulls, a warning is printed (no raise).

    Parameters
    ----------
    df:
        Input dataframe.
    cols:
        List of required column names.
    on_missing:
        "error" to raise on missing columns; any other value prints a warning.

    Returns
    -------
    pandas.DataFrame
        The input dataframe (unmodified).
    """
    if not cols:
        return df
    missing = [c for c in cols if c not in df.columns]
    if missing:
        msg = f"Missing required columns: {missing}"
        if on_missing == "error":
            raise ValueError(msg)
        else:
            print("[WARN]", msg)
    for c in cols:
        if c in df.columns and df[c].isna().any():
            print(f"[WARN] required column '{c}' has {int(df[c].isna().sum())} nulls")
    return df


def compute_row_hash(df: pd.DataFrame) -> pd.Series:
    """Compute a stable-ish 64-bit row hash for deduplication tie-breaking.

    Uses `pandas.util.hash_pandas_object` with `index=False`, returning a uint64 series
    aligned to `df.index`.

    Parameters
    ----------
    df:
        Input dataframe.

    Returns
    -------
    pandas.Series
        Unsigned 64-bit hash per row.
    """
    return pd.util.hash_pandas_object(df, index=False).astype("uint64")


def apply_keep_drop(df: pd.DataFrame, spec: dict[str, Any]) -> pd.DataFrame:
    """Apply keep/drop column selection based on `spec`.

    - If `keep_cols` is present, keeps only those columns (in the given order),
      ignoring missing columns.
    - Else if `drop_cols` is present, drops those columns (ignoring missing).
    - Returns a copy to ensure subsequent operations can safely assign.

    Parameters
    ----------
    df:
        Input dataframe.
    spec:
        Transform spec potentially containing `keep_cols` or `drop_cols`.

    Returns
    -------
    pandas.DataFrame
        New dataframe with selected columns.
    """
    if spec.get("keep_cols"):
        cols = [c for c in spec["keep_cols"] if c in df.columns]
        df = df.loc[:, cols].copy()
    elif spec.get("drop_cols"):
        df = df.drop(columns=[c for c in spec["drop_cols"] if c in df.columns], errors="ignore").copy()
    return df


def apply_rename(df: pd.DataFrame, spec: dict[str, Any]) -> pd.DataFrame:
    """Rename columns based on `spec["rename"]`.

    Returns a copy to avoid chained-assignment pitfalls in later steps.

    Parameters
    ----------
    df:
        Input dataframe.
    spec:
        Transform spec containing optional `rename` mapping.

    Returns
    -------
    pandas.DataFrame
        Renamed dataframe (copy).
    """
    return df.rename(columns=spec.get("rename", {})).copy()


def dedupe(df: pd.DataFrame, spec: dict[str, Any]) -> pd.DataFrame:
    """Deduplicate rows using an optional key-based strategy.

    Behavior:
    1) Always removes exact duplicate rows (`drop_duplicates`).
    2) If `spec["dedupe"]` is provided with `keys`, additionally collapses duplicates
       per key group using a tie-break rule.

    Tie-break rules:
    - `"row_hash"` (default): compute a row hash and keep the max hash per key group
      (deterministic for the dataframe content).
    - `"first"` / `"last"`: keep first/last row per key group after sorting by keys.

    Parameters
    ----------
    df:
        Input dataframe.
    spec:
        Transform spec containing optional `dedupe` config.

    Returns
    -------
    pandas.DataFrame
        Deduplicated dataframe.
    """
    cfg = spec.get("dedupe")
    df = df.drop_duplicates().copy()
    if not cfg:
        return df
    keys = cfg.get("keys", [])
    tie = cfg.get("tie_break", "row_hash")
    if not keys:
        return df

    if tie == "row_hash":
        df.loc[:, "row_hash"] = compute_row_hash(df)
        grp = df.groupby(keys, dropna=False)["row_hash"]
        keep = grp.transform("max") == df["row_hash"]
        out = df.loc[keep].drop(columns=["row_hash"]).copy()
        return out

    if tie in ("first", "last"):
        func = "head" if tie == "first" else "tail"
        return getattr(df.sort_values(keys), func)(1).reset_index(drop=True)

    return df


def apply_ranges_soft(df: pd.DataFrame, spec: dict[str, Any], policy: dict[str, Any] | None = None) -> pd.DataFrame:
    """Apply "soft" range/enum validation rules and mark invalid rows.

    The function evaluates per-column rules from `spec["ranges_soft"]` and sets:
    - `is_valid` to False for rows failing any rule
    - `validation_code` to a pipe-delimited set of failure codes

    Escalation:
    - If the fraction of out-of-range rows for a given column exceeds
      `policy["error_threshold_pct"]` (default 5.0), raises RuntimeError.
    - If it exceeds `policy["warn_threshold_pct"]` (default 1.0), prints a warning.

    Supported rule keys per column:
    - `gte`, `gt`, `lte`, `lt` (numeric comparisons)
    - `between`: [lo, hi]
    - `in`: list of allowed values
    - `not_in`: list of disallowed values

    Parameters
    ----------
    df:
        Input dataframe; may be modified in place.
    spec:
        Transform spec containing optional `ranges_soft` mapping.
    policy:
        Optional thresholds controlling warnings/errors, e.g.:
        `{"warn_threshold_pct": 1.0, "error_threshold_pct": 5.0}`

    Returns
    -------
    pandas.DataFrame
        Dataframe annotated with `is_valid` and `validation_code` where applicable.
    """
    policy = policy or {}
    warn_t = float(policy.get("warn_threshold_pct", 1.0))
    err_t = float(policy.get("error_threshold_pct", 5.0))
    rules = spec.get("ranges_soft", {})
    if not rules:
        return df

    if "is_valid" not in df:
        df["is_valid"] = True
    if "validation_code" not in df:
        df["validation_code"] = pd.Series("", index=df.index, dtype="string")

    for col, rule in rules.items():
        if col not in df:
            continue

        s = pd.to_numeric(df[col], errors="coerce") if not pd.api.types.is_numeric_dtype(df[col]) else df[col]
        bad = pd.Series(False, index=df.index)

        if "gte" in rule:
            bad |= s < rule["gte"]
        if "gt" in rule:
            bad |= s <= rule["gt"]
        if "lte" in rule:
            bad |= s > rule["lte"]
        if "lt" in rule:
            bad |= s >= rule["lt"]
        if "between" in rule:
            lo, hi = rule["between"]
            bad |= (s < lo) | (s > hi)
        if "in" in rule:
            bad |= ~df[col].isin(rule["in"])
        if "not_in" in rule:
            bad |= df[col].isin(rule["not_in"])

        n_bad = int(bad.sum())
        n_all = len(df)

        if n_bad:
            code = f"{col}_out_of_range"
            df.loc[bad, "is_valid"] = False

            existing_codes = df.loc[bad, "validation_code"].astype("string").fillna("")
            new_codes = existing_codes + "|" + code
            df.loc[bad, "validation_code"] = new_codes.str.strip("|")

            pct = 100.0 * n_bad / max(n_all, 1)
            if pct >= err_t:
                raise RuntimeError(f"[Silver] {col}: {pct:.2f}% out-of-range (>= {err_t}% error threshold)")
            if pct >= warn_t:
                print(f"[WARN] [Silver] {col}: {pct:.2f}% out-of-range")

    return df


def tz_localize(df: pd.DataFrame, tz: str, nonexistent: str = "shift_forward", ambiguous: str = "NaT") -> pd.DataFrame:
    """Ensure the `timestamp` column is timezone-aware in the requested timezone.

    If `timestamp` is missing, the dataframe is returned unchanged.

    If `timestamp` is naive, it is localized using pandas' DST handling options.
    If it is already timezone-aware, it is preserved as-is.

    Parameters
    ----------
    df:
        Input dataframe.
    tz:
        Target timezone name (e.g. "Europe/Zurich").
    nonexistent:
        DST policy for nonexistent local times (pandas `tz_localize`).
    ambiguous:
        DST policy for ambiguous local times (pandas `tz_localize`).

    Returns
    -------
    pandas.DataFrame
        Dataframe with timezone-aware `timestamp` if present.
    """
    if "timestamp" not in df:
        return df
    ts = pd.to_datetime(df["timestamp"], errors="coerce")
    if getattr(ts.dt, "tz", None) is None:
        ts = ts.dt.tz_localize(tz, nonexistent=nonexistent, ambiguous=ambiguous)
    df["timestamp"] = ts
    return df


def sort_final(df: pd.DataFrame, spec: dict[str, Any]) -> pd.DataFrame:
    """Sort the dataframe by `spec["sort_by"]` if present.

    Parameters
    ----------
    df:
        Input dataframe.
    spec:
        Transform spec containing optional `sort_by` list.

    Returns
    -------
    pandas.DataFrame
        Sorted dataframe if `sort_by` columns are present; otherwise unchanged.
    """
    cols = [c for c in spec.get("sort_by", []) if c in df.columns]
    return df.sort_values(cols) if cols else df
