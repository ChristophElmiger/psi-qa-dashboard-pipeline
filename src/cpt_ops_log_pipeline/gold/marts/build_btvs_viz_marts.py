# cpt_ops_log_pipeline/gold/marts/build_btvs_viz_marts.py
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import click
import duckdb

# Prefer centralized defaults used across the repo
try:
    from cpt_shared import GOLD_MARTS as DEFAULT_GOLD_MARTS  # type: ignore
    from cpt_shared import SILVER as DEFAULT_SILVER  # type: ignore
except Exception:
    DEFAULT_SILVER = Path("data/silver")
    DEFAULT_GOLD_MARTS = Path("data/gold/marts")

"""
Gold marts builder: BTVS viz marts (per-year Parquet shards)

This module builds the marts used by the main BTVS dashboard page:

- hysteresis_tune_daily/<YEAR>.parquet
- hysteresis_kpi_daily/<YEAR>.parquet
- absolute_daily_energy/<YEAR>.parquet

All three are written under:

    <out>/<DEFAULT_OUT_SUBDIR>/...

Where `DEFAULT_OUT_SUBDIR` defaults to "btvs_viz".

High-level approach
-------------------
1) Discover BTVS summary Parquet(s) in Silver (supports multiple naming patterns).
2) Infer a timestamp window from the source:
   - ts_end = max(timestamp) + 1 second (exclusive upper bound)
   - ts_start = min(timestamp), or (max - since_days) clamped to min(timestamp)
3) Render SQL templates:
   - core_long.sql
   - hysteresis_tune_daily.sql
   - hysteresis_kpi_daily.sql
   - absolute_daily_energy.sql
4) Split outputs into one Parquet file per calendar year touched by the time window.
   This keeps files smaller and improves query pruning for the dashboard (DuckDB can
   skip irrelevant year files).

Robustness notes
----------------
- Validity filtering is optional: if the source contains an `is_valid` column, the
  build uses `is_valid = TRUE`; otherwise it falls back to `TRUE` (no filter).
- All Parquet outputs are written via a temp file and then atomically replaced,
  avoiding partially written outputs if a build is interrupted.

Intended usage
--------------
- Called by the pipeline marts CLI (`cpt-ops-marts`) via `cli/marts.py` using `ctx.invoke`.
- Can be run as a standalone command via the Click `main` entrypoint.
"""


# ----------------------------
# Config
# ----------------------------

PARAM_COLS = [
    "AMAKI",
    "MMAC3A",
    "DMAF1",
    "DMAD1L",
    "DMAD1R",
    "KMA3",
    "KMA5",
    "AMA1",
    "AMA2",
    "AMA3",
    "FMA1xL",
    "FMA1xR",
    "KMA8",
    "MMBC1A",
    "KMB0",
    "AMF1",
    "AMF2",
    "AMF3",
]
"""List of BTVS parameter columns to include in the mart.

These are rendered into SQL as a quoted identifier list (e.g., "AMA1", "AMA2", ...).
"""

DEFAULT_TZ = "Europe/Zurich"
"""Timezone used by SQL templates when localizing timestamps/days."""

DEFAULT_OUT_SUBDIR = "btvs_viz"
"""Subdirectory under `--out` where the btvs_viz marts are written."""

# SQL template directory (prefer sql/btvs_viz next to this file, fallback to sql/)
_THIS_DIR = Path(__file__).resolve().parent
SQL_DIR_PRIMARY = _THIS_DIR / "sql" / "btvs_viz"
SQL_DIR_FALLBACK = _THIS_DIR / "sql"

CORE_LONG_SQL = "core_long.sql"
HYST_SQL = "hysteresis_tune_daily.sql"
KPI_SQL = "hysteresis_kpi_daily.sql"
ABS_SQL = "absolute_daily_energy.sql"


