# src/cpt_ops_log_pipeline/cli/run.py
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Iterable

import click
from fasteners import InterProcessLock

# Import stage commands (each is a Click command named "main" in its module)
from cpt_ops_log_pipeline.cli.bronze import main as bronze_cmd
from cpt_ops_log_pipeline.cli.gold import main as gold_cmd
from cpt_ops_log_pipeline.cli.marts import main as marts_cmd
from cpt_ops_log_pipeline.cli.silver import main as silver_cmd
from cpt_ops_log_pipeline.io.archive import iso_utc_now_for_path
from cpt_ops_log_pipeline.io.change_detect import (
    append_index,
    detect_changes,
    load_index,
)
from cpt_shared import (
    ARCHIVE,
    BRONZE,
    GOLD,
    LANDING,
    SILVER,
    STATE,
)

"""
Top-level pipeline orchestration CLI.

This module defines a Click command group (`run`) that exposes:
- stage subcommands: bronze, silver, gold, marts
- a single orchestrated command: `all`, which runs a full pipeline sequence

High-level flow (`all`)
-----------------------
1) Change gate:
   - Compute file fingerprints for landing inputs.
   - Skip work when nothing changed (unless `--force`, or when running gold/marts anyway).

2) Optional archive:
   - If enabled and landing changed, create a new immutable archive scan bundle.

3) Bronze:
   - Convert landing CSVs into typed Bronze Parquet tables using metadata.

4) Silver:
   - Transform Bronze into Silver (cleaned / normalized tables).

5) Gold builds:
   - Build non-mart Gold datasets from Silver (curated intermediates).

6) Marts:
   - Build dashboard-optimized marts (typically under GOLD/marts).

Operational behavior
--------------------
- A filesystem lock (STATE/pipeline.lock) prevents overlapping runs.
- The landing fingerprint index (STATE/file_index.jsonl) is updated after a successful Bronze stage.
- If an archive scan is created, a small state file can be updated with scan metadata.

This command is meant to be run from systemd timers or an operator shell.
Console output is intentionally simple for journald capture.
"""


# ----------------- shared helpers -----------------


def sh(cmd: list[str], env: dict | None = None) -> None:
    """Run a subprocess and raise on non-zero exit code.

    Parameters
    ----------
    cmd:
        Command argv list.
    env:
        Optional environment mapping. If None, inherit the current process env.

    Raises
    ------
    RuntimeError
        If the command returns a non-zero exit code.
    """
    r = subprocess.run(cmd, env=env or os.environ.copy())
    if r.returncode != 0:
        raise RuntimeError(f"Command failed: {' '.join(cmd)} (rc={r.returncode})")


def _latest_scan_dir(archive_root: Path) -> Path | None:
    """Return the most recent archive scan directory under `archive_root`.

    A scan directory is identified by name prefix `scan=`.

    Returns
    -------
    pathlib.Path | None
        Latest scan directory, or None if none exist.
    """
    scans = [p for p in archive_root.iterdir() if p.is_dir() and p.name.startswith("scan=")]
    return sorted(scans)[-1] if scans else None


def _read_manifest(scan_dir: Path) -> dict:
    """Read and parse `manifest.json` from an archive scan directory."""
    mf = scan_dir / "manifest.json"
    if not mf.exists():
        raise click.ClickException(f"manifest not found: {mf}")
    return json.loads(mf.read_text(encoding="utf-8"))


def _update_bronze_state(state_path: Path, scan_id: str, files_meta: list[dict]) -> None:
    """Write a lightweight Bronze state file keyed by archive scan id.

    Parameters
    ----------
    state_path:
        Path to state JSON file (typically under STATE/).
    scan_id:
        Archive scan id.
    files_meta:
        File metadata list (from manifest["files"]).
    """
    state_path.parent.mkdir(parents=True, exist_ok=True)
    files_map = {f["archived_name"]: f.get("sha256_compressed") for f in files_meta}
    payload = {"last_scan_id": scan_id, "files_processed": files_map}
    state_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _path_options(fn):
    """Attach common path options for pipeline roots to a Click command."""
    fn = click.option(
        "--gold",
        type=click.Path(path_type=Path, file_okay=False),
        default=GOLD,
        show_default=True,
    )(fn)
    fn = click.option(
        "--silver",
        type=click.Path(path_type=Path, file_okay=False),
        default=SILVER,
        show_default=True,
    )(fn)
    fn = click.option(
        "--bronze",
        type=click.Path(path_type=Path, file_okay=False),
        default=BRONZE,
        show_default=True,
    )(fn)
    fn = click.option(
        "--archive",
        type=click.Path(path_type=Path, file_okay=False),
        default=ARCHIVE,
        show_default=True,
    )(fn)
    fn = click.option(
        "--landing",
        type=click.Path(path_type=Path, file_okay=False),
        default=LANDING,
        show_default=True,
    )(fn)
    return fn


# ----------------- Click group + stage registration -----------------


@click.group(help="CPT Ops Log pipeline CLI (stages are subcommands). Use 'all' to run the full pipeline.")
def run():
    """Pipeline CLI group.

    Use subcommands for individual stages, or `all` to run the full orchestrated pipeline.
    """
    pass


# expose stage commands as subcommands without redefining their options
run.add_command(bronze_cmd, name="bronze")
run.add_command(silver_cmd, name="silver")
run.add_command(gold_cmd, name="gold")
run.add_command(marts_cmd, name="marts")


