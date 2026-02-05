# src/cpt_ops_log_pipeline/cli/bronze.py
from __future__ import annotations

import fnmatch
import traceback
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import click
import pandas as pd

from cpt_ops_log_pipeline.bronze.ops import (
    apply_na_overrides,
    apply_timestamp_rules,
    build_timestamp,
    repair_missing_delimiter_stream,
)
from cpt_ops_log_pipeline.io.csv_pandas import read_csv_with_schema
from cpt_ops_log_pipeline.io.jsonio import load_json
from cpt_ops_log_pipeline.io.parquet_io import save_parquet_dict
from cpt_ops_log_pipeline.metadata.helpers import strip_year_token
from cpt_ops_log_pipeline.metadata.interpreter import MetadataInterpreter

# ---- path defaults ----
try:
    from cpt_shared import BRONZE as DEFAULT_BRONZE
    from cpt_shared import LANDING as DEFAULT_LANDING
    from cpt_shared import LOGS as DEFAULT_LOGS
except Exception:
    DEFAULT_LANDING = Path("data/landing")
    DEFAULT_BRONZE = Path("data/bronze")
    DEFAULT_LOGS = Path("logs")

META_COMMON = Path("metadata/common")

"""
Bronze CLI: build Bronze Parquet tables from landing CSVs using metadata.

This command converts raw landing CSV files into typed Bronze Parquet tables.
It is metadata-driven:
- CSV dialect and schema come from the metadata interpreter (per-table config).
- Timestamp construction follows `metadata/common/time_profiles.json`.
- Timestamp validation follows `metadata/common/timestamp_rules.json`.

Robustness
----------
This CLI is designed to be tolerant of individual-table failures:
- Errors are captured per table with step context and a short traceback.
- With `--continue-on-error` (default), the CLI proceeds to the next file.
- A JSON summary report is written under `LOGS/bronze_report.json` by default.

The default console output is plain and suitable for capturing/formatting by systemd.
"""


@dataclass(frozen=True)
class BronzeIssue:
    """One failure encountered while processing a single landing CSV.

    Attributes
    ----------
    table:
        Table name (derived from the CSV stem).
    src_csv:
        Source CSV path (stringified for JSON/reporting).
    step:
        Pipeline step name where the error occurred (helps locate failure quickly).
    error_type:
        Exception class name.
    error_msg:
        Human-readable exception message.
    traceback:
        Short traceback string (limited depth) for debugging.
    ts_utc:
        UTC timestamp (ISO 8601) when the issue was recorded.
    """

    table: str
    src_csv: str
    step: str
    error_type: str
    error_msg: str
    traceback: str
    ts_utc: str


@dataclass(frozen=True)
class BronzeReport:
    """Summary of a Bronze CLI run, including per-table failures.

    The report is intentionally small and structured so it can be scraped by
    operational tooling (or viewed directly as JSON).

    Attributes
    ----------
    started_utc, finished_utc:
        Run start/end timestamps in UTC (ISO 8601).
    landing:
        Landing directory used for this run.
    bronze:
        Bronze output directory used for this run.
    patterns:
        Optional user-supplied glob patterns used to filter landing tables.
    processed_ok:
        List of table names successfully processed (and included in output write).
    failures:
        Detailed list of failures, one per failed table attempt.
    """

    started_utc: str
    finished_utc: str
    landing: str
    bronze: str
    patterns: list[str]
    processed_ok: list[str]
    failures: list[BronzeIssue]

    def to_dict(self) -> dict[str, Any]:
        """Serialize the report to a JSON-friendly dict, including summary counts."""
        return {
            "started_utc": self.started_utc,
            "finished_utc": self.finished_utc,
            "landing": self.landing,
            "bronze": self.bronze,
            "patterns": self.patterns,
            "processed_ok": self.processed_ok,
            "failures": [asdict(x) for x in self.failures],
            "counts": {
                "ok": len(self.processed_ok),
                "failed": len(self.failures),
                "total": len(self.processed_ok) + len(self.failures),
            },
        }


