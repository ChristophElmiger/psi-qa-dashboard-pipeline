# src/cpt_ops_log_pipeline/metadata/interpreter.py
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cpt_ops_log_pipeline.io.csv_pandas import (
    ALLOWED_READ_CSV,
)  # keep csv kwargs consistent
from cpt_ops_log_pipeline.io.jsonio import load_json
from cpt_ops_log_pipeline.metadata.helpers import strip_year_token

META_ROOT_DEFAULT = Path("metadata/common")
"""Default relative location (from `base_dir`) for shared metadata files."""


@dataclass(frozen=True)
class TableConfig:
    """Resolved, pandas-ready configuration for ingesting a single table CSV.

    This is the normalized output of `MetadataInterpreter.table()` and is designed
    to be consumed directly by the Bronze CSV reader and early Bronze operations.

    Attributes
    ----------
    expected_cols:
        Expected column order for the input CSV. If provided, the CSV loader will
        attempt to read/arrange columns in this order and can be configured to
        error if required columns are missing.
    col_types:
        Mapping of column name -> dtype label. Dtype labels are interpreted by
        the CSV reader to coerce to pandas extension dtypes where possible.
    csv_kwargs:
        Sanitized pandas `read_csv` keyword arguments. Only keys in
        `cpt_ops_log_pipeline.io.csv_pandas.ALLOWED_READ_CSV` are retained to
        prevent typos silently changing behavior.
    null_dates:
        Extra date sentinel values to treat as missing before timestamp parsing
        (e.g., `"00.00.0000"`), merged from global defaults and table overrides.
    null_times:
        Extra time sentinel values to treat as missing before timestamp parsing
        (e.g., `"00:00:00"`), merged from global defaults and table overrides.
    """

    # What the CSV reader needs
    expected_cols: list[str] | None
    col_types: dict[str, Any] | None
    csv_kwargs: dict[str, Any]
    # Extras consumed later (e.g., bronze ops)
    null_dates: list[str] | None
    null_times: list[str] | None


