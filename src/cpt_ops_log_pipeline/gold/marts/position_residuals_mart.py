from __future__ import annotations

import os
from pathlib import Path

import click
import duckdb

from cpt_ops_log_pipeline.gold.sql_utils import render_sql_safe

"""
Gold mart builder: position_residuals mart

This module builds a Parquet mart derived from the Silver-layer position residuals
inputs. The mart is produced by executing a parameterized SQL template:

    sql/position_residuals_mart.sql

The SQL template is rendered using `render_sql_safe`, which is responsible for:
- safely injecting filesystem paths (Silver input directory, output directory)
- optionally adding a recency filter controlled by `since_days`
- normalizing paths for DuckDB compatibility

Outputs
-------
By default, the SQL writes:

    position_residuals_mart.parquet

into the provided `--out` directory. (Exact output naming is controlled by the SQL
template; this module assumes the conventional filename above for verbose row counts.)

Runtime notes
-------------
- Uses DuckDB in-process.
- Pragmas are applied in Python (not inside SQL):
  - PRAGMA threads=<threads>
  - PRAGMA enable_object_cache=true
  - PRAGMA enable_progress_bar=true (useful in interactive runs)

This command is designed to be invoked directly (as a CLI) or indirectly through the
pipeline mart orchestrator (`cli/marts.py`) which uses Click's invocation mechanisms.
"""


SQL_FILE = Path(__file__).with_suffix("").parent / "sql" / "position_residuals_mart.sql"
"""Path to the SQL template used to build the position_residuals mart."""


@click.command(help="Build the position_residuals mart and save Parquet under data/gold/marts/.")
@click.option(
    "--silver",
    type=click.Path(path_type=Path, exists=True, file_okay=False),
    required=True,
)
@click.option(
    "--out",
    type=click.Path(path_type=Path, file_okay=False),
    default=Path("data/gold/marts"),
    show_default=True,
)
@click.option("--since-days", type=int, default=None, help="Only include recent data (e.g., 7).")
@click.option("--threads", type=int, default=max(1, os.cpu_count() or 1), show_default=True)
@click.option("--verbose", is_flag=True)
def main(silver: Path, out: Path, since_days: int | None, threads: int, verbose: bool):
    """Build and write the position_residuals mart.

    Parameters
    ----------
    silver:
        Silver root directory (contains the Parquet inputs referenced by the SQL template).
    out:
        Output directory for the generated mart Parquet file(s).
    since_days:
        Optional lookback window (days). If provided, `render_sql_safe` renders the SQL
        with an additional predicate restricting the input window.
    threads:
        DuckDB worker threads to use for query execution.
    verbose:
        If True, prints resolved parameters and a post-write row count.
    """
    out.mkdir(parents=True, exist_ok=True)

    # Read SQL template and render safely
    sql_template = SQL_FILE.read_text(encoding="utf-8")
    sql = render_sql_safe(sql_template, silver, out, since_days)

    if verbose:
        click.echo(f"[position_residuals_mart] silver={silver}")
        click.echo(f"[position_residuals_mart] out={out}")
        if since_days:
            click.echo(f"[position_residuals_mart] since_days={since_days}")

    con = duckdb.connect()
    con.execute(f"PRAGMA threads={threads}")
    con.execute("PRAGMA enable_object_cache=true")
    con.execute("PRAGMA enable_progress_bar=true")

    con.execute(sql)

    if verbose:
        dest = out / "position_residuals_mart.parquet"
        # DuckDB prefers POSIX paths; replace backslashes on Windows.
        rows = con.execute(f"SELECT COUNT(*) FROM read_parquet('{str(dest).replace('\\\\', '/')}')").fetchone()[0]
        click.echo(f"[position_residuals_mart] wrote {rows} rows to {dest}")


if __name__ == "__main__":
    main()
