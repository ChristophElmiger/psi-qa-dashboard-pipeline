# src/cpt_ops_log_pipeline/io/csv_pandas.py
from __future__ import annotations

from collections.abc import Iterable
from io import StringIO
from pathlib import Path
from typing import IO, Any

import pandas as pd

"""
CSV ingestion helpers using pandas with defensive schema enforcement.

This module provides a single primary API, `read_csv_with_schema`, designed for
metadata-driven ingestion of semi-structured CSV exports into the Bronze layer.

Design goals
------------
- **Robustness against "weird" CSVs**:
  - tolerate delimiter mismatches by retrying with python-engine autodetect
  - tolerate column drift (when allowed) by reading all columns and selecting a subset
- **Schema discipline**:
  - optionally enforce an expected column set and preferred ordering
  - normalize headers to remove whitespace/BOM artifacts
- **Predictable NA handling**:
  - extend a baseline set of NA tokens unless caller supplies a per-column mapping
- **Defensive configuration**:
  - only pass known `pandas.read_csv` kwargs to avoid silent typos

This module also includes a small, legacy `should_process` helper that implements
a simple stage gate (kept for backward compatibility). Newer code should prefer
`MetadataInterpreter.should_process()` which supports year-agnostic fallback logic.

Notes
-----
- This module intentionally uses pandas only; DuckDB is used later for larger SQL
  transforms in Silver/Gold.
- The dtype coercion prefers pandas nullable extension dtypes (Int64/Float64/etc.)
  to preserve missing values without forcing object dtype.
"""

# Only allow known read_csv kwargs to avoid typos silently doing nothing (pandas-style keys)
ALLOWED_READ_CSV = {
    "header",
    "skiprows",
    "sep",
    "decimal",
    "encoding",
    "engine",
    "on_bad_lines",
    "quotechar",
    "quoting",
    "escapechar",
    "thousands",
    "compression",
    "skipinitialspace",
    "na_values",
    "keep_default_na",
}

# ---- helpers ----


def _normalize_na_tokens(extra: Iterable[str] | None) -> list[str]:
    """Build a deduplicated list of NA tokens for pandas.

    Pandas can accept `na_values` as a scalar, list-like, or per-column mapping.
    When callers pass a mapping dict, we preserve it and do not use this helper.

    Parameters
    ----------
    extra:
        Additional NA tokens to include (strings). If None/empty, only baseline
        tokens are used.

    Returns
    -------
    list[str]
        Ordered, deduplicated list of NA tokens. Includes a sensible baseline for
        common CSV exports.
    """
    base = [
        "",
        "NA",
        "N/A",
        "NaN",
        "nan",
        "NAN",
        "null",
        "None",
        "-",
        "9999",
        "99999",
    ]
    if not extra:
        return base
    seen = set()
    out: list[str] = []
    for v in [*base, *[str(x) for x in extra]]:
        if v not in seen:
            seen.add(v)
            out.append(v)
    return out


def _strip_string_columns(df: pd.DataFrame, cols: list[str] | None = None) -> pd.DataFrame:
    """Strip leading/trailing whitespace from string-like columns.

    Parameters
    ----------
    df:
        Input DataFrame.
    cols:
        Optional explicit list of columns to strip. If None, selects columns that
        are string/object dtype.

    Returns
    -------
    pandas.DataFrame
        A copy of `df` with selected columns stripped. If no columns match,
        returns the original DataFrame.
    """
    if cols is None:
        cols = [c for c in df.columns if pd.api.types.is_string_dtype(df[c]) or df[c].dtype == "object"]
    if not cols:
        return df
    df = df.copy()
    for c in cols:
        df[c] = df[c].astype("string").str.strip()
    return df


