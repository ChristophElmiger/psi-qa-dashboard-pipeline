# src/cpt_ops_log_pipeline/gold/marts/user_stats_daily_angle_long_mart.py
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import click
import duckdb

"""
Gold mart builder: user_stats_daily_angle_long

This module materializes a visualization-optimized mart derived from:

    GOLD/user_stats.parquet

and writes year-sharded Parquet outputs under:

    GOLD_MARTS/user_stats_daily_angle_long/<YEAR>.parquet

The primary consumer is the dashboard pair-plots page, which needs fast access to
per-day / per-gantry-angle distributions for a curated list of metrics. The mart
is stored in a "long" schema (day, gantry_angle, metric, value_*) to keep the
storage compact and simplify parameterized queries.

Key features
------------
- Year sharding:
  Outputs are written one Parquet file per calendar year to reduce read sizes,
  improve locality, and enable DuckDB/Parquet predicate pruning.
- Optional recency filter:
  `since_days` is applied at day granularity prior to sharding; only years touched
  by the effective window are built.
- Metric allow-list:
  `METRICS` defines the subset of metric columns read from user_stats.parquet.
  This must remain aligned with the dashboard's `PAIR_OPTIONS`.
- Atomic publishing:
  Each year file is written to a temporary path and then replaced via `os.replace`
  to avoid partially-written outputs (important for systemd / cron runs).

SQL templates
-------------
The mart is produced by executing a SQL template:

    sql/user_stats_daily_angle_long.sql

The template is formatted with:
- USER_STATS_FILE: absolute POSIX path to GOLD/user_stats.parquet
- DAY_START / DAY_END: half-open day window [DAY_START, DAY_END)
- METRIC_COLS: quoted list of metric identifiers (from METRICS)
- MIN_N: minimum sample count used to compute a "masked" median

DuckDB usage
------------
A single in-memory DuckDB connection is used per `build()` invocation. Pragmas:
- threads: controls parallel execution
- enable_object_cache: improves repeated reads within the run
- enable_progress_bar: disabled for predictable CLI output
"""


# Defaults
try:
    from cpt_shared import GOLD as DEFAULT_GOLD  # type: ignore
    from cpt_shared import GOLD_MARTS as DEFAULT_GOLD_MARTS  # type: ignore
except Exception:
    DEFAULT_GOLD = Path("data/gold")
    DEFAULT_GOLD_MARTS = Path("data/gold/marts")

_THIS_DIR = Path(__file__).resolve().parent
SQL_DIR = _THIS_DIR / "sql"
QUERY_SQL = "user_stats_daily_angle_long.sql"

# Keep this list aligned with dashboard pair options.
METRICS: list[str] = [
    "u_scanning_range",
    "t_scanning_range",
    "u_mean_unweighted",
    "t_mean_unweighted",
    "u_mean_weighted",
    "t_mean_weighted",
    "u_std_unweighted",
    "t_std_unweighted",
    "u_std_weighted",
    "t_std_weighted",
    "m1_dose_dev_mu",
    "m2_dose_dev_mu",
    "m1_mean_dev_mu",
    "m2_mean_dev_mu",
    "m1_mean_dev_pct",
    "m2_mean_dev_pct",
]


@dataclass(frozen=True)
class BuildConfig:
    """Resolved configuration for a single mart build invocation."""

    gold: Path  # input directory containing user_stats.parquet
    out: Path  # GOLD_MARTS
    since_days: int | None
    threads: int
    verbose: bool
    min_n: int


def _echo(verbose: bool, msg: str) -> None:
    """Emit a message only when verbose output is enabled."""
    if verbose:
        click.echo(msg)


def _make_duckdb_connection(threads: int) -> duckdb.DuckDBPyConnection:
    """Create a DuckDB in-memory connection with deterministic CLI-friendly settings."""
    con = duckdb.connect(database=":memory:")
    con.execute(f"PRAGMA threads={int(threads)};")
    con.execute("PRAGMA enable_progress_bar=false;")
    con.execute("PRAGMA enable_object_cache=true;")
    return con


def _read_sql(name: str) -> str:
    """Read a SQL template from this module's sql/ directory."""
    p = SQL_DIR / name
    if not p.exists():
        raise FileNotFoundError(f"SQL file not found: {p}")
    return p.read_text(encoding="utf-8")


