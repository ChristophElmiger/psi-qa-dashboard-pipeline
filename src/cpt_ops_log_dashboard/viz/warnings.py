# src/cpt_ops_log_dashboard/viz/warnings.py
from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd

try:
    from cpt_shared import SILVER
except Exception:
    SILVER = Path("data/silver")

"""
Warnings loader for the dashboard.

This module provides a small, defensive loader that reads "warnings summary" tables
from the Silver layer and returns the most recent records for display in the dashboard.

Design goals
------------
- Fast: use DuckDB to query Parquet directly (no full-file loads in pandas).
- Robust: tolerate missing files or schema drift by returning an empty DataFrame.
- Simple defaults: show recent, unaudited warnings (last N days).

The dashboard typically calls `load_latest_warnings()` via DataService.
"""


def _resolve_warnings_glob(silver_dir: Path = SILVER) -> str:
    """Return a DuckDB-compatible Parquet glob for warnings tables.

    The Silver layer may contain warnings summary files in different naming schemes.
    We prefer an explicit year-sharded pattern such as:

    - `Warnings_2025_summary.parquet`
    - `Warnings_2026_summary.parquet`

    but also tolerate looser patterns used during prototyping or transitions.

    Parameters
    ----------
    silver_dir:
        Directory to scan for warning summary Parquet files.

    Returns
    -------
    str
        A filesystem glob path (POSIX string) suitable for DuckDB `read_parquet()`.
        If nothing matches, returns the preferred pattern under `silver_dir` anyway
        (DuckDB will then raise, which callers handle defensively).
    """
    patterns = [
        "Warnings_*_summary.parquet",
        "Warnings*_summary*.parquet",
        "Warnings*.parquet",
    ]
    for pat in patterns:
        if list(silver_dir.glob(pat)):
            return (silver_dir / pat).resolve().as_posix()
    # No matches: return preferred pattern (even though it currently matches nothing)
    return (silver_dir / "Warnings_*_summary.parquet").resolve().as_posix()


def load_latest_warnings(
    *,
    n: int = 200,
    tz: str = "Europe/Zurich",
    days: int = 14,
    unaudited_only: bool = True,
    parquet_glob: str | Path | None = None,
) -> pd.DataFrame:
    """Load the latest warnings records from the Silver layer.

    Default behavior is tuned for the dashboard "Warnings" panel:
    - restrict to the last `days` days
    - optionally restrict to unaudited items
    - return the most recent `n` rows (sorted by timestamp descending)

    Expected Silver schema
    ----------------------
    This loader assumes a post-transform "warnings summary" schema with at least:
    - `timestamp` (TIMESTAMP / TIMESTAMPTZ)
    - `status` (string; audited normalized to `AUDITED`)
    and any number of additional informational columns (patient, fraction, parameter, etc.)

    Robustness
    ----------
    If no files match, the Parquet files are unreadable, or required fields are missing,
    the function returns an empty DataFrame.

    Parameters
    ----------
    n:
        Maximum number of rows to return (<=0 returns empty).
    tz:
        Timezone used to compute the cutoff timestamp (IANA identifier).
    days:
        Lookback window in days.
    unaudited_only:
        If True, filter out rows whose normalized status is `AUDITED`. NULL/empty status
        is treated as unaudited.
    parquet_glob:
        Optional explicit Parquet path or glob. If not provided, the function searches
        `SILVER` for likely filenames.

    Returns
    -------
    pandas.DataFrame
        DataFrame of warnings sorted by timestamp descending, or empty DataFrame on failure.
    """
    n = int(n)
    if n <= 0:
        return pd.DataFrame()

    src = str(parquet_glob) if parquet_glob is not None else _resolve_warnings_glob(SILVER)

    # Compute cutoff in the requested timezone and pass as an ISO string.
    # DuckDB parses TIMESTAMPTZ values like 'YYYY-MM-DDTHH:MM:SS+01:00'.
    cutoff = (pd.Timestamp.now(tz=tz) - pd.Timedelta(days=int(days))).to_pydatetime().isoformat()

    where_parts = [f"timestamp >= TIMESTAMPTZ '{cutoff}'"]
    if unaudited_only:
        # Treat NULL as unaudited; audited status is normalized to 'AUDITED' in Silver transforms.
        where_parts.append("COALESCE(UPPER(TRIM(status)), '') <> 'AUDITED'")

    where_sql = " AND ".join(where_parts)

    try:
        with duckdb.connect(database=":memory:") as con:
            con.execute("PRAGMA enable_object_cache=true")
            df = con.execute(
                f"""
                SELECT *
                FROM read_parquet('{src}')
                WHERE {where_sql}
                ORDER BY timestamp DESC
                LIMIT {n}
                """
            ).df()
        return df
    except Exception:
        return pd.DataFrame()
