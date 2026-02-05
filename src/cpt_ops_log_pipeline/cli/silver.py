# src/cpt_ops_log_pipeline/cli/silver.py
from __future__ import annotations

from pathlib import Path

import click

from cpt_ops_log_pipeline.io.jsonio import load_json
from cpt_ops_log_pipeline.io.parquet_io import read_parquet_dict, save_parquet_dict
from cpt_ops_log_pipeline.metadata.helpers import strip_year_token
from cpt_ops_log_pipeline.metadata.interpreter import MetadataInterpreter
from cpt_ops_log_pipeline.silver.helpers import load_table_transforms
from cpt_ops_log_pipeline.silver.ops import (
    apply_coerce,
    apply_keep_drop,
    apply_ranges_soft,
    apply_rename,
    dedupe,
    enforce_required,
    sort_final,
    tz_localize,
)

# Prefer centralized path defaults; fall back to literals if unavailable
try:
    from cpt_shared import BRONZE as DEFAULT_BRONZE
    from cpt_shared import META as DEFAULT_META
    from cpt_shared import SILVER as DEFAULT_SILVER
except Exception:
    DEFAULT_BRONZE = Path("data/bronze")
    DEFAULT_SILVER = Path("data/silver")
    DEFAULT_META = Path("metadata")

"""
Silver CLI: build Silver Parquet tables from Bronze using metadata-driven transforms.

In this project, Silver is the "cleaned / normalized" layer:
- timestamps are localized to the configured timezone
- columns can be kept/dropped and renamed
- types are coerced consistently
- required fields are enforced
- duplicates can be removed deterministically
- optional soft range checks can null out implausible values
- outputs are sorted and written to Parquet

The transformation logic is driven by JSON specifications under:
- `metadata/silver/settings.json`
- `metadata/silver/transforms/*.json`

Target gating
-------------
The same metadata interpreter used by Bronze is used here, so the `targets`
configuration stays consistent across stages. If a table is not targeted for Silver,
it is skipped.

This CLI is intended to be run as a pipeline stage (often from `cpt-ops-run all`).
"""


@click.command(help="Build Silver parquet tables from Bronze using metadata-driven transforms.")
@click.option(
    "--bronze",
    type=click.Path(path_type=Path, exists=True, file_okay=False),
    default=DEFAULT_BRONZE,
    show_default=True,
)
@click.option(
    "--silver",
    type=click.Path(path_type=Path, file_okay=False),
    default=DEFAULT_SILVER,
    show_default=True,
)
@click.option(
    "--meta",
    type=click.Path(path_type=Path, exists=True, file_okay=False),
    default=DEFAULT_META,
    show_default=True,
    help="Root of metadata repo (expects common/, silver/ subfolders).",
)
@click.option("--verbose", is_flag=True)
def main(bronze: Path, silver: Path, meta: Path, verbose: bool) -> None:
    """Transform each Bronze table into Silver using per-table JSON specs.

    Parameters
    ----------
    bronze:
        Input directory containing Bronze Parquet files (one per table).
    silver:
        Output directory for Silver Parquet files.
    meta:
        Metadata root directory containing `silver/settings.json` and `silver/transforms/`.
    verbose:
        If True, print per-table row counts and skip notices.
    """
    # Load metadata
    settings = load_json(meta / "silver" / "settings.json")
    transforms = load_table_transforms(meta / "silver" / "transforms")

    # Use the same interpreter that Bronze uses, so targets are consistent
    interp = MetadataInterpreter(base_dir=Path("."))  # reads metadata/common/*
    # (If you prefer, you could pass base_dir=meta.parent to re-root, but "."
    # matches how Bronze is currently wired.)

    # IO
    bronze_dfs = read_parquet_dict(bronze)
    silver.mkdir(parents=True, exist_ok=True)

    out: dict[str, "pd.DataFrame"] = {}

    for table, df in bronze_dfs.items():
        # Targets gate: skip tables not selected for the Silver stage
        if not interp.should_process(table, "silver"):
            if verbose:
                click.echo(f"[Silver] Skipping table by targets: {table}")
            continue

        # Transform specs can be keyed by full table name or base name (year stripped)
        base = strip_year_token(table)
        spec = transforms.get(table) or transforms.get(base) or {}

        # Always localize timestamp (even for pass-through tables)
        df = tz_localize(
            df,
            settings.get("timezone", "Europe/Zurich"),
            **settings.get("dst_policy", {"nonexistent": "shift_forward", "ambiguous": "NaT"}),
        )

        if spec:
            # 1) keep/drop
            df = apply_keep_drop(df, spec)
            # 2) rename
            df = apply_rename(df, spec)
            # 3) coerce types
            df = apply_coerce(df, spec)
            # 4) required
            df = enforce_required(df, spec.get("required", []), on_missing="error")
            # 5) dedupe
            df = dedupe(df, spec)
            # 6) soft ranges
            df = apply_ranges_soft(df, spec, settings.get("soft_range_policy", {}))
            # 7) final sort
            df = sort_final(df, spec)

        out[table] = df
        if verbose:
            import pandas as pd  # local import to avoid hard dep if not needed

            click.echo(f"[Silver] {table}: {len(df):,} rows")

    save_parquet_dict(out, silver)


if __name__ == "__main__":
    main()
