# src/cpt_ops_log_pipeline/io/parquet_io.py
from __future__ import annotations

from pathlib import Path
from typing import Dict, Iterable, Optional

import duckdb
import pandas as pd

"""
Parquet I/O helpers for stage boundaries (Bronze/Silver/Gold) using DuckDB.

The pipeline frequently needs to persist multiple Pandas DataFrames as Parquet
(one file per logical table) and later load them back as a dict keyed by table
name. DuckDB is used as a lightweight Parquet engine here because it:

- writes Parquet efficiently from in-memory DataFrames,
- reads Parquet quickly without requiring additional I/O libraries in code paths,
- provides stable behavior across platforms.

Conventions
-----------
- A "table bundle" is represented as `Dict[str, pd.DataFrame]`.
- When writing, each key is written to `<out_dir>/<name>.parquet`.
- When reading, the stem of each Parquet filename becomes the dict key.

Notes
-----
- These helpers do not attempt to enforce schemas; schema enforcement is handled
  earlier (e.g., Bronze CSV parsing) or later (Silver transforms).
- For large datasets, consider writing directly from DuckDB SQL to Parquet
  (COPY ...) rather than materializing large DataFrames in Python.
"""


def save_parquet_dict(
    dfs: Dict[str, pd.DataFrame],
    out_dir: Path | str,
    *,
    compression: str = "ZSTD",
    overwrite: bool = True,
) -> Dict[str, Path]:
    """Write a dict of DataFrames to Parquet files (one file per key).

    Parameters
    ----------
    dfs:
        Mapping of table name -> DataFrame to write.
    out_dir:
        Output directory where Parquet files are created.
    compression:
        Parquet compression codec name understood by DuckDB (e.g., "ZSTD", "SNAPPY").
    overwrite:
        If False, raise FileExistsError when a target file already exists.

    Returns
    -------
    Dict[str, Path]
        Mapping of table name -> written Parquet file path.

    Raises
    ------
    FileExistsError
        If overwrite=False and any output file already exists.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    con = duckdb.connect(database=":memory:")
    try:
        written: Dict[str, Path] = {}
        for name, df in dfs.items():
            target = out_dir / f"{name}.parquet"
            if target.exists() and not overwrite:
                raise FileExistsError(f"Refusing to overwrite existing file: {target}")

            # Register a temporary DuckDB view over the in-memory DataFrame.
            con.register("t", df)
            con.execute(
                f"""
                COPY (SELECT * FROM t)
                TO '{target.as_posix()}'
                (FORMAT PARQUET, COMPRESSION {compression});
                """
            )
            con.unregister("t")
            written[name] = target
        return written
    finally:
        con.close()


def read_parquet_dict(
    in_dir: Path | str,
    *,
    pattern: str = "*.parquet",
    columns: Optional[Iterable[str]] = None,
) -> Dict[str, pd.DataFrame]:
    """Read a directory of Parquet files into a dict of DataFrames.

    Each file matching `pattern` is read via DuckDB and returned as a DataFrame.
    The dict key is the filename stem (e.g., `Monitor_statistics_2026.parquet`
    becomes `"Monitor_statistics_2026"`).

    Parameters
    ----------
    in_dir:
        Directory containing Parquet files.
    pattern:
        Glob pattern to select files under `in_dir`.
    columns:
        Optional iterable of column names to project. If None, reads all columns.

    Returns
    -------
    Dict[str, pandas.DataFrame]
        Mapping of file stem -> loaded DataFrame.

    Raises
    ------
    FileNotFoundError
        If `in_dir` does not exist.
    """
    in_path = Path(in_dir)
    if not in_path.exists():
        raise FileNotFoundError(f"Input directory not found: {in_path}")

    con = duckdb.connect(database=":memory:")
    try:
        out: Dict[str, pd.DataFrame] = {}
        cols_sql = "*"
        if columns:
            # Quote identifiers defensively.
            cols_sql = ", ".join([f'"{c}"' for c in columns])

        for p in sorted(in_path.glob(pattern)):
            if p.is_file():
                out[p.stem] = con.execute(f"SELECT {cols_sql} FROM read_parquet('{p.as_posix()}')").df()
        return out
    finally:
        con.close()
