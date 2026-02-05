# src/cpt_ops_log_pipeline/gold/sql_utils.py

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

import duckdb

"""
SQL utility helpers for GOLD builds and marts.

This module centralizes a few hardening patterns used across DuckDB-based build
scripts:

1) Safe path/glob rendering for SQL templates
--------------------------------------------
Many marts use SQL templates that embed filesystem paths (e.g., read_parquet()).
These helpers normalize paths to POSIX (DuckDB-friendly), ensure the referenced
directories exist, and reject obvious SQL-dangerous characters.

The primary goal is *robustness* and *defense-in-depth* for deployment scripts:
- avoid silent mis-targeting (wrong path)
- fail fast when inputs are missing
- reduce risk from accidental injection-like characters in template variables

2) Template resilience
----------------------
DuckDB COPY (SELECT ...) fails if the subquery ends with a trailing semicolon.
`strip_trailing_semicolons()` makes template SQL tolerant of ending ';'.

3) Atomic publishing of Parquet outputs
---------------------------------------
When pipeline stages run under systemd (or other schedulers), downstream readers
may observe partially written outputs if files are written in-place. The helper
`atomic_copy_to_parquet()` writes to <file>.tmp and then replaces the final path
via `os.replace()`, which is atomic on POSIX when the temp and final paths are on
the same filesystem.

Notes
-----
- These helpers are intentionally conservative: any occurrence of characters that
  commonly enable SQL injection (`'`, `"`, `;`, `--`, `/*`, `*/`) is rejected in
  interpolated path/glob variables.
- DuckDB accepts forward-slash paths on all platforms; using `Path.as_posix()`
  avoids backslash escaping pitfalls.
"""

_UNSAFE_SQL_CHARS = ["'", '"', ";", "--", "/*", "*/"]


def _reject_unsafe_sql_chars(s: str, what: str) -> None:
    """Raise if a string contains characters that are unsafe to embed in SQL.

    Parameters
    ----------
    s:
        The candidate string to validate.
    what:
        Label used for error messages (e.g. "Path", "Glob pattern").

    Raises
    ------
    ValueError
        If `s` contains any token from `_UNSAFE_SQL_CHARS`.
    """
    if any(char in s for char in _UNSAFE_SQL_CHARS):
        raise ValueError(f"{what} contains unsafe characters for SQL: {s}")


def validate_path_for_sql(path: Path) -> str:
    """Validate and normalize a filesystem path for use in SQL literals.

    The returned string is safe to embed into SQL templates such as:

        read_parquet('{PATH}')

    Validation rules
    ----------------
    - Resolves to an absolute path and converts to POSIX form (`as_posix()`).
    - Rejects obvious SQL-dangerous characters.
    - Ensures the path exists.

    Parameters
    ----------
    path:
        Filesystem path to validate.

    Returns
    -------
    str
        Absolute POSIX path string (DuckDB-compatible).

    Raises
    ------
    FileNotFoundError
        If the path does not exist.
    ValueError
        If the resolved path contains unsafe characters for SQL embedding.
    """
    resolved = path.resolve()
    path_str = resolved.as_posix()

    _reject_unsafe_sql_chars(path_str, "Path")

    if not resolved.exists():
        raise FileNotFoundError(f"Path does not exist: {path_str}")

    return path_str


def validate_glob_for_sql(base_dir: Path, pattern: str) -> str:
    """Validate and normalize a glob expression intended for DuckDB SQL.

    This is used for templates that read multiple Parquet files, e.g.:

        read_parquet('{SILVER}/Monitor_statistics_*.parquet')

    Unlike `validate_path_for_sql()`, the final string contains a wildcard and
    may not exist as a literal file path. Instead, we ensure the glob yields at
    least one match under `base_dir`.

    Guarantees
    ----------
    - `base_dir` exists and is a directory.
    - `pattern` does not include unsafe SQL characters.
    - `pattern` does not contain `..` traversal segments.
    - The glob yields at least one match (fails fast if not).
    - Returns a POSIX path string that DuckDB can use.

    Parameters
    ----------
    base_dir:
        Directory under which the glob is evaluated.
    pattern:
        Glob pattern relative to `base_dir` (e.g., "BTVS_*_summary_*.parquet").

    Returns
    -------
    str
        POSIX glob string `<base_dir>/<pattern>` suitable for read_parquet().

    Raises
    ------
    FileNotFoundError
        If `base_dir` does not exist, or the glob matches nothing.
    NotADirectoryError
        If `base_dir` exists but is not a directory.
    ValueError
        If `pattern` contains unsafe SQL characters or traversal segments.
    """
    base_resolved = base_dir.resolve()
    if not base_resolved.exists():
        raise FileNotFoundError(f"Base directory does not exist: {base_resolved.as_posix()}")
    if not base_resolved.is_dir():
        raise NotADirectoryError(f"Base path is not a directory: {base_resolved.as_posix()}")

    _reject_unsafe_sql_chars(pattern, "Glob pattern")

    # Basic path traversal guard; keep it simple and conservative
    if ".." in pattern.replace("\\", "/").split("/"):
        raise ValueError(f"Glob pattern must not contain '..': {pattern}")

    matches = sorted(base_resolved.glob(pattern))
    if not matches:
        raise FileNotFoundError(f"No files match pattern '{pattern}' under {base_resolved.as_posix()}")

    return (base_resolved / pattern).as_posix()