@dataclass(frozen=True)
class BuildConfig:
    """Resolved configuration for a single build run.

    Attributes
    ----------
    src_glob:
        DuckDB-compatible glob (POSIX string) pointing to one or more Silver Parquet files.
    out_root:
        Root directory under which the three marts are written (includes DEFAULT_OUT_SUBDIR).
    since_days:
        Optional lookback window in days. If provided, ts_start is clamped to (max - since_days).
    threads:
        DuckDB worker threads.
    verbose:
        If True, print progress and per-year row counts.
    tz:
        Timezone used for day bucketing/localization in SQL templates.
    """

    src_glob: str
    out_root: Path
    since_days: int | None
    threads: int
    verbose: bool
    tz: str = DEFAULT_TZ


# ----------------------------
# Helpers
# ----------------------------


def _echo(verbose: bool, msg: str) -> None:
    """Print a message only when verbose logging is enabled."""
    if verbose:
        click.echo(msg)


def _pick_sql_dir() -> Path:
    """Return the preferred SQL template directory if present, otherwise fallback."""
    return SQL_DIR_PRIMARY if SQL_DIR_PRIMARY.exists() else SQL_DIR_FALLBACK


def _read_text(sql_dir: Path, name: str) -> str:
    """Read a SQL template file from the given directory."""
    path = sql_dir / name
    if not path.exists():
        raise FileNotFoundError(f"SQL template not found: {path}")
    return path.read_text(encoding="utf-8")


def _render_sql(template: str, **params: Any) -> str:
    """Render a SQL template using Python's `str.format`.

    Raises
    ------
    KeyError
        If a required template variable is missing.
    """
    try:
        return template.format(**params)
    except KeyError as e:
        missing = e.args[0]
        raise KeyError(f"Missing SQL template variable: {missing}") from e


def _make_duckdb_connection(threads: int) -> duckdb.DuckDBPyConnection:
    """Create an in-memory DuckDB connection configured for batch mart building."""
    con = duckdb.connect(database=":memory:")
    con.execute(f"PRAGMA threads={int(threads)}")
    con.execute("PRAGMA enable_object_cache=true")
    con.execute("PRAGMA enable_progress_bar=false")
    return con


def _discover_src_glob(silver_dir: Path) -> str:
    """Discover BTVS summary Parquet(s) under Silver and return a DuckDB glob string.

    The build tolerates multiple naming schemes. We prefer returning a glob (not a
    single file) so the query naturally spans year-sharded files.

    Parameters
    ----------
    silver_dir:
        Directory containing Silver Parquet outputs.

    Returns
    -------
    str
        POSIX path string suitable for DuckDB `read_parquet('...')`.

    Raises
    ------
    FileNotFoundError
        If no candidate files are found.
    """
    patterns = [
        "BTVS_*_summary_*.parquet",
        "BTVS*_summary*.parquet",
        "BTVS*.parquet",
    ]
    for pat in patterns:
        matches = sorted(silver_dir.glob(pat))
        if matches:
            return (silver_dir / pat).resolve().as_posix()

    raise FileNotFoundError(f"No BTVS summary parquet found under silver={silver_dir}. Tried patterns: {patterns}")


def _valid_predicate(con: duckdb.DuckDBPyConnection, src_glob: str, verbose: bool) -> str:
    """Return a validity predicate for SQL templates.

    If the input Parquet schema has an `is_valid` column, return `is_valid = TRUE`.
    Otherwise, return `TRUE` (no filtering).

    This makes the mart builder tolerant to older datasets that lack validity flags.
    """
    try:
        cols = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{src_glob}')").fetchall()]
    except Exception as e:
        _echo(verbose, f"[btvs_viz] warning: DESCRIBE failed; skipping valid filter. ({e})")
        return "TRUE"

    if "is_valid" in cols:
        return "is_valid = TRUE"

    _echo(verbose, "[btvs_viz] note: no 'is_valid' column; skipping valid-only filter")
    return "TRUE"


