import re
from typing import Iterable

"""
Small metadata/name helpers used throughout the pipeline.

This module contains:
- `iter_tables`: iterate over entries in a `fileinfo` mapping with optional
  glob filtering (useful for CLI `--pattern` selection).
- `strip_year_token`: normalize table/file stems by removing a standalone
  `_YYYY` segment so that metadata can be keyed by a "base name" independent
  of year sharding.

These helpers are intentionally lightweight and side-effect free.
"""


def iter_tables(fileinfo: dict, patterns: Iterable[str] | None) -> Iterable[tuple[str, dict]]:
    """Yield `(table_name, table_meta)` from a fileinfo mapping, with optional glob filtering.

    Parameters
    ----------
    fileinfo:
        Mapping of table/file stem -> metadata dict. This is typically sourced from
        metadata manifests (e.g., `fileinfo.json`) or interpreter caches.
    patterns:
        Optional iterable of Unix shell-style globs (as used by `fnmatch`), e.g.
        `("BTVS_*", "Monitor_statistics_*")`.

        If None or empty, all items are yielded.

    Yields
    ------
    tuple[str, dict]
        `(name, meta)` pairs in the iteration order of `fileinfo`.

    Notes
    -----
    - Matching uses `fnmatch.fnmatch`, so patterns like `*`, `?`, and `[]`
      character classes are supported.
    - No normalization is applied to names before matching; callers should
      pass patterns appropriate to their naming conventions.
    """
    if not patterns:
        yield from fileinfo.items()
        return

    import fnmatch

    pats = list(patterns)
    for name, meta in fileinfo.items():
        if any(fnmatch.fnmatch(name, p) for p in pats):
            yield name, meta


_YEAR_TOKEN = re.compile(r"_(19|20)\d{2}(?=_|$)")
"""Regex that matches a standalone year segment like `_2025` in a stem.

The lookahead `(?=_|$)` ensures we only remove `_YYYY` when it is a full token,
i.e. followed by another underscore or the end of the string. This avoids
accidentally stripping digits that are part of longer identifiers.
"""


def strip_year_token(name: str) -> str:
    """Remove a standalone `_YYYY` year token from a table/file stem.

    This is used to support year-sharded datasets while keeping metadata keyed
    by a stable "base name" (year-agnostic). Only removes segments that match
    the pattern `_(19|20)YY` and appear as their own token.

    Examples
    --------
    - `"BTVS_2025_summary_f3"` -> `"BTVS_summary_f3"`
    - `"Field_parameters_2025"` -> `"Field_parameters"`
    - `"Monitor_statistics_2026_extra"` -> `"Monitor_statistics_extra"`

    Parameters
    ----------
    name:
        Input table name or filename stem.

    Returns
    -------
    str
        Name with the year token removed, if present. If no standalone year
        token exists, returns the input unchanged.

    Notes
    -----
    - This function does *not* validate the remainder of the name.
    - If a string contains multiple standalone year tokens, all will be removed.
    """
    return _YEAR_TOKEN.sub("", name)
