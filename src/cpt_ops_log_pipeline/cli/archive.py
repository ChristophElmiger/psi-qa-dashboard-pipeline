# src/cpt_ops_log_pipeline/cli/archive.py
from __future__ import annotations

from pathlib import Path
from typing import Iterable

import click

# Archive helpers (no change detection here)
from cpt_ops_log_pipeline.io.archive import (
    build_manifest,
    copy_metadata_snapshot,
    count_rows_fast,
    gzip_copy,
    iso_utc_now_for_path,
    sha256_file,
    zstd_copy,
)

# Prefer path defaults from config.paths
try:
    from cpt_shared import ARCHIVE as DEFAULT_ARCHIVE
    from cpt_shared import LANDING as DEFAULT_LANDING
except Exception:
    DEFAULT_LANDING = Path("data/landing")
    DEFAULT_ARCHIVE = Path("data/archive")

# Optional: if you later add METADATA to config.paths, this will pick it up automatically
try:
    from cpt_shared import METADATA as DEFAULT_METADATA
except Exception:
    DEFAULT_METADATA = Path("metadata")

"""
CLI command for archiving landing files into immutable "scan" bundles.

This command creates an archive bundle under:

    <archive>/scan=<scan_id>/

containing:
- raw/           compressed copies of each landing file
- manifest.json  provenance + checksums + optional errors list
- config_snapshot/ (optional) read-only copy of metadata configuration used

Important: This command does *not* perform change detection. It will create a new scan
directory whenever it is run (unless `--no-empty` and no files match). Orchestration
(change detection / scheduling) is handled elsewhere (e.g. systemd timers).

The intent is reproducibility:
- scans are immutable
- every archived file has checksums (compressed and uncompressed)
- optional config snapshot ties outputs to the configuration in effect at the time
"""


# ---- file iteration helper (recommended to live in cpt_ops_log_pipeline.io.archive) ----
try:
    # If you move this to io.archive (recommended), we'll use it.
    from cpt_ops_log_pipeline.io.archive import iter_landing_files  # type: ignore
except Exception:

    def iter_landing_files(landing: Path, patterns: Iterable[str], include_hidden: bool) -> list[Path]:
        """List candidate files in the landing directory.

        Selection rules
        --------------
        - If patterns are provided: return the union of glob matches (sorted per glob).
        - Else: return all top-level entries in the landing directory.
        - Skip directories.
        - Skip temporary/partial files: *.tmp, *.partial, *~
        - Skip dotfiles unless `include_hidden=True`.

        Parameters
        ----------
        landing:
            Landing directory to scan.
        patterns:
            Iterable of glob patterns (e.g. ["*.csv"]).
        include_hidden:
            If True, include dotfiles.

        Returns
        -------
        list[pathlib.Path]
            Candidate file paths (not directories).
        """
        files: list[Path] = []
        pats = tuple(patterns or ())
        if pats:
            for pat in pats:
                files.extend(sorted(landing.glob(pat)))
        else:
            files.extend(sorted(landing.iterdir()))

        out: list[Path] = []
        for p in files:
            if p.is_dir():
                continue
            name = p.name
            if not include_hidden and name.startswith("."):
                continue
            if name.endswith((".tmp", ".partial", "~")):
                continue
            out.append(p)
        return out