def _infer_time_window(
    con: duckdb.DuckDBPyConnection,
    src_glob: str,
    since_days: int | None,
) -> tuple[str, str]:
    """Infer the half-open time window [ts_start, ts_end) from the source data.

    Rules
    -----
    - ts_end: max(timestamp) + 1 second (exclusive).
    - ts_start:
        - if since_days is None: min(timestamp)
        - else: (max(timestamp) - since_days) clamped to min(timestamp)

    Parameters
    ----------
    con:
        DuckDB connection.
    src_glob:
        DuckDB glob for `read_parquet`.
    since_days:
        Optional lookback window.

    Returns
    -------
    tuple[str, str]
        (ts_start, ts_end) as ISO strings. DuckDB will parse them as TIMESTAMPTZ.
    """
    row = con.execute(f"SELECT min(timestamp) AS mn, max(timestamp) AS mx FROM read_parquet('{src_glob}')").fetchone()

    if row is None or row[0] is None or row[1] is None:
        raise ValueError(f"Could not infer timestamp bounds from source: {src_glob}")

    mn, mx = row[0], row[1]
    ts_end_dt = mx + timedelta(seconds=1)

    if since_days is None:
        ts_start_dt = mn
    else:
        candidate = mx - timedelta(days=int(since_days))
        ts_start_dt = candidate if candidate > mn else mn

    return ts_start_dt.isoformat(sep=" "), ts_end_dt.isoformat(sep=" ")


def _parse_iso_dt(s: str) -> datetime:
    """Parse an ISO datetime string (including offsets) into a `datetime`."""
    # DuckDB-produced isoformat typically parses via fromisoformat (supports offsets).
    return datetime.fromisoformat(s)


def _years_in_window(ts_start: str, ts_end: str) -> list[int]:
    """Return calendar years touched by the half-open window [ts_start, ts_end).

    The build writes one Parquet file per year for each mart.
    """
    start_dt = _parse_iso_dt(ts_start)
    end_dt = _parse_iso_dt(ts_end)

    # Convert end to inclusive boundary by subtracting 1 second (safe because we add +1s in inference).
    end_inclusive = end_dt - timedelta(seconds=1)

    y0 = start_dt.year
    y1 = end_inclusive.year
    return list(range(y0, y1 + 1))


def _atomic_replace(tmp_path: Path, final_path: Path) -> None:
    """Atomically replace `final_path` with `tmp_path`.

    This is a best-effort atomic publish on POSIX when both paths are on the same filesystem.
    """
    os.replace(tmp_path.as_posix(), final_path.as_posix())


def _atomic_copy_query_to_parquet(
    con: duckdb.DuckDBPyConnection,
    query_sql: str,
    out_file: Path,
    order_by_sql: str | None = None,
) -> None:
    """Execute a query and write Parquet atomically.

    The query is wrapped in a `SELECT * FROM (...)` and optionally ordered to improve
    clustering within the output file. Output is written to `<file>.tmp` and then
    atomically replaced into place.

    Parameters
    ----------
    con:
        DuckDB connection.
    query_sql:
        SQL query that produces the output rows.
    out_file:
        Destination Parquet file path.
    order_by_sql:
        Optional ORDER BY clause (without the "ORDER BY" keyword).
    """
    out_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = out_file.with_suffix(out_file.suffix + ".tmp")

    if tmp_file.exists():
        tmp_file.unlink()

    select_sql = f"SELECT * FROM ({query_sql})"
    if order_by_sql:
        select_sql = f"{select_sql} ORDER BY {order_by_sql}"

    con.execute(
        f"""
        COPY (
            {select_sql}
        )
        TO '{tmp_file.as_posix()}'
        (FORMAT PARQUET, COMPRESSION ZSTD);
        """
    )

    _atomic_replace(tmp_file, out_file)