def _coerce_dtypes(df: pd.DataFrame, col_types: dict | None) -> pd.DataFrame:
    """Coerce DataFrame columns to requested dtypes (best-effort).

    The input `col_types` typically comes from metadata and may contain a mix of
    human-friendly dtype labels ("int", "float", "string") and pandas dtypes.
    For numeric targets, the function prefers pandas nullable extension dtypes.

    Parameters
    ----------
    df:
        Input DataFrame.
    col_types:
        Mapping of column name -> dtype label.

    Returns
    -------
    pandas.DataFrame
        A copy of `df` with dtype coercions applied where possible.
    """
    if not col_types:
        return df
    df = df.copy()
    dtype_map: dict[str, Any] = {}
    for col, dt in col_types.items():
        if col not in df.columns:
            continue
        s = str(dt).lower()
        # prefer pandas nullable extension dtypes
        if s in ("int", "int64"):
            dtype_map[col] = "Int64"
        elif s == "int32":
            dtype_map[col] = "Int32"
        elif s == "int16":
            dtype_map[col] = "Int16"
        elif s == "int8":
            dtype_map[col] = "Int8"
        elif s in ("float", "float64"):
            dtype_map[col] = "Float64"
        elif s == "float32":
            dtype_map[col] = "Float32"
        elif s == "float16":
            dtype_map[col] = "Float16"
        elif s in ("boolean", "bool"):
            dtype_map[col] = "boolean"
        elif s in ("string", "str"):
            dtype_map[col] = "string"
        else:
            dtype_map[col] = dt

    for col, dt in dtype_map.items():
        try:
            df[col] = df[col].astype(dt)
        except Exception:
            # For numeric targets, degrade gracefully to to_numeric coercion.
            if str(dt).lower().startswith(("int", "float")):
                df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


# ---- main API ----


