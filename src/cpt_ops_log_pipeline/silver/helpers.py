# src/cpt_ops_log_pipeline/silver/helpers.py
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict

from cpt_ops_log_pipeline.metadata.helpers import strip_year_token

"""
Helper utilities for Silver-stage metadata loading.

This module currently focuses on loading per-table transform specifications from
`metadata/silver/transforms/`.

Transform specs are JSON files keyed by table name (typically matching the Bronze
parquet stem). A special `_defaults.json` file may be present to provide shared
defaults across all tables, which are shallow-merged into each per-table spec.

Year-sharded filenames are supported via an alias mechanism:
- A spec file named `Field_parameters_2025.json` is registered under both:
  - `Field_parameters_2025` (exact key)
  - `Field_parameters` (base key) when the year token is stripped
This allows reusing specs across yearly table shards without duplicating JSON.
"""


def load_table_transforms(dir_path: Path) -> Dict[str, dict]:
    """Load Silver transform specs from a directory.

    The directory is expected to contain JSON files defining per-table transform
    rules, with optional shared defaults.

    Merge behavior
    --------------
    - If `_defaults.json` exists in `dir_path`, it is loaded and shallow-merged
      into every other spec as:

        `merged = {**defaults, **spec}`

      This means keys in the per-table spec override keys from defaults, but
      nested dictionaries are **not** deep-merged.

    Year-agnostic aliasing
    ----------------------
    Each table spec is registered twice when applicable:
    - under its full stem (e.g., `Field_parameters_2025`)
    - under its year-stripped base (e.g., `Field_parameters`) **only if**
      that base key would change the name and there is no explicit base spec
      already present.

    This enables reusing yearly sharded specs (e.g., `_2025`) for later years
    without copying JSON files.

    Parameters
    ----------
    dir_path:
        Directory containing transform JSON files (and optionally `_defaults.json`).

    Returns
    -------
    dict[str, dict]
        Mapping of table name (full stem and/or base alias) to merged transform spec.
    """
    specs: Dict[str, dict] = {}
    defaults: dict = {}
    defaults_path = dir_path / "_defaults.json"
    if defaults_path.exists():
        defaults = json.loads(defaults_path.read_text(encoding="utf-8"))

    for f in dir_path.glob("*.json"):
        if f.name == "_defaults.json":
            continue

        spec = json.loads(f.read_text(encoding="utf-8"))
        merged = {**defaults, **spec}

        full_key = f.stem
        specs[full_key] = merged

        base_key = strip_year_token(full_key)
        # Only add alias if it actually changes something; never override an explicit base spec.
        if base_key != full_key and base_key not in specs:
            specs[base_key] = merged

    return specs