def _render(sql: str, **params: str) -> str:
    """Format a SQL template; raises a clear error when a placeholder is missing."""
    try:
        return sql.format(**params)
    except KeyError as e:
        raise KeyError(f"Missing SQL template variable: {e.args[0]}") from e


def _strip_trailing_semicolons(sql: str) -> str:
    """Remove trailing semicolons to keep DuckDB COPY subqueries robust."""
    s = sql.strip()
    while s.endswith(";"):
        s = s[:-1].rstrip()
    return s


def _metric_cols_sql() -> str:
    """Return METRICS as a comma-separated, safely-quoted identifier list for SQL."""
    # Quote identifiers for safety (DuckDB accepts double quotes for identifiers)
    return ", ".join([f'"{m}"' for m in METRICS])


def _get_day_bounds(con: duckdb.DuckDBPyConnection, user_stats_file: str) -> tuple[date, date]:
    """Return (min_day, max_day) from the user_stats source file."""
    row = con.execute(
        f"SELECT min(day)::DATE AS mn, max(day)::DATE AS mx FROM read_parquet('{user_stats_file}')"
    ).fetchone()
    if row is None or row[0] is None or row[1] is None:
        raise ValueError("Could not determine day bounds from user_stats.parquet")
    return row[0], row[1]


def _years_inclusive(d0: date, d1: date) -> list[int]:
    """Return all calendar years from d0.year through d1.year (inclusive)."""
    return list(range(d0.year, d1.year + 1))


def _atomic_copy_query_to_parquet(
    con: duckdb.DuckDBPyConnection,
    query_sql: str,
    out_file: Path,
    *,
    compression: str = "ZSTD",
    order_by: str | None = None,
) -> None:
    """Write a Parquet file via DuckDB COPY using an atomic temp-file replace.

    This prevents partially-written files from being observed by downstream readers.

    Parameters
    ----------
    con:
        DuckDB connection.
    query_sql:
        SQL that produces the final result set (no trailing semicolons preferred).
    out_file:
        Final output file path.
    compression:
        DuckDB Parquet compression codec (e.g., ZSTD).
    order_by:
        Optional ORDER BY applied to the COPY subquery. Useful for clustering to
        improve Parquet row-group pruning.
    """
    out_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_file.with_suffix(out_file.suffix + ".tmp")
    if tmp.exists():
        tmp.unlink()

    q = _strip_trailing_semicolons(query_sql)
    wrapped = f"SELECT * FROM ({q})"
    if order_by:
        wrapped = f"{wrapped} ORDER BY {order_by}"

    con.execute(
        f"""
        COPY (
          {wrapped}
        )
        TO '{tmp.as_posix()}'
        (FORMAT PARQUET, COMPRESSION {compression});
        """
    )
    os.replace(tmp.as_posix(), out_file.as_posix())