def read_csv_with_schema(
    path: str | Path | IO[str] | StringIO,
    csv_kw: dict | None,
    col_types: dict | None,
    expected_cols: Iterable[str] | None,
    usecols_strict: bool = True,
) -> pd.DataFrame:
    """Read a CSV into a DataFrame with schema checks and defensive fallbacks.

    This is a Bronze-layer reader optimized for operational robustness.

    Ingestion strategy
    ------------------
    1) **Strict read**: attempt `pd.read_csv` using the provided delimiter and
       optional `expected_cols` as `usecols`.
    2) **Retry**: if the strict read fails (often due to delimiter issues),
       retry with `engine="python"` and `sep=None` to enable delimiter sniffing.
    3) **Final fallback**: read all columns, then:
       - if `usecols_strict=True` and no expected columns are found: raise
       - otherwise, keep the intersection and append extra columns after

    Header normalization
    --------------------
    Column names are normalized to remove leading/trailing whitespace, BOM
    artifacts, and CRLF remnants.

    NA normalization
    ----------------
    - If `csv_kw["na_values"]` is a dict mapping, it is preserved.
    - Otherwise, a baseline set of NA tokens is used and extended with any caller
      tokens.

    Dtype coercion
    --------------
    Attempts to coerce columns according to `col_types` using pandas extension
    dtypes (e.g., Int64) when possible.

    Parameters
    ----------
    path:
        Filesystem path (str/Path) or a text file-like object (e.g., `io.StringIO`)
        for repaired/streamed input.
    csv_kw:
        Pandas-style `read_csv` keyword arguments, typically produced via metadata.
        Only keys in `ALLOWED_READ_CSV` are respected.
    col_types:
        Optional mapping `{column: dtype}` for post-read dtype coercion.
    expected_cols:
        Optional list/iterable of expected columns in preferred order. When
        provided, these columns are ordered first in the output; unexpected columns
        are appended.
    usecols_strict:
        If True, treat missing expected columns as an error when *none* of them
        are present after the final fallback. If False, tolerate partial matches.

    Returns
    -------
    pandas.DataFrame
        DataFrame with normalized headers, stripped string columns, and coerced
        dtypes (best-effort).

    Raises
    ------
    ValueError
        If expected columns cannot be matched (strict mode) after fallbacks.
    """
    # Accept either a filesystem path (str/Path) or a file-like (StringIO, open file)
    is_file_like = hasattr(path, "read")
    src = path  # pass-through for pandas
    path_for_err = str(path) if not is_file_like else "<buffer>"

    # Filter kwargs to recognized pandas read_csv keys (defensive against typos)
    csv_kw = (csv_kw or {}).copy()
    csv_kw = {k: v for k, v in csv_kw.items() if k in ALLOWED_READ_CSV}

    # --- NA handling ---
    # If caller passed a dict for na_values, KEEP IT (per-column mapping).
    # If caller passed list/scalar/None, normalize to list.
    na_vals = csv_kw.get("na_values", None)
    if isinstance(na_vals, dict):
        pass  # preserve mapping
    else:
        if na_vals is None:
            tokens: list[str] | None = None
        elif isinstance(na_vals, (list, tuple)):
            tokens = list(na_vals)
        else:
            tokens = [na_vals]
        csv_kw["na_values"] = _normalize_na_tokens(tokens)

    # Sensible fallbacks if metadata didn’t specify
    csv_kw.setdefault("sep", ";")
    csv_kw.setdefault("encoding", "utf-8")

    expected = list(expected_cols) if expected_cols else None

    def _normalize_header(df: pd.DataFrame) -> pd.DataFrame:
        # strip whitespace, remove BOM, normalize CRLF artifacts
        return df.rename(columns=lambda c: str(c).strip().lstrip("\ufeff").rstrip("\r"))

    def _read(usecols: list[str] | None, kw: dict) -> pd.DataFrame:
        df = pd.read_csv(src, usecols=usecols, **kw)
        return _normalize_header(df)

    # 1) strict pass with provided kwargs
    try:
        if expected:
            df = _read(expected, csv_kw)
        else:
            df = _read(None, csv_kw)
    except ValueError as e:
        # 2) retry with delimiter auto-detect (python engine)
        retry_kw = dict(csv_kw)
        retry_kw["engine"] = "python"
        retry_kw["sep"] = None
        try:
            df = _read(expected, retry_kw) if expected else _read(None, retry_kw)
        except ValueError:
            # 3) final fallback: read-all then select present subset (if allowed)
            df = _read(None, retry_kw)
            if expected and usecols_strict:
                present = [c for c in expected if c in df.columns]
                missing = [c for c in expected if c not in df.columns]
                if not present:
                    sample = list(df.columns)[:20]
                    raise ValueError(
                        f"{path_for_err}: could not match expected columns.\n"
                        f"detected={sample}...\nexpected={expected[:20]}..."
                    ) from e
                # degrade to lenient if at least some matched
                df = df[present + [c for c in df.columns if c not in present]]

    # Trim whitespace from string-like columns
    df = _strip_string_columns(df)

    # Enforce order (expected first, extras appended)
    if expected:
        present = [c for c in expected if c in df.columns]
        missing = [c for c in expected if c not in df.columns]
        if missing and usecols_strict and not present:
            raise ValueError(f"{path_for_err}: missing columns {missing}")
        df = df[present + [c for c in df.columns if c not in present]]

    # Final dtype coercions, preferring pandas extension dtypes
    df = _coerce_dtypes(df, col_types)
    return df


def should_process(table: str, layer: str, targets: dict) -> bool:
    """Decide whether a table should be processed for a given pipeline layer.

    This is a small, legacy stage-gating helper that interprets a `targets.json`
    structure:

    - `targets["defaults"][layer]` controls the default behavior
    - `targets["overrides"][table][layer]` can override per table

    Parameters
    ----------
    table:
        Table name (typically a landing stem, e.g., "Monitor_statistics_2026").
    layer:
        Layer name, e.g. "bronze", "silver", "gold", "marts".
    targets:
        Parsed targets configuration dictionary.

    Returns
    -------
    bool
        True if the table should be processed for the given layer.

    Notes
    -----
    Prefer using `cpt_ops_log_pipeline.metadata.interpreter.MetadataInterpreter.should_process()`
    in new code, as it supports year-token stripping and more consistent metadata
    resolution across the pipeline.
    """
    defaults = targets.get("defaults", {})
    overrides = targets.get("overrides", {})
    if table in overrides:
        v = overrides[table].get(layer)
        if v is not None:
            return bool(v)
    return bool(defaults.get(layer, True))
