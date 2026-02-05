from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import click
import duckdb

# Prefer centralized defaults; fall back to literals if unavailable
try:
    from cpt_shared import GOLD_MARTS as DEFAULT_GOLD_MARTS
    from cpt_shared import SILVER as DEFAULT_SILVER
except Exception:
    DEFAULT_SILVER = Path("data/silver")
    DEFAULT_GOLD_MARTS = Path("data/gold/marts")


# Prefer the canonical helpers; fall back to local module for dev/testing
try:
    from cpt_ops_log_pipeline.gold.sql_utils import (
        atomic_copy_to_parquet,
        render_sql_safe,
        validate_glob_for_sql,
    )
except Exception:
    from sql_utils import atomic_copy_to_parquet, render_sql_safe, validate_glob_for_sql

"""
Gold mart builder: btvs_lr_pairs_daily.parquet

This module builds a compact mart used by the dashboard "BTVS Pair Drifts" view.
It aggregates daily left/right medians for specific BTVS pairs and writes a single
Parquet file:

    <out>/btvs_lr_pairs_daily.parquet

Inputs / Outputs
----------------
- Input:  Silver Parquet tables matching `BTVS_*_summary_f3.parquet` under `--silver`.
- Output: Gold mart Parquet under `--out` (default: cpt_shared.GOLD_MARTS or data/gold/marts).

How it works
------------
1) Validate that the source wildcard matches at least one file (fail fast).
2) Read the SQL template from `sql/btvs_lr_pairs_daily.sql`.
3) Render the SQL safely using `render_sql_safe(...)`:
   - substitutes directory paths (Silver root and output root)
   - injects an optional "recent window" filter when `since_days` is provided
4) Inject a validity predicate (`{VALID_SQL}`) to optionally filter to `is_valid = TRUE`.
5) Execute the query in DuckDB and write the output atomically via `atomic_copy_to_parquet(...)`.

Entry points
------------
- `build(...)`: plain function entrypoint (used by the marts orchestrator).
- `main(...)`: Click command for standalone execution.

Notes
-----
- The SQL template is expected to reference `{SILVER}` (and optionally `{OUT}` / `{WHERE_RECENT}`),
  and to contain a `{VALID_SQL}` placeholder for the validity filter injection.
- The helper `atomic_copy_to_parquet` handles semicolon stripping and atomic replacement so partially
  written files are avoided.
"""


@dataclass(frozen=True)
class MartSpec:
    """Static specification for this mart build.

    Attributes
    ----------
    out_file:
        Output Parquet file name written under the `out` directory.
    src_glob:
        Source wildcard pattern under the Silver directory (must match at least one file).
    sql_file:
        SQL template file name located under the module-local `sql/` directory.
    """

    out_file: str = "btvs_lr_pairs_daily.parquet"
    src_glob: str = "BTVS_*_summary_f3.parquet"
    sql_file: str = "btvs_lr_pairs_daily.sql"


def _read_text(p: Path) -> str:
    """Read a UTF-8 text file and return its contents."""
    return p.read_text(encoding="utf-8")


def _sql_dir() -> Path:
    """Return the directory containing SQL templates for this module."""
    # expects: <this_file_dir>/sql/btvs_lr_pairs_daily.sql
    return Path(__file__).resolve().parent / "sql"


def build(
    *,
    silver: Path = DEFAULT_SILVER,
    out: Path = DEFAULT_GOLD_MARTS,
    since_days: int | None = None,
    threads: int = 8,
    verbose: bool = False,
    valid_only: bool = True,
) -> Path:
    """Build the BTVS left/right pairs daily mart and return the output path.

    Parameters
    ----------
    silver:
        Silver root directory containing the input Parquet files.
    out:
        Output directory for Gold marts.
    since_days:
        Optional lookback window (in days). If provided, the rendered SQL is expected
        to restrict to recent rows (template-dependent).
    threads:
        DuckDB worker threads.
    verbose:
        If True, print basic configuration and output location.
    valid_only:
        If True, restrict results to rows where `is_valid = TRUE` (implemented by injecting
        a predicate into the SQL template via `{VALID_SQL}`).

    Returns
    -------
    pathlib.Path
        Full path to the written Parquet mart.

    Raises
    ------
    Exception
        Propagates validation and DuckDB execution errors. (If you want fail-soft behavior
        in the orchestrator, catch exceptions at the caller and continue.)
    """
    spec = MartSpec()

    silver = Path(silver)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)

    # Fail fast if the wildcard source matches nothing
    validate_glob_for_sql(silver, spec.src_glob)

    sql_path = _sql_dir() / spec.sql_file
    sql_template = _read_text(sql_path)

    # Render {SILVER} + {WHERE_RECENT} safely (and {OUT} if present in template)
    sql = render_sql_safe(
        sql_template=sql_template,
        silver_dir=silver,
        out_dir=out,
        since_days=since_days,
    )

    # Render validity predicate
    valid_sql = "is_valid = TRUE" if valid_only else "TRUE"
    sql = sql.replace("{VALID_SQL}", valid_sql)

    target = out / spec.out_file

    con = duckdb.connect(database=":memory:")
    con.execute(f"PRAGMA threads={int(threads)};")
    con.execute("PRAGMA enable_progress_bar=false;")
    con.execute("PRAGMA enable_object_cache=true;")

    if verbose:
        click.echo(f"[btvs_lr_pairs_mart] silver={silver.as_posix()}")
        click.echo(f"[btvs_lr_pairs_mart] out={target.as_posix()}")
        click.echo(f"[btvs_lr_pairs_mart] since_days={since_days}")
        click.echo(f"[btvs_lr_pairs_mart] valid_only={valid_only}")

    # Atomic write + semicolon resilience handled by helper
    atomic_copy_to_parquet(
        con=con,
        query_sql=sql,
        out_file=target,
        compression="ZSTD",
        order_by="pair, tune_energy, day",
    )

    con.close()
    return target


@click.command(help="Build BTVS L/R daily medians mart (for drift dashboard).")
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
@click.option("--since-days", type=int, default=None, help="Limit input window (last N days).")
@click.option("--threads", type=int, default=8, show_default=True)
@click.option("--verbose", is_flag=True)
@click.option(
    "--valid-only/--no-valid-only",
    default=True,
    show_default=True,
    help="If enabled, restrict to rows where is_valid = TRUE.",
)
def main(
    silver: Path,
    out: Path,
    since_days: int | None,
    threads: int,
    verbose: bool,
    valid_only: bool,
) -> None:
    """Click entrypoint for building the BTVS L/R daily medians mart."""
    build(
        silver=silver,
        out=out,
        since_days=since_days,
        threads=threads,
        verbose=verbose,
        valid_only=valid_only,
    )