def _year_filter(sql: str, year: int) -> str:
    """Wrap a SQL statement with a year filter on the `day` column.

    Assumes the underlying query produces a `day` DATE column.

    The resulting SQL is:
        SELECT * FROM (<sql>) WHERE day >= DATE 'YYYY-01-01' AND day < DATE 'YYYY+1-01-01'
    """
    y0 = f"{year:04d}-01-01"
    y1 = f"{year + 1:04d}-01-01"
    return f"SELECT * FROM ({sql}) WHERE day >= DATE '{y0}' AND day < DATE '{y1}'"


# ----------------------------
# Main build (plain function)
# ----------------------------


def build(
    silver: Path,
    out: Path,
    since_days: int | None,
    threads: int,
    verbose: bool,
) -> None:
    """Build all BTVS viz marts from Silver.

    This is the plain-function entrypoint used by `cli/marts.py`. It renders SQL templates,
    executes them in DuckDB, and writes year-sharded Parquet outputs.

    Parameters
    ----------
    silver:
        Silver root directory containing the BTVS summary Parquet inputs.
    out:
        Root directory for gold marts. Outputs are written under `<out>/btvs_viz/`.
    since_days:
        Optional lookback window. When set, restrict the build to recent data.
    threads:
        DuckDB worker threads.
    verbose:
        If True, print configuration, detected years, and per-year row counts.

    Output layout
    -------------
    <out>/btvs_viz/
        hysteresis_tune_daily/<YEAR>.parquet
        hysteresis_kpi_daily/<YEAR>.parquet
        absolute_daily_energy/<YEAR>.parquet
    """
    silver = silver.resolve()
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=True)

    src_glob = _discover_src_glob(silver)
    out_root = (out / DEFAULT_OUT_SUBDIR).resolve()

    cfg = BuildConfig(
        src_glob=src_glob,
        out_root=out_root,
        since_days=since_days,
        threads=threads,
        verbose=verbose,
        tz=DEFAULT_TZ,
    )

    _echo(cfg.verbose, f"[btvs_viz] silver={silver}")
    _echo(cfg.verbose, f"[btvs_viz] out_root={cfg.out_root}")
    _echo(cfg.verbose, f"[btvs_viz] src_glob={cfg.src_glob}")
    _echo(cfg.verbose, f"[btvs_viz] since_days={cfg.since_days}")
    _echo(cfg.verbose, f"[btvs_viz] threads={cfg.threads}")

    # Output dirs (one file per YEAR per mart)
    out_hyst_dir = cfg.out_root / "hysteresis_tune_daily"
    out_kpi_dir = cfg.out_root / "hysteresis_kpi_daily"
    out_abs_dir = cfg.out_root / "absolute_daily_energy"
    out_hyst_dir.mkdir(parents=True, exist_ok=True)
    out_kpi_dir.mkdir(parents=True, exist_ok=True)
    out_abs_dir.mkdir(parents=True, exist_ok=True)

    sql_dir = _pick_sql_dir()
    _echo(cfg.verbose, f"[btvs_viz] sql_dir={sql_dir}")

    con = _make_duckdb_connection(cfg.threads)
    try:
        valid_pred = _valid_predicate(con, cfg.src_glob, cfg.verbose)
        ts_start, ts_end = _infer_time_window(con, cfg.src_glob, cfg.since_days)

        _echo(cfg.verbose, f"[btvs_viz] ts_start={ts_start}")
        _echo(cfg.verbose, f"[btvs_viz] ts_end={ts_end}")

        years = _years_in_window(ts_start, ts_end)
        _echo(cfg.verbose, f"[btvs_viz] years={years}")

        # Quote identifiers for safe inclusion in SQL.
        param_list_sql = ", ".join([f'"{c}"' for c in PARAM_COLS])

        tpl_core_long = _read_text(sql_dir, CORE_LONG_SQL)
        tpl_hyst = _read_text(sql_dir, HYST_SQL)
        tpl_kpi = _read_text(sql_dir, KPI_SQL)
        tpl_abs = _read_text(sql_dir, ABS_SQL)

        # CORE_LONG is used as a CTE-like inline query by other templates.
        core_long_sql = _render_sql(
            tpl_core_long,
            SRC=cfg.src_glob,
            TS_START=ts_start,
            TS_END=ts_end,
            TZ=cfg.tz,
            VALID_PREDICATE=valid_pred,
            PARAM_LIST=param_list_sql,
        ).strip()

        hysteresis_sql = _render_sql(
            tpl_hyst,
            CORE_LONG=core_long_sql,
            PARAM_LIST=param_list_sql,
        ).strip()

        kpi_sql = _render_sql(
            tpl_kpi,
            HYSTERESIS_TUNE_DAILY=hysteresis_sql,
        ).strip()

        absolute_sql = _render_sql(
            tpl_abs,
            CORE_LONG=core_long_sql,
            PARAM_LIST=param_list_sql,
        ).strip()

        # Build each year file separately (atomic publish)
        for y in years:
            out_hyst_file = out_hyst_dir / f"{y}.parquet"
            out_kpi_file = out_kpi_dir / f"{y}.parquet"
            out_abs_file = out_abs_dir / f"{y}.parquet"

            hyst_y = _year_filter(hysteresis_sql, y)
            kpi_y = _year_filter(kpi_sql, y)
            abs_y = _year_filter(absolute_sql, y)

            _echo(cfg.verbose, f"[btvs_viz] writing year={y}")

            # Optional clustering to improve pruning inside the year file
            _atomic_copy_query_to_parquet(
                con,
                hyst_y,
                out_hyst_file,
                order_by_sql="day, param, tune_energy, tune_id",
            )
            _atomic_copy_query_to_parquet(
                con,
                kpi_y,
                out_kpi_file,
                order_by_sql="day, param",
            )
            _atomic_copy_query_to_parquet(
                con,
                abs_y,
                out_abs_file,
                order_by_sql="tune_energy, day, param",
            )

            if cfg.verbose:
                hyst_rows = con.execute(f"SELECT COUNT(*) FROM read_parquet('{out_hyst_file.as_posix()}')").fetchone()[0]
                kpi_rows = con.execute(f"SELECT COUNT(*) FROM read_parquet('{out_kpi_file.as_posix()}')").fetchone()[0]
                abs_rows = con.execute(f"SELECT COUNT(*) FROM read_parquet('{out_abs_file.as_posix()}')").fetchone()[0]
                click.echo(f"[btvs_viz] year={y} wrote hysteresis_tune_daily: {hyst_rows} rows -> {out_hyst_file}")
                click.echo(f"[btvs_viz] year={y} wrote hysteresis_kpi_daily : {kpi_rows} rows -> {out_kpi_file}")
                click.echo(f"[btvs_viz] year={y} wrote absolute_daily_energy: {abs_rows} rows -> {out_abs_file}")

    finally:
        con.close()


# ----------------------------
# Click entrypoint (so ctx.invoke works)
# ----------------------------


@click.command(
    help="Build the BTVS viz marts (hysteresis/kpi/absolute) from Silver and write Parquet (one file per year)."
)
@click.option(
    "--silver",
    type=click.Path(path_type=Path, exists=True, file_okay=False),
    default=DEFAULT_SILVER,
    show_default=True,
)
@click.option(
    "--out",
    type=click.Path(path_type=Path, file_okay=False),
    default=DEFAULT_GOLD_MARTS,
    show_default=True,
)
@click.option("--since-days", type=int, default=None, help="Only include recent rows (e.g. 7).")
@click.option("--threads", type=int, default=max(1, os.cpu_count() or 1), show_default=True)
@click.option("--verbose", is_flag=True)
def main(silver: Path, out: Path, since_days: int | None, threads: int, verbose: bool) -> None:
    """Click entrypoint for building the BTVS viz marts."""
    build(silver=silver, out=out, since_days=since_days, threads=threads, verbose=verbose)


if __name__ == "__main__":
    main()