class MetadataInterpreter:
    """Load and merge metadata so pipeline stages can stay simple and consistent.

    The interpreter provides two primary services:

    1) **Stage gating** via `should_process(table, layer)`, which reads `targets.json`
       (defaults + per-table overrides) and supports year-agnostic fallback.

    2) **CSV ingest configuration** via `table(name)`, which merges global CSV
       defaults with per-table fileinfo settings and produces a sanitized
       `TableConfig` suitable for `read_csv_with_schema()`.

    Metadata files
    --------------
    All files are resolved under:

        `base_dir / metadata/common/`

    Expected inputs:

    - `schema/fileinfo.json`
        Per-table schema and CSV ingest hints (column names, types, csv_options,
        missing delimiter fix flags, null sentinels, etc.).
    - `csv_defaults.json`
        Global pandas `read_csv` defaults (delimiter, encoding, etc.).
    - `null_values.json`
        Global missing-value tokens and sentinel date/time strings:
        - `na_values_global`
        - `null_dates_global`
        - `null_times_global`
    - `targets.json`
        Stage gate rules:
        - `defaults`: `{layer: bool}`
        - `overrides`: `{table_name: {layer: bool}}`

    Year-agnostic behavior
    ----------------------
    Many sources are sharded by year in their filename stems (e.g.,
    `Monitor_statistics_2026`). To keep metadata stable across yearly shards:

    - **Exact match wins**: if metadata contains a key matching the full name, it
      is used.
    - **Base-name fallback**: if no exact key exists, the interpreter tries
      `strip_year_token(name)` (e.g., `Monitor_statistics`).
    - **Base provides defaults**: if both base and exact exist, base metadata is
      used as defaults and exact values override it.

    Notes
    -----
    - The interpreter is intentionally strict about pandas `read_csv` kwargs:
      only keys in `ALLOWED_READ_CSV` survive merging to avoid silent no-ops.
    - NA handling supports both:
        * list/scalar `na_values` (applies table-wide), and
        * dict `na_values_by_column` (per-column tokens), in which case global
          tokens are merged into each column's list.
    """

    def __init__(self, base_dir: Path):
        """Initialize the interpreter and precompute year-agnostic indices.

        Parameters
        ----------
        base_dir:
            Repository root (or equivalent) used to locate metadata under
            `base_dir / metadata/common`.
        """
        self.base_dir = Path(base_dir)
        self.common = self.base_dir / META_ROOT_DEFAULT

        # Core files
        self.fileinfo: dict[str, dict[str, Any]] = load_json(self.common / "schema" / "fileinfo.json")
        self.csv_defaults: dict[str, Any] = load_json(self.common / "csv_defaults.json")
        self.null_defaults: dict[str, Any] = load_json(self.common / "null_values.json")
        self.targets: dict[str, Any] = load_json(self.common / "targets.json")

        # Build base-name indices for year-agnostic fallback
        self._fileinfo_by_base: dict[str, dict[str, Any]] = {}
        for k, v in (self.fileinfo or {}).items():
            base = strip_year_token(k)
            # first one wins; keep deterministic behavior if duplicates exist
            self._fileinfo_by_base.setdefault(base, v)

        overrides = (self.targets.get("overrides") or {}) if isinstance(self.targets, dict) else {}
        self._targets_overrides_by_base: dict[str, dict[str, Any]] = {}
        for k, v in overrides.items():
            base = strip_year_token(k)
            self._targets_overrides_by_base.setdefault(base, v)

        # Extract global null/NA
        self._na_global: list[str] = list(
            self.null_defaults.get(
                "na_values_global",
                [
                    "",
                    "NA",
                    "N/A",
                    "NaN",
                    "nan",
                    "NAN",
                    "null",
                    "None",
                    "-",
                    "9999",
                    "99999",
                ],
            )
        )
        self._null_dates_global: list[str] = list(self.null_defaults.get("null_dates_global", []))
        self._null_times_global: list[str] = list(self.null_defaults.get("null_times_global", []))

    # ------------ public API ------------

    def should_process(self, table: str, layer: str) -> bool:
        """Return whether a table should be processed for a given pipeline layer.

        The decision is derived from `targets.json` using the following precedence:

        1) Exact override for `table` if present and contains `layer`.
        2) Base-name override for `strip_year_token(table)` if present.
        3) Global default for `layer` from `targets.json["defaults"]` (defaults True).

        Parameters
        ----------
        table:
            Table name or filename stem (e.g., `Monitor_statistics_2026`).
        layer:
            Pipeline stage key, e.g. `"bronze"`, `"silver"`, `"gold"`, `"marts"`.

        Returns
        -------
        bool
            True if the table should be processed for this layer; otherwise False.
        """
        defaults = self.targets.get("defaults", {}) if isinstance(self.targets, dict) else {}
        overrides = self.targets.get("overrides", {}) if isinstance(self.targets, dict) else {}

        # 1) exact match wins
        if table in overrides and layer in (overrides.get(table) or {}):
            return bool(overrides[table][layer])

        # 2) base-name fallback
        base = strip_year_token(table)
        base_ovr = self._targets_overrides_by_base.get(base, {})
        if layer in base_ovr:
            return bool(base_ovr[layer])

        # 3) defaults
        return bool(defaults.get(layer, True))

    def table(self, name: str) -> TableConfig:
        """Resolve a table name into a merged, sanitized CSV configuration.

        This method merges:
        - global CSV defaults (`csv_defaults.json`)
        - base-name fileinfo (`schema/fileinfo.json`) for `strip_year_token(name)`
        - exact-name fileinfo (if present), overriding base

        It then constructs:
        - `expected_cols` and `col_types` from `fileinfo.json`
        - `csv_kwargs` suitable for pandas `read_csv`, filtered to `ALLOWED_READ_CSV`
        - correct NA token specification:
            * if `na_values_by_column` is defined, a dict of per-column NA lists is
              produced, each merged with global and table-level tokens
            * otherwise, a table-wide list merged from global + table-level tokens
        - per-table `null_dates` / `null_times`, merged with global defaults

        Parameters
        ----------
        name:
            Table name or filename stem. Year-sharded names are supported
            (e.g., `Monitor_statistics_2026`).

        Returns
        -------
        TableConfig
            A normalized configuration object for ingesting the table.
        """
        base = strip_year_token(name)
        base_meta = dict(self._fileinfo_by_base.get(base) or {})
        exact_meta = dict(self.fileinfo.get(name) or {})

        # Merge meta: base provides defaults; exact overrides if present
        meta = dict(base_meta)
        meta.update(exact_meta)

        expected_cols = list(meta.get("cols") or []) or None
        col_types = dict(meta.get("col_types") or {}) or None

        # Merge CSV kwargs (global defaults first, then table overrides)
        csv_kw = dict(self.csv_defaults or {})
        csv_kw.update(meta.get("csv_options", {}))

        # ---- NA handling ----
        # 1) table-specific per-column?
        na_by_col = dict(meta.get("na_values_by_column") or {})
        table_na_list = list(meta.get("na_values") or [])

        if na_by_col:
            # Build dict: each column gets (global NA + table-level list + per-column list) unique-preserved
            merged_dict: dict[str, list[str]] = {}
            for col, vals in na_by_col.items():
                merged = _unique_chain(self._na_global, table_na_list, _as_list(vals))
                merged_dict[col] = merged
            # Keep it scoped to declared columns to avoid surprising coercions.
            csv_kw["na_values"] = merged_dict
        else:
            # No per-column mapping → pass a list (global + table list)
            csv_kw["na_values"] = _unique_chain(self._na_global, table_na_list)

        # Respect defaults only if not already set
        csv_kw.setdefault("keep_default_na", True)
        csv_kw.setdefault("sep", ";")
        csv_kw.setdefault("encoding", "utf-8")

        # Only allow known pandas read_csv kwargs
        csv_kw = {k: v for k, v in csv_kw.items() if k in ALLOWED_READ_CSV}

        # Per-table date/time nulls (merge global + per-table)
        null_dates = _unique_chain(self._null_dates_global, _as_list(meta.get("null_dates")))
        null_times = _unique_chain(self._null_times_global, _as_list(meta.get("null_times")))

        return TableConfig(
            expected_cols=expected_cols,
            col_types=col_types,
            csv_kwargs=csv_kw,
            null_dates=null_dates or None,
            null_times=null_times or None,
        )


# ------------ small internal helpers ------------


def _as_list(x) -> list:
    """Normalize scalars/None/iterables into a list.

    Strings are treated as scalars (i.e., returned as a single-element list),
    which is typically what we want for sentinel token configuration.
    """
    if x is None:
        return []
    if isinstance(x, (list, tuple, set)):
        return list(x)
    return [x]


def _unique_chain(*iterables) -> list:
    """Concatenate iterables into a de-duplicated list of strings, preserving order.

    Parameters
    ----------
    *iterables:
        Any number of iterables (or falsy values) whose elements will be coerced
        to strings and appended if not already seen.

    Returns
    -------
    list
        Unique string values in first-seen order.
    """
    seen = set()
    out: list = []
    for it in iterables:
        for v in it or []:
            s = str(v)
            if s not in seen:
                seen.add(s)
                out.append(s)
    return out
