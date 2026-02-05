from __future__ import annotations

import os
from pathlib import Path

import click
import duckdb

from cpt_ops_log_pipeline.gold.sql_utils import render_sql_safe

"""
Gold mart builder: FMA/DMAD pairs mart

This module builds a Parquet mart derived from the BTVS summary tables in Silver.
It is intended to provide a compact dataset focused on the FMA/DMAD pair features
used by downstream dashboards/analysis.

The mart is produced by executing a parameterized SQL template:

    sql/dmad_fma_pairs_mart.sql

The template is rendered using `render_sql_safe`, which is responsible for:
- injecting input/output paths safely (avoiding raw string concatenation pitfalls)
- optionally applying a "recent data" filter based on `since_days`
- normalizing path formatting for DuckDB (POSIX-style)

Outputs
-------
By default, the SQL writes a Parquet file into the provided `--out` directory.
The expected output filename is:

    btvs_fma_pairs_mart.parquet

(Exact naming is controlled by the SQL template.)

Runtime notes
-------------
- This command uses DuckDB directly and sets pragmatic defaults:
  - PRAGMA threads=<threads>
  - PRAGMA enable_object_cache=true
- Verbose mode prints resolved paths and (after execution) a row count read from
  the produced Parquet file.
"""


SQL_FILE = Path(__file__).with_suffix("").parent / "sql" / "dmad_fma_pairs_mart.sql"
"""Path to the SQL template used to build the mart."""


@click.command(help="Build FMA/DMAD pairs mart from BTVS summary and write Parquet.")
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
@click.option("--since-days", type=int, default=None, help="Optional: only recent rows (e.g., 7).")
@click.option("--threads", type=int, default=max(1, os.cpu_count() or 1), show_default=True)
@click.option("--verbose", is_flag=True)
def main(silver: Path, out: Path, since_days: int | None, threads: int, verbose: bool):
    """Build the FMA/DMAD pairs mart and write Parquet.

    Parameters
    ----------
    silver:
        Silver root directory containing the BTVS summary Parquet inputs.
    out:
        Output directory for the generated mart Parquet file(s).
    since_days:
        Optional lookback window in days. If provided, the SQL template is rendered
        with an additional predicate restricting the input window.
    threads:
        DuckDB worker threads.
    verbose:
        If True, print configuration and a post-write row count.
    """
    out.mkdir(parents=True, exist_ok=True)

    # Read SQL template and render safely
    sql_template = SQL_FILE.read_text(encoding="utf-8")
    sql = render_sql_safe(sql_template, silver, out, since_days)

    if verbose:
        click.echo(f"[btvs_fma_pairs_mart] silver={silver}")
        click.echo(f"[btvs_fma_pairs_mart] out={out}")
        if since_days:
            click.echo(f"[btvs_fma_pairs_mart] since_days={since_days}")

    con = duckdb.connect()
    con.execute(f"PRAGMA threads={threads}")
    con.execute("PRAGMA enable_object_cache=true")
    con.execute(sql)

    if verbose:
        dest = out / "btvs_fma_pairs_mart.parquet"
        rows = con.execute(f"SELECT COUNT(*) FROM read_parquet('{dest.resolve().as_posix()}')").fetchone()[0]
        click.echo(f"[btvs_fma_pairs_mart] wrote {rows} rows -> {dest}")


if __name__ == "__main__":
    main()