# ----------------- Orchestrated 'all' command -----------------
@run.command(help="Run archive → bronze → silver → gold → marts. For fine control, call stage commands directly.")
@_path_options
@click.option(
    "--state",
    type=click.Path(path_type=Path, dir_okay=False),
    default=Path(STATE) / "bronze_state.json",
    show_default=True,
)
@click.option(
    "--index",
    type=click.Path(path_type=Path, dir_okay=False),
    default=Path(STATE) / "file_index.jsonl",
    help="Landing fingerprints index.",
)
@click.option("--pattern", "patterns", multiple=True, help="Landing globs (e.g. *.csv).")
@click.option(
    "--do-archive/--no-archive",
    default=False,
    show_default=True,
    help="Create a new archive scan when landing changed.",
)
@click.option("--do-bronze/--no-bronze", default=True, show_default=True)
@click.option("--do-silver/--no-silver", default=True, show_default=True)
@click.option("--do-gold/--no-gold", default=True, show_default=True)
@click.option("--do-marts/--no-marts", default=True, show_default=True)
@click.option("--since-days", type=int, default=None, help="Forwarded to gold and marts.")
@click.option("--threads", type=int, default=None, help="Forwarded to gold and marts.")
@click.option("--force", is_flag=True, help="Run even if nothing changed.")
@click.option("--verbose", is_flag=True)
@click.pass_context
def all(
    ctx: click.Context,
    landing: Path,
    archive: Path,
    bronze: Path,
    silver: Path,
    gold: Path,
    state: Path,
    index: Path,
    patterns: Iterable[str],
    do_archive: bool,
    do_bronze: bool,
    do_silver: bool,
    do_gold: bool,
    do_marts: bool,
    since_days: int | None,
    threads: int | None,
    force: bool,
    verbose: bool,
) -> None:
    """Run the full pipeline sequence with a change-detection gate.

    Parameters
    ----------
    landing, archive, bronze, silver, gold:
        Pipeline root directories for each stage.
    state:
        State JSON path updated when an archive scan is created.
    index:
        JSONL file fingerprint index used for change detection.
    patterns:
        Optional landing glob patterns for change detection and Bronze filtering.
    do_archive, do_bronze, do_silver, do_gold, do_marts:
        Stage toggles.
    since_days, threads:
        Forwarded to gold and marts when supported.
    force:
        If True, run even if change detection reports no landing changes.
    verbose:
        If True, print additional progress information.

    Exit behavior
    -------------
    - If another run is in progress, exits with code 2.
    - If nothing changed and no work is requested, exits with code 0.
    - Other errors raise ClickException.
    """
    # Single-run lock
    lock_path = Path(STATE) / "pipeline.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock = InterProcessLock(str(lock_path))
    if not lock.acquire(blocking=False):
        click.echo("[run] another run is in progress; exiting with code 2")
        sys.exit(2)

    try:
        # ---------------- CHANGE GATE (before archive) ----------------
        idx = load_index(index)
        scan_id = iso_utc_now_for_path()
        changed_paths, new_fps = detect_changes(landing_dir=landing, index=idx, scan_id=scan_id, patterns=patterns)
        nothing_changed = len(changed_paths) == 0

        if verbose:
            names = [Path(p).name for p in changed_paths] or ["(none)"]
            click.echo(f"[run] landing changes: {names}")

        # If landing didn't change and the user doesn't want to force, we can skip work.
        # Note: gold/marts can be useful even without landing changes, so we don't skip
        # when those stages are explicitly requested.
        if nothing_changed and not force and not do_marts and not do_gold:
            click.echo("[run] landing unchanged; nothing to do")
            sys.exit(0)

        # ---------------- ARCHIVE (only if requested & changed) ----------------
        created_scan = False
        if do_archive and not nothing_changed:
            cmd = [
                "cpt-ops-archive",
                "--landing",
                str(landing),
                "--archive",
                str(archive),
                "--no-empty",
            ]
            if verbose:
                cmd.append("--verbose")
            sh(cmd)
            created_scan = True

        # ---------------- BRONZE ----------------
        if do_bronze:
            bronze_kwargs: dict = dict(landing=landing, bronze=bronze, verbose=verbose)
            if patterns:
                bronze_kwargs["patterns"] = tuple(patterns)
            ctx.invoke(bronze_cmd, **bronze_kwargs)

            # update landing fingerprints after successful Bronze
            append_index(index, new_fps)

        # ---------------- SILVER ----------------
        if do_silver:
            ctx.invoke(silver_cmd, bronze=bronze, silver=silver, verbose=verbose)

        # ---------------- GOLD (builds) ----------------
        if do_gold:
            gold_kwargs: dict = dict(silver=silver, gold=gold, since_days=since_days, verbose=verbose)
            if threads is not None:
                gold_kwargs["threads"] = threads
            ctx.invoke(gold_cmd, **gold_kwargs)

        # ---------------- MARTS ----------------
        if do_marts:
            marts_out = Path(gold) / "marts"
            marts_kwargs: dict = dict(silver=silver, out=marts_out, since_days=since_days, verbose=verbose)
            if threads is not None:
                marts_kwargs["threads"] = threads
            ctx.invoke(marts_cmd, **marts_kwargs)

        # ---------------- STATE UPDATE (if we archived) ----------------
        if created_scan:
            scan_dir = _latest_scan_dir(archive)
            if scan_dir:
                manifest = _read_manifest(scan_dir)
                _update_bronze_state(state, manifest["scan_id"], manifest.get("files", []))

        click.echo("[run] pipeline completed")

    except Exception as e:
        raise click.ClickException(str(e))
    finally:
        try:
            lock.release()
        except Exception:
            pass


if __name__ == "__main__":
    run()
