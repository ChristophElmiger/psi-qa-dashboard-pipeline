from __future__ import annotations

import os
from pathlib import Path

import click
import duckdb

# Import the safe SQL renderer
from cpt_ops_log_pipeline.gold.sql_utils import render_sql_safe

SQL_FILE = Path(__file__).with_suffix("").parent / "sql" / "btvs_ama_mart.sql"

"""
Gold mart builder: btvs_ama_mart

This module builds a dashboard-oriented mart (`btvs_ama_mart.parquet`) from Silver
inputs using a DuckDB SQL template.

Inputs / Outputs
----------------
- Input:  Silver Parquet tables under the provided `--silver` directory.
- Output: A Parquet file written under `--out` (default: data/gold/marts).

How it works
------------
1) Read the SQL template file `sql/btvs_ama_mart.sql`.
2) Render it with `render_sql_safe(...)`, which safely substitutes:
   - the Silver root path
   - the output path
   - an optional `since_days` filter window
3) Execute the rendered SQL in DuckDB with a few pragmas set from Python.
4) Optionally print a row count for the output Parquet in verbose mode.

Operational notes
-----------------
- This module is intended to be invoked via the `cpt-ops-marts` CLI, but it can also
  be run standalone.
- Paths are passed through a "safe SQL renderer" to avoid SQL-injection style issues
  and to ensure paths are DuckDB-compatible.
"""


@click.command(help="Build the btvs_ama_mart from Silver and save Parquet under data/gold/marts/.")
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
    """Build the `btvs_ama_mart.parquet` mart.

    Parameters
    ----------
    silver:
        Silver root directory containing the Parquet inputs referenced by the SQL template.
    out:
        Output directory where the mart Parquet is written.
    since_days:
        Optional lookback window in days (template-dependent). When provided, the rendered SQL
        should filter inputs to only recent data.
    threads:
        DuckDB worker threads.
    verbose:
        If True, print paths, window, and an output row count after execution.
    """
    out.mkdir(parents=True, exist_ok=True)

    sql_template = SQL_FILE.read_text(encoding="utf-8")
    sql = render_sql_safe(sql_template, silver, out, since_days)

    if verbose:
        click.echo(f"[btvs_ama_mart] silver={silver}")
        click.echo(f"[btvs_ama_mart] out={out}")
        if since_days:
            click.echo(f"[btvs_ama_mart] since_days={since_days}")

    con = duckdb.connect()
    con.execute(f"PRAGMA threads={threads}")
    con.execute("PRAGMA enable_object_cache=true")
    con.execute("PRAGMA enable_progress_bar=true")

    con.execute(sql)

    if verbose:
        dest = out / "btvs_ama_mart.parquet"
        dest_sql = str(dest).replace("\\", "/")
        rows = con.execute(f"SELECT COUNT(*) FROM read_parquet('{dest_sql}')").fetchone()[0]
        click.echo(f"[btvs_ama_mart] wrote {rows} rows to {dest}")


if __name__ == "__main__":
    main()