def strip_trailing_semicolons(sql: str) -> str:
    """Strip trailing semicolons from a SQL string.

    DuckDB COPY ( <subquery> ) cannot include a trailing ';' in the subquery.
    This helper makes templates resilient.

    Examples
    --------
    - OK:
        COPY ( SELECT ... ) TO 'x.parquet'
    - Not OK:
        COPY ( SELECT ...; ) TO 'x.parquet'

    Parameters
    ----------
    sql:
        SQL string that may end with one or more semicolons.

    Returns
    -------
    str
        SQL without trailing semicolons and trailing whitespace.
    """
    s = sql.strip()
    while s.endswith(";"):
        s = s[:-1].rstrip()
    return s


def render_sql_safe(sql_template: str, silver_dir: Path, out_dir: Path, since_days: int | None) -> str:
    """Render a legacy mart SQL template with safe filesystem substitutions.

    This helper is kept for backwards compatibility with templates that use:

      - {SILVER}: base directory for inputs (Parquet files)
      - {OUT}: output directory for COPY TO destinations
      - {WHERE_RECENT}: optional recency predicate fragment

    The function validates and normalizes the directories, and constructs a
    conservative recency predicate based on DuckDB's `now()`.

    Parameters
    ----------
    sql_template:
        Raw SQL template containing placeholders {SILVER}, {OUT}, {WHERE_RECENT}.
    silver_dir:
        Input directory (must exist).
    out_dir:
        Output directory (created if needed).
    since_days:
        If a positive integer, inject:
            AND timestamp >= now() - INTERVAL <since_days> DAY
        Otherwise inject an empty string.

    Returns
    -------
    str
        Rendered SQL with safe, normalized substitutions applied.

    Raises
    ------
    FileNotFoundError
        If `silver_dir` does not exist.
    ValueError
        If directories contain unsafe characters or since_days is invalid.
    """
    silver_safe = validate_path_for_sql(silver_dir)

    out_dir.mkdir(parents=True, exist_ok=True)
    out_safe = validate_path_for_sql(out_dir)

    if since_days and since_days > 0:
        if not isinstance(since_days, int) or since_days < 0:
            raise ValueError(f"Invalid since_days: {since_days}")
        where_recent = f"AND timestamp >= now() - INTERVAL {since_days} DAY"
    else:
        where_recent = ""

    sql = sql_template.replace("{SILVER}", silver_safe)
    sql = sql.replace("{OUT}", out_safe)
    sql = sql.replace("{WHERE_RECENT}", where_recent)

    return sql


def atomic_copy_to_parquet(
    con: duckdb.DuckDBPyConnection,
    query_sql: str,
    out_file: Path,
    *,
    compression: str = "ZSTD",
    order_by: Optional[str] = None,
) -> None:
    """Write a Parquet file via DuckDB COPY with atomic publish semantics.

    Procedure
    ---------
    1) Execute DuckDB COPY to a temporary file: `<out_file>.tmp`
    2) Replace the final path using `os.replace(tmp, out_file)`

    Additional behavior
    -------------------
    - Trailing semicolons are stripped from `query_sql` to keep COPY subqueries valid.
    - If `order_by` is provided, it is applied to the SELECT before COPY to provide
      basic clustering (useful for Parquet pruning).

    Parameters
    ----------
    con:
        DuckDB connection.
    query_sql:
        SQL statement producing the rows to export. Can be a complex SELECT; it
        will be wrapped as `SELECT * FROM ({query_sql})`.
    out_file:
        Destination Parquet path.
    compression:
        DuckDB Parquet compression codec (default: ZSTD).
    order_by:
        Optional ORDER BY clause (without the "ORDER BY" prefix).

    Raises
    ------
    duckdb.Error
        If DuckDB fails to execute COPY (e.g., invalid SQL, permission issues).
    OSError
        If the filesystem replace fails (e.g., cross-device rename).
    """
    out_file.parent.mkdir(parents=True, exist_ok=True)

    tmp_file = out_file.with_suffix(out_file.suffix + ".tmp")
    if tmp_file.exists():
        tmp_file.unlink()

    q = strip_trailing_semicolons(query_sql)
    select_sql = f"SELECT * FROM ({q})"
    if order_by:
        select_sql = f"{select_sql} ORDER BY {order_by}"

    con.execute(
        f"""
        COPY (
          {select_sql}
        )
        TO '{tmp_file.as_posix()}'
        (FORMAT PARQUET, COMPRESSION {compression});
        """
    )

    os.replace(tmp_file.as_posix(), out_file.as_posix())