def build(
    gold: Path,
    out: Path,
    since_days: int | None,
    threads: int,
    verbose: bool,
    *,
    min_n: int = 3,
) -> None:
    """Build the user_stats_daily_angle_long mart (year-sharded) for dashboard use.

    Output structure
    ----------------
    Writes into:
        <out>/user_stats_daily_angle_long/<YEAR>.parquet

    Source
    ------
    Reads:
        <gold>/user_stats.parquet

    Parameters
    ----------
    gold:
        Directory containing GOLD/user_stats.parquet.
    out:
        GOLD_MARTS output directory root.
    since_days:
        Optional day-level lookback window. If provided, the effective start date is:
            max(min_day, max_day - since_days)
        and only years touched by [start, max_day] are built.
    threads:
        DuckDB worker threads.
    verbose:
        Emit progress messages and per-year row counts.
    min_n:
        Minimum sample count used by the SQL template to compute "masked" medians.
        This is applied per (day, gantry_angle, metric).

    Raises
    ------
    FileNotFoundError
        If GOLD/user_stats.parquet is missing.
    ValueError
        If day bounds cannot be inferred from the source.
    """
    cfg = BuildConfig(
        gold=gold.resolve(),
        out=out.resolve(),
        since_days=since_days,
        threads=int(threads),
        verbose=verbose,
        min_n=int(min_n),
    )

    cfg.out.mkdir(parents=True, exist_ok=True)

    user_stats_path = cfg.gold / "user_stats.parquet"
    if not user_stats_path.exists():
        raise FileNotFoundError(
            f"Missing source file: {user_stats_path}. Expected GOLD/user_stats.parquet to exist before marts are built."
        )
    user_stats_file = user_stats_path.resolve().as_posix()

    out_dir = cfg.out / "user_stats_daily_angle_long"
    out_dir.mkdir(parents=True, exist_ok=True)

    _echo(cfg.verbose, f"[user_stats_daily_angle_long] source={user_stats_file}")
    _echo(cfg.verbose, f"[user_stats_daily_angle_long] out_dir={out_dir}")
    _echo(cfg.verbose, f"[user_stats_daily_angle_long] since_days={cfg.since_days}")
    _echo(cfg.verbose, f"[user_stats_daily_angle_long] threads={cfg.threads}")
    _echo(cfg.verbose, f"[user_stats_daily_angle_long] min_n={cfg.min_n}")
    _echo(cfg.verbose, f"[user_stats_daily_angle_long] metrics={len(METRICS)}")

    con = _make_duckdb_connection(cfg.threads)
    try:
        dmin, dmax = _get_day_bounds(con, user_stats_file)

        # Apply since_days at day granularity
        if cfg.since_days is not None:
            start_ord = max(dmin.toordinal(), dmax.toordinal() - int(cfg.since_days))
            dmin_eff = date.fromordinal(start_ord)
        else:
            dmin_eff = dmin

        years = _years_inclusive(dmin_eff, dmax)
        _echo(cfg.verbose, f"[user_stats_daily_angle_long] day_min={dmin_eff.isoformat()}")
        _echo(cfg.verbose, f"[user_stats_daily_angle_long] day_max={dmax.isoformat()}")
        _echo(cfg.verbose, f"[user_stats_daily_angle_long] years={years}")

        tpl = _read_sql(QUERY_SQL)
        metric_cols = _metric_cols_sql()

        for y in years:
            # Year window is half-open [y-01-01, (y+1)-01-01)
            day_start = date(y, 1, 1)
            day_end = date(y + 1, 1, 1)

            # Clip to effective range
            if day_end <= dmin_eff or day_start > dmax:
                continue
            if day_start < dmin_eff:
                day_start = dmin_eff
            if day_end <= day_start:
                continue

            query_sql = _render(
                tpl,
                USER_STATS_FILE=user_stats_file,
                DAY_START=day_start.isoformat(),
                DAY_END=day_end.isoformat(),
                METRIC_COLS=metric_cols,
                MIN_N=str(cfg.min_n),
            )
            query_sql = _strip_trailing_semicolons(query_sql)

            out_file = out_dir / f"{y}.parquet"

            _atomic_copy_query_to_parquet(
                con,
                query_sql,
                out_file,
                compression="ZSTD",
                order_by="metric, gantry_angle, day",
            )

            if cfg.verbose:
                n = con.execute(f"SELECT COUNT(*) FROM read_parquet('{out_file.as_posix()}')").fetchone()[0]
                click.echo(f"[user_stats_daily_angle_long] wrote year={y} rows={n} -> {out_file}")

    finally:
        con.close()


@click.command(help="Build user_stats_daily_angle_long mart (per year) for fast dashboard visualization.")
@click.option(
    "--gold",
    type=click.Path(path_type=Path, exists=True, file_okay=False),
    default=DEFAULT_GOLD,
    show_default=True,
    help="Directory containing GOLD/user_stats.parquet (source).",
)
@click.option(
    "--out",
    type=click.Path(path_type=Path, file_okay=False),
    default=DEFAULT_GOLD_MARTS,
    show_default=True,
    help="Target directory for GOLD_MARTS outputs.",
)
@click.option("--since-days", type=int, default=None, help="Only include recent days (e.g. 365).")
@click.option("--threads", type=int, default=1, show_default=True)
@click.option(
    "--min-n",
    type=int,
    default=3,
    show_default=True,
    help="Min N per (day, angle, metric) to keep masked median.",
)
@click.option("--verbose", is_flag=True)
def main(
    gold: Path,
    out: Path,
    since_days: int | None,
    threads: int,
    min_n: int,
    verbose: bool,
) -> None:
    """Click entrypoint for building the mart (compatible with cli/marts.py)."""
    build(
        gold=gold,
        out=out,
        since_days=since_days,
        threads=threads,
        verbose=verbose,
        min_n=min_n,
    )


if __name__ == "__main__":
    main()