def run_archive(
    landing: Path,
    archive: Path,
    metadata_root: Path,
    *,
    snapshot_metadata: bool = False,
    count_rows: bool = False,
    include_hidden: bool = False,
    compression: str = "zstd",  # "zstd" | "gz"
    level: int | None = None,  # zstd (1–22) / gzip (1–9)
    patterns: tuple[str, ...] = (),
    verbose: bool = False,
    symlink_latest: bool = True,
    allow_empty: bool = True,  # create scan dir even if no files matched
) -> Path | None:
    """Create an immutable archive scan folder from landing files.

    A scan is written to:

        archive/scan=<scan_id>/

with compressed file copies under `raw/` and a `manifest.json` capturing checksums
and other metadata.

Failure handling
----------------
- File-level failures are recorded into the manifest `errors` list.
- The scan is still produced when at least one file succeeds.
- If no files match and `allow_empty=False`, no scan directory is created.

Parameters
----------
landing:
    Directory containing incoming raw files.
archive:
    Root directory where scan bundles are stored.
metadata_root:
    Root directory for metadata configuration (used if `snapshot_metadata=True`).
snapshot_metadata:
    If True, copy a read-only snapshot of metadata_root into the scan.
count_rows:
    If True, attempt a fast line count for each source file and store it in the manifest.
include_hidden:
    If True, include dotfiles in the landing scan.
compression:
    `"zstd"` or `"gz"`.
level:
    Compression level (zstd: 1–22, gzip: 1–9). If None, a reasonable default is used.
patterns:
    Optional glob patterns to select files (e.g. ("*.csv",)).
verbose:
    If True, print progress and per-file errors to stdout.
symlink_latest:
    If True, update `<archive>/latest` to point to the created scan directory.
allow_empty:
    If True, create the scan directory even if zero files matched (manifest will show zero files).

Returns
-------
pathlib.Path | None
    The created scan directory path, or None if no scan was created (only possible when
    `allow_empty=False` and no files matched).
    """
    if not landing.exists() or not landing.is_dir():
        raise click.ClickException(f"--landing not found or not a directory: {landing}")

    archive.mkdir(parents=True, exist_ok=True)
    scan_id = iso_utc_now_for_path()
    out_dir = archive / f"scan={scan_id}"
    raw_dir = out_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    items = iter_landing_files(landing, patterns, include_hidden)
    if not items and not allow_empty:
        if verbose:
            click.echo("[archive] no files matched; skipped creating a new scan")
        return None

    files_meta: list[dict] = []
    errors: list[str] = []

    comp = (compression or "").lower()
    if comp not in {"zstd", "gz"}:
        raise click.ClickException("--compression must be 'zstd' or 'gz'.")

    for src in items:
        try:
            if comp == "zstd":
                dst = raw_dir / (src.name + ".zst")
                stats = zstd_copy(src, dst, level=level or 6, threads=0)
            else:
                dst = raw_dir / (src.name + ".gz")
                stats = gzip_copy(src, dst, level=level or 6)

            entry = {
                "source_name": src.name,
                "archived_name": dst.name,
                "compression": stats.get("compression"),
                "compression_level": stats.get("compression_level"),
                "original_size": src.stat().st_size,
                "compressed_size": stats.get("bytes_out", dst.stat().st_size),
                "sha256_uncompressed": sha256_file(src),
                "sha256_compressed": sha256_file(dst),
            }
            if count_rows:
                rc = count_rows_fast(src)
                if rc is not None:
                    entry["line_count"] = rc

            files_meta.append(entry)
            if verbose:
                click.echo(f"[archive] {src.name} -> {dst.name} ({entry['compressed_size']} bytes)")
        except Exception as e:  # pragma: no cover
            errors.append(f"{src.name}: {e}")
            if verbose:
                click.echo(f"[archive][ERROR] {src.name}: {e}")

    # Optional: snapshot metadata/ for provenance
    config_map = None
    if snapshot_metadata:
        cfg_dst = out_dir / "config_snapshot"
        config_map = copy_metadata_snapshot(metadata_root, cfg_dst)

    # Write manifest.json (even if files_meta is empty, when allow_empty=True)
    manifest = build_manifest(
        scan_id=scan_id,
        repo_root=Path.cwd(),
        files_meta=files_meta,
        config_map=config_map,
        errors=errors or None,
    )
    (out_dir / "manifest.json").write_text(__import__("json").dumps(manifest, indent=2), encoding="utf-8")

    # Convenience symlink: archive/latest -> scan=<ts>
    if symlink_latest:
        latest = archive / "latest"
        try:
            if latest.exists() or latest.is_symlink():
                latest.unlink()
            # relative symlink keeps the bundle portable
            latest.symlink_to(out_dir.name)
        except Exception:
            # Filesystem may not support symlinks (e.g., Windows without dev mode) — ignore
            pass

    if verbose:
        click.echo(f"[archive] scan_id={scan_id}")
        click.echo(f"[archive] wrote manifest: {out_dir / 'manifest.json'}")
        if not items:
            click.echo("[archive] note: scan contains zero files (allow_empty=True)")

    return out_dir


@click.command(
    help="Archive landing files into a compressed, immutable scan bundle with manifest.\n"
    "No change detection inside this command—use the orchestrator to decide when to run."
)
@click.option(
    "--landing",
    type=click.Path(path_type=Path, exists=True, file_okay=False),
    default=DEFAULT_LANDING,
    show_default=True,
)
@click.option(
    "--archive",
    type=click.Path(path_type=Path, file_okay=False),
    default=DEFAULT_ARCHIVE,
    show_default=True,
)
@click.option(
    "--metadata-root",
    type=click.Path(path_type=Path, file_okay=False),
    default=DEFAULT_METADATA,
    show_default=True,
)
@click.option(
    "--snapshot-metadata",
    is_flag=True,
    help="Copy a read-only snapshot of metadata/ into the scan folder.",
)
@click.option(
    "--count-rows",
    is_flag=True,
    help="Count CSV lines for the manifest (fast byte-count; optional).",
)
@click.option(
    "--include-hidden",
    is_flag=True,
    help="Also include dotfiles; by default they're skipped.",
)
@click.option(
    "--pattern",
    "patterns",
    multiple=True,
    help="Glob(s) to include (e.g., --pattern '*.csv').",
)
@click.option(
    "--compression",
    type=click.Choice(["zstd", "gz"], case_sensitive=False),
    default="zstd",
    show_default=True,
)
@click.option("--level", type=int, default=None, help="Compression level (zstd: 1–22, gzip: 1–9).")
@click.option(
    "--no-latest",
    "symlink_latest",
    flag_value=False,
    default=True,
    help="Do not update the 'latest' symlink.",
)
@click.option(
    "--no-empty",
    "allow_empty",
    flag_value=False,
    default=True,
    help="If no files match, do not create a new scan directory.",
)
@click.option("--verbose", is_flag=True)
def main(
    landing: Path,
    archive: Path,
    metadata_root: Path,
    snapshot_metadata: bool,
    count_rows: bool,
    include_hidden: bool,
    patterns: tuple[str, ...],
    compression: str,
    level: int | None,
    symlink_latest: bool,
    allow_empty: bool,
    verbose: bool,
) -> None:
    """Entry point for the `archive` CLI command."""
    try:
        run_archive(
            landing=landing,
            archive=archive,
            metadata_root=metadata_root,
            snapshot_metadata=snapshot_metadata,
            count_rows=count_rows,
            include_hidden=include_hidden,
            compression=compression,
            level=level,
            patterns=patterns,
            verbose=verbose,
            symlink_latest=symlink_latest,
            allow_empty=allow_empty,
        )
    except Exception as e:
        raise click.ClickException(str(e))


if __name__ == "__main__":
    main()
