# src/cpt_ops_log_pipeline/gold/builds/user_stats_build.py
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import click
import duckdb

# Central defaults; fall back to literals if unavailable
try:
    from cpt_shared import GOLD as DEFAULT_GOLD  # type: ignore
    from cpt_shared import SILVER as DEFAULT_SILVER  # type: ignore
except Exception:
    DEFAULT_SILVER = Path("data/silver")
    DEFAULT_GOLD = Path("data/gold")

from cpt_ops_log_pipeline.gold.sql_utils import (
    atomic_copy_to_parquet,
    strip_trailing_semicolons,
    validate_glob_for_sql,
    validate_path_for_sql,
)

DEFAULT_TZ = "Europe/Zurich"

_THIS_DIR = Path(__file__).resolve().parent
SQL_DIR = _THIS_DIR / "sql"

TIME_BOUNDS_SQL = "user_stats_time_bounds.sql"
QUERY_SQL = "user_stats_query.sql"

"""
Gold build: user_stats.parquet

This module builds a curated Gold dataset (`user_stats.parquet`) by joining multiple
Silver sources via DuckDB SQL templates.

Inputs (Silver)
---------------
- Monitor_statistics_*.parquet
- Position_residuals_*.parquet
- Field_parameters_*.parquet

Output (Gold)
-------------
- gold/user_stats.parquet

How it works
------------
1) Validate input directories and Parquet globs (fail fast if nothing matches).
2) Infer a timestamp window [TS_START, TS_END) from the input data using an SQL template.
   - TS_END is max(timestamp) + 1 second (exclusive upper bound)
   - TS_START is min(timestamp) unless `since_days` is provided, in which case it is
     (max - since_days) clamped to min(timestamp).
3) Render the main query SQL template with the inferred bounds and timezone.
4) Execute the query in DuckDB and write the result atomically to Parquet.

Entry points
------------
- `build(...)`: plain function entrypoint used by cli/gold.py orchestration.
- `main(...)`: Click command for running this build standalone.
"""


@dataclass(frozen=True)
class BuildConfig:
    """Normalized configuration for the user_stats Gold build.

    Attributes
    ----------
    silver:
        Root directory of Silver Parquet inputs.
    gold:
        Root directory where the Gold output is written.
    since_days:
        Optional lookback window (in days) for limiting the data set.
    threads:
        DuckDB worker threads.
    verbose:
        If True, print progress information to stdout.
    tz:
        Timezone name used by the SQL templates for any timezone conversions.
    """

    silver: Path
    gold: Path
    since_days: int | None
    threads: int
    verbose: bool
    tz: str = DEFAULT_TZ


def _echo(verbose: bool, msg: str) -> None:
    """Print a message only when verbose mode is enabled."""
    if verbose:
        click.echo(msg)


def _make_duckdb_connection(threads: int) -> duckdb.DuckDBPyConnection:
    """Create an in-memory DuckDB connection configured for batch builds."""
    con = duckdb.connect(database=":memory:")
    con.execute(f"PRAGMA threads={int(threads)};")
    con.execute("PRAGMA enable_progress_bar=false;")
    con.execute("PRAGMA enable_object_cache=true;")
    return con


def _read_sql(name: str) -> str:
    """Load a SQL template from this build's `sql/` directory.

    Parameters
    ----------
    name:
        File name under `SQL_DIR`.

    Returns
    -------
    str
        Template text.
    """
    path = SQL_DIR / name
    if not path.exists():
        raise FileNotFoundError(f"SQL file not found: {path}")
    return path.read_text(encoding="utf-8")


def _render(sql: str, **params: str) -> str:
    """Render a SQL template using Python `str.format()`.

    Raises
    ------
    KeyError
        When a required template variable is missing.
    """
    try:
        return sql.format(**params)
    except KeyError as e:
        raise KeyError(f"Missing SQL template variable: {e.args[0]}") from e


def _infer_time_window(
    con: duckdb.DuckDBPyConnection,
    ms_glob: str,
    pr_glob: str,
    fp_glob: str,
    since_days: int | None,
) -> tuple[str, str]:
    """Infer [TS_START, TS_END) bounds from available input data.

    The window is derived from global min/max timestamps found in the inputs:

    - TS_END: max(timestamp) + 1 second  (exclusive upper bound)
    - TS_START:
        * if `since_days` is None: min(timestamp)
        * else: (max(timestamp) - since_days) clamped to min(timestamp)

    The returned values are ISO datetime strings using a space separator
    (`YYYY-MM-DD HH:MM:SS...`) for compatibility with the SQL templates.

    Parameters
    ----------
    con:
        DuckDB connection used to execute the time bounds query.
    ms_glob, pr_glob, fp_glob:
        DuckDB-compatible Parquet globs for the three Silver inputs.
    since_days:
        Optional lookback window.

    Returns
    -------
    tuple[str, str]
        (TS_START, TS_END) as ISO datetime strings.
    """
    time_bounds_tpl = _read_sql(TIME_BOUNDS_SQL)
    time_bounds_sql = _render(
        time_bounds_tpl,
        MS_GLOB=ms_glob,
        PR_GLOB=pr_glob,
        FP_GLOB=fp_glob,
    )

    # Safe to strip; avoids edge cases if a template ends with ';'
    time_bounds_sql = strip_trailing_semicolons(time_bounds_sql)

    row = con.execute(time_bounds_sql).fetchone()
    if row is None or row[0] is None or row[1] is None:
        raise ValueError("Could not infer timestamp bounds from inputs.")

    mn, mx = row[0], row[1]
    ts_end_dt = mx + timedelta(seconds=1)

    if since_days is None:
        ts_start_dt = mn
    else:
        candidate = mx - timedelta(days=int(since_days))
        ts_start_dt = candidate if candidate > mn else mn

    return ts_start_dt.isoformat(sep=" "), ts_end_dt.isoformat(sep=" ")