@click.command(help="Build Bronze parquet tables from landing CSVs using metadata.")
@click.option(
    "--landing",
    type=click.Path(path_type=Path, exists=True, file_okay=False),
    default=DEFAULT_LANDING,
    show_default=True,
    help="Source directory containing raw CSV files.",
)
@click.option(
    "--bronze",
    type=click.Path(path_type=Path, file_okay=False),
    default=DEFAULT_BRONZE,
    show_default=True,
    help="Output directory for Bronze parquet files.",
)
@click.option(
    "--pattern",
    "patterns",
    multiple=True,
    help="Only process landing stems matching these globs (e.g., 'BTVS_*').",
)
@click.option("--verbose", is_flag=True, help="Enable verbose output.")
@click.option(
    "--continue-on-error/--fail-fast",
    default=True,
    show_default=True,
    help="Continue processing other tables if one table fails.",
)
@click.option(
    "--max-errors",
    type=int,
    default=0,
    show_default=True,
    help="Stop after this many errors (0 = no limit).",
)
@click.option(
    "--report",
    "report_path",
    type=click.Path(path_type=Path, dir_okay=False),
    default=None,
    help="Write a JSON summary report to this path (defaults to LOGS/bronze_report.json).",
)
def main(
    landing: Path,
    bronze: Path,
    patterns: tuple[str, ...],
    verbose: bool,
    continue_on_error: bool,
    max_errors: int,
    report_path: Path | None,
) -> None:
    """Entry point for the `bronze` CLI command.

    Steps per landing CSV (high level)
    ---------------------------------
    1) Decide whether the table should be processed using metadata targets.
    2) Resolve per-table configuration (schema, CSV parsing parameters).
    3) Apply optional CSV repair for known delimiter defects.
    4) Read CSV with schema enforcement.
    5) Apply NA overrides.
    6) Build a timestamp column from a configured time profile.
    7) Apply hard timestamp validation rules.
    8) Write results to Bronze as Parquet (one file per table).

    Failure handling
    ----------------
    Each table is processed independently. Failures are captured into a `BronzeIssue`
    record and (by default) do not stop the run.
    """
    started = datetime.now(timezone.utc).isoformat()

    # Default report location under LOGS
    logs_dir = Path(DEFAULT_LOGS)
    try:
        logs_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        # If logs dir can't be created, we'll just skip writing report.
        pass

    if report_path is None:
        report_path = logs_dir / "bronze_report.json"

    # Load metadata (global)
    interp = MetadataInterpreter(base_dir=Path("."))
    time_profiles = load_json(META_COMMON / "time_profiles.json")
    ts_rules = load_json(META_COMMON / "timestamp_rules.json")

    bronze.mkdir(parents=True, exist_ok=True)
    dfs: dict[str, pd.DataFrame] = {}

    ok_tables: list[str] = []
    failures: list[BronzeIssue] = []

    # Scan landing for CSVs (top-level)
    landing_csvs = sorted(landing.glob("*.csv"))
    if verbose:
        click.echo(f"[Bronze] Found {len(landing_csvs)} CSVs in landing: {landing}")

    def _record_failure(table: str, src_csv: Path, step: str, exc: BaseException) -> None:
        """Capture a per-table failure and emit a short console line.

        The console output is intentionally minimal; systemd/journald (or other
        orchestration) can decorate/route logs.
        """
        tb = traceback.format_exc(limit=10)
        issue = BronzeIssue(
            table=table,
            src_csv=str(src_csv),
            step=step,
            error_type=type(exc).__name__,
            error_msg=str(exc),
            traceback=tb,
            ts_utc=datetime.now(timezone.utc).isoformat(),
        )
        failures.append(issue)

        # Default console output (systemd can capture/format later)
        click.echo(f"[Bronze][FAIL] table={table} step={step} err={type(exc).__name__}: {exc}", err=True)

    for src_csv in landing_csvs:
        table = src_csv.stem  # e.g. Monitor_statistics_2026

        # Optional glob filtering
        if patterns and not any(fnmatch.fnmatch(table, p) for p in patterns):
            continue

        # Honor targets:bronze gate (exact name or base-name fallback implemented in interpreter)
        try:
            if not interp.should_process(table, "bronze"):
                if verbose:
                    click.echo(f"[Bronze] Skipping by targets: {table}")
                continue
        except Exception as e:
            _record_failure(table, src_csv, "metadata:should_process", e)
            if not continue_on_error:
                break
            if max_errors > 0 and len(failures) >= max_errors:
                break
            continue

        if verbose:
            click.echo(f"[Bronze] Reading {src_csv}")

        step = "init"
        try:
            # Resolve table config (this should apply your year-agnostic fallback)
            step = "metadata:table_config"
            tc = interp.table(table)

            # Get per-table meta for legacy helpers (missing_delim) with base-name fallback
            step = "metadata:fileinfo"
            base = strip_year_token(table)
            fileinfo_by_base = getattr(interp, "_fileinfo_by_base", {})
            meta = (interp.fileinfo.get(table) if hasattr(interp, "fileinfo") else None) or fileinfo_by_base.get(base, {})

            # Optional: repair missing delimiter
            step = "repair_missing_delim"
            path_for_read: Any = src_csv
            missing_delim = (meta or {}).get("missing_delim")
            if missing_delim:
                expected_cols = tc.expected_cols or list((tc.col_types or {}).keys())
                sio = repair_missing_delimiter_stream(
                    src_csv,
                    expected_cols=expected_cols,
                    merge_between=tuple(missing_delim),
                    sep=tc.csv_kwargs.get("sep", ";"),
                    encoding=tc.csv_kwargs.get("encoding", "utf-8"),
                )
                path_for_read = sio  # file-like stream

            # Read CSV with schema enforcement
            step = "read_csv_with_schema"
            df = read_csv_with_schema(
                path=path_for_read,
                csv_kw=tc.csv_kwargs,
                col_types=tc.col_types,
                expected_cols=tc.expected_cols,
                usecols_strict=True,
            )

            # Apply NA overrides (null dates/times etc.)
            step = "apply_na_overrides"
            df = apply_na_overrides(df, null_dates=tc.null_dates, null_times=tc.null_times)

            # Timestamp build + validation
            step = "build_timestamp"
            if not meta or "time_profile" not in meta:
                raise KeyError("missing fileinfo.time_profile")
            profile = time_profiles[meta["time_profile"]]
            df = build_timestamp(df, profile)

            # Apply timestamp validation rules (sentinels, min/max)
            step = "apply_timestamp_rules"
            df = apply_timestamp_rules(
                df,
                ts_col=profile.get("timestamp_out", "timestamp"),
                rules=ts_rules,
                table_name=table,
            )

            dfs[table] = df
            ok_tables.append(table)

        except Exception as e:
            _record_failure(table, src_csv, step, e)
            if not continue_on_error:
                break
            if max_errors > 0 and len(failures) >= max_errors:
                break
            continue

    # Write parquet outputs (one file per table)
    if dfs:
        save_parquet_dict(dfs, bronze)
        if verbose:
            click.echo(f"[Bronze] Wrote {len(dfs)} parquet files to {bronze}")
    else:
        if verbose:
            click.echo("[Bronze] No tables processed; nothing to write.")

    finished = datetime.now(timezone.utc).isoformat()

    # Always write report if possible (even if no outputs)
    report = BronzeReport(
        started_utc=started,
        finished_utc=finished,
        landing=str(landing),
        bronze=str(bronze),
        patterns=list(patterns),
        processed_ok=ok_tables,
        failures=failures,
    )

    try:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json_dumps_pretty(report.to_dict()) + "\n", encoding="utf-8")
        report_written = True
    except Exception as e:
        report_written = False
        click.echo(f"[Bronze][WARN] Failed to write report: {report_path} err={e}", err=True)

    # Console summary (short)
    click.echo(
        f"[Bronze] Done. ok={len(ok_tables)} failed={len(failures)}"
        + (f" report={report_path}" if report_written else "")
    )


def json_dumps_pretty(obj: Any) -> str:
    """Pretty-print JSON using the standard library.

    This helper keeps the CLI dependency footprint small while ensuring the report
    is human-readable and stable for diffs.

    Parameters
    ----------
    obj:
        Any JSON-serializable Python object.

    Returns
    -------
    str
        JSON string with sorted keys and indentation.
    """
    import json

    return json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2)