def build(
    silver: Path,
    gold: Path,
    since_days: int | None,
    threads: int,
    verbose: bool,
) -> None:
    """Build `gold/user_stats.parquet`.

    This is the plain-function entrypoint intended for orchestration by `cli/gold.py`.

    Parameters
    ----------
    silver:
        Silver root directory containing Parquet inputs.
    gold:
        Gold root directory where output will be written.
    since_days:
        Optional lookback window (in days). If provided, the build limits rows to the
        most recent period available in the inputs.
    threads:
        DuckDB worker threads.
    verbose:
        If True, prints progress details.

    Raises
    ------
    FileNotFoundError
        If required SQL templates are missing.
    ValueError
        If the build cannot infer timestamp bounds from inputs.
    """
    cfg = BuildConfig(
        silver=silver.resolve(),
        gold=gold.resolve(),
        since_days=since_days,
        threads=threads,
        verbose=verbose,
        tz=DEFAULT_TZ,
    )

    # Validate and normalize dirs (fail fast, consistent with marts)
    _ = validate_path_for_sql(cfg.silver)
    cfg.gold.mkdir(parents=True, exist_ok=True)
    _ = validate_path_for_sql(cfg.gold)

    # Validate globs (must match at least one file)
    ms_glob = validate_glob_for_sql(cfg.silver, "Monitor_statistics_*.parquet")
    pr_glob = validate_glob_for_sql(cfg.silver, "Position_residuals_*.parquet")
    fp_glob = validate_glob_for_sql(cfg.silver, "Field_parameters_*.parquet")

    _echo(cfg.verbose, f"[user_stats] silver={cfg.silver}")
    _echo(cfg.verbose, f"[user_stats] gold={cfg.gold}")
    _echo(cfg.verbose, f"[user_stats] ms_glob={ms_glob}")
    _echo(cfg.verbose, f"[user_stats] pr_glob={pr_glob}")
    _echo(cfg.verbose, f"[user_stats] fp_glob={fp_glob}")
    _echo(cfg.verbose, f"[user_stats] since_days={cfg.since_days}")
    _echo(cfg.verbose, f"[user_stats] threads={cfg.threads}")

    out_file = cfg.gold / "user_stats.parquet"

    con = _make_duckdb_connection(cfg.threads)
    try:
        ts_start, ts_end = _infer_time_window(con, ms_glob, pr_glob, fp_glob, cfg.since_days)
        _echo(cfg.verbose, f"[user_stats] ts_start={ts_start}")
        _echo(cfg.verbose, f"[user_stats] ts_end={ts_end}")

        query_tpl = _read_sql(QUERY_SQL)
        query_sql = _render(
            query_tpl,
            MS_GLOB=ms_glob,
            PR_GLOB=pr_glob,
            FP_GLOB=fp_glob,
            TS_START=ts_start,
            TS_END=ts_end,
            TZ=cfg.tz,
        )

        # Atomic write (also strips semicolons internally)
        atomic_copy_to_parquet(
            con,
            query_sql,
            out_file,
            compression="ZSTD",
            order_by="day, patient_id, fraction, field",
        )

        if cfg.verbose:
            n = con.execute(f"SELECT COUNT(*) FROM read_parquet('{out_file.as_posix()}')").fetchone()[0]
            click.echo(f"[user_stats] wrote {n} rows -> {out_file}")

    finally:
        con.close()


@click.command(
    help="Build user_stats.parquet in GOLD by joining monitor stats, position residuals, and field parameters."
)
@click.option(
    "--silver",
    type=click.Path(path_type=Path, exists=True, file_okay=False),
    default=DEFAULT_SILVER,
    show_default=True,
)
@click.option(
    "--gold",
    type=click.Path(path_type=Path, file_okay=False),
    default=DEFAULT_GOLD,
    show_default=True,
)
@click.option("--since-days", type=int, default=None, help="Only include recent rows (e.g. 365).")
@click.option("--threads", type=int, default=max(1, os.cpu_count() or 1), show_default=True)
@click.option("--verbose", is_flag=True)
def main(silver: Path, gold: Path, since_days: int | None, threads: int, verbose: bool) -> None:
    """Click entrypoint for building `user_stats.parquet`."""
    build(
        silver=silver,
        gold=gold,
        since_days=since_days,
        threads=threads,
        verbose=verbose,
    )


if __name__ == "__main__":
    main()
