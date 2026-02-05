# src/cpt_ops_log_pipeline/io/archive.py
from __future__ import annotations

import gzip
import hashlib
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import List, Optional

# Optional dependency: zstandard (preferred for speed/ratios)
try:  # pragma: no cover - optional import
    import zstandard as zstd  # type: ignore[import-not-found]
except Exception:  # pragma: no cover - absent at runtime
    zstd = None  # type: ignore[assignment]

"""
Archive-stage utilities: build immutable scan bundles from landing inputs.

This module supports the pipeline "archive" stage, whose job is to take the raw
input files (typically CSVs) from a landing directory and package them into a
timestamped, immutable "scan" directory:

    archive/
      scan=<UTC_TS>/
        raw/
          <file>.zst  (or .gz)
        manifest.json
        config_snapshot/   (optional)

Key responsibilities
--------------------
- Deterministic compression helpers (gzip, optional zstd) with stats reporting
- File hashing (sha256) for integrity and provenance
- Lightweight row counting for text inputs (optional; best-effort)
- Metadata snapshotting (copy json/yaml configs) for reproducible provenance
- Manifest construction (JSON-serializable) including git + host info

Design notes
------------
- Compression is done in streaming mode to keep memory usage bounded.
- gzip output is made deterministic (mtime=0, empty filename) so identical input
  produces identical compressed bytes (useful for stable hashes).
- zstd is optional: if not installed, zstd_copy() raises at runtime.

This module is intentionally "IO heavy" and mostly stateless; orchestration and
change detection belong elsewhere (e.g., cli/archive.py and io/change_detect.py).
"""

CHUNK = 1 << 20  # 1 MiB

# ------------------------
# Generic helpers
# ------------------------


def iso_utc_now_for_path() -> str:
    """Return a filesystem-safe UTC timestamp.

    The timestamp format is path-safe (no ':'), suitable for scan directories:

        2025-10-14T09-26-31Z

    Returns
    -------
    str
        UTC timestamp string, safe for filenames and directory names.
    """
    return datetime.now(UTC).strftime("%Y-%m-%dT%H-%M-%SZ")


def sha256_file(p: Path) -> str:
    """Stream a file and return its SHA-256 hex digest.

    Parameters
    ----------
    p:
        Path to the file to hash.

    Returns
    -------
    str
        SHA-256 digest as lowercase hex string.
    """
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def count_rows_fast(p: Path) -> Optional[int]:
    """Best-effort newline counter for (likely) text files.

    This is used to populate a manifest field with a "line_count" hint for CSVs.
    The function treats the file as raw bytes and counts `b'\\n'` occurrences.
    It returns None if the file cannot be read.

    Parameters
    ----------
    p:
        Path to a file that is likely newline-delimited.

    Returns
    -------
    Optional[int]
        Number of newline bytes encountered, or None if unreadable.
    """
    try:
        total = 0
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(CHUNK), b""):
                total += chunk.count(b"\n")
        return total
    except Exception:
        return None


# ------------------------
# Landing file iteration
# ------------------------


def iter_landing_files(
    landing: Path,
    patterns: Iterable[str] = (),
    include_hidden: bool = False,
) -> List[Path]:
    """List candidate files in a landing directory.

    Selection rules
    ---------------
    - If `patterns` are provided, returns the union of all `landing.glob(pattern)`.
    - If no patterns are provided, returns all top-level entries in `landing`.
    - Directories are skipped.
    - Temporary/partial files are skipped by suffix: .tmp, .partial, ~
    - Dotfiles are skipped unless `include_hidden=True`.

    Parameters
    ----------
    landing:
        Landing directory containing raw input files.
    patterns:
        Optional glob patterns (relative to `landing`), e.g. ("*.csv", "BTVS_*").
    include_hidden:
        If True, include dotfiles; otherwise exclude them.

    Returns
    -------
    list[pathlib.Path]
        Sorted list of candidate file paths (may be empty).
    """
    files: List[Path] = []
    pats = tuple(patterns or ())
    if pats:
        for pat in pats:
            files.extend(sorted(landing.glob(pat)))
    else:
        files.extend(sorted(landing.iterdir()))

    out: List[Path] = []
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


# ------------------------
# Compression
# ------------------------


def gzip_copy(src: Path, dst: Path, *, level: int = 6) -> dict:
    """Copy + compress a file with gzip.

    The gzip header is made deterministic (mtime=0, empty filename) so the
    compressed bytes are stable across runs given identical input. This improves
    reproducibility and allows meaningful hashing of compressed outputs.

    Parameters
    ----------
    src:
        Source file to compress.
    dst:
        Destination path (typically ends with ".gz").
    level:
        gzip compression level (1–9). Defaults to 6.

    Returns
    -------
    dict
        Stats suitable for a manifest, including:
        - compression, compression_level
        - elapsed_sec
        - bytes_in, bytes_out
    """
    t0 = time.perf_counter()
    bytes_in = 0
    dst.parent.mkdir(parents=True, exist_ok=True)

    with src.open("rb") as fin, dst.open("wb") as fout:
        with gzip.GzipFile(
            filename="",
            mode="wb",
            fileobj=fout,
            mtime=0,
            compresslevel=level,
        ) as gz:
            for chunk in iter(lambda: fin.read(CHUNK), b""):
                bytes_in += len(chunk)
                gz.write(chunk)

    dt = time.perf_counter() - t0
    return {
        "compression": "gzip",
        "compression_level": level,
        "elapsed_sec": round(dt, 6),
        "bytes_in": bytes_in,
        "bytes_out": dst.stat().st_size,
    }


def zstd_copy(src: Path, dst: Path, *, level: int = 6, threads: int = 0) -> dict:
    """Copy + compress a file with Zstandard (.zst).

    Requires the optional `zstandard` package. If it is not installed, this
    function raises a RuntimeError.

    Parameters
    ----------
    src:
        Source file to compress.
    dst:
        Destination path (typically ends with ".zst").
    level:
        zstd compression level (typical range 1–22). Defaults to 6.
    threads:
        zstd worker threads. 0 means "auto" in zstandard's API; use 0 to let the
        library pick a sensible default.

    Returns
    -------
    dict
        Stats suitable for a manifest, including:
        - compression, compression_level, threads
        - elapsed_sec
        - bytes_in, bytes_out

    Raises
    ------
    RuntimeError
        If `zstandard` is not available.
    """
    if zstd is None:
        raise RuntimeError("zstandard not available; install the 'zstandard' package.")
    t0 = time.perf_counter()
    bytes_in = 0
    dst.parent.mkdir(parents=True, exist_ok=True)

    cctx = zstd.ZstdCompressor(level=level, threads=threads)  # type: ignore[attr-defined]
    with src.open("rb") as fin, dst.open("wb") as fout:
        with cctx.stream_writer(fout) as zw:  # type: ignore[call-arg]
            for chunk in iter(lambda: fin.read(CHUNK), b""):
                bytes_in += len(chunk)
                zw.write(chunk)

    dt = time.perf_counter() - t0
    return {
        "compression": "zstd",
        "compression_level": level,
        "threads": threads,
        "elapsed_sec": round(dt, 6),
        "bytes_in": bytes_in,
        "bytes_out": dst.stat().st_size,
    }


# ------------------------
# Metadata snapshot & manifest
# ------------------------


def _iter_config_files(root: Path) -> Iterable[Path]:
    """Yield metadata configuration files under a root directory.

    Walks the directory tree and yields JSON/YAML files while skipping common VCS
    and cache directories.

    Parameters
    ----------
    root:
        Root directory to scan (typically `metadata/`).

    Yields
    ------
    pathlib.Path
        Paths to files with extensions in {".json", ".yaml", ".yml"}.
    """
    if not root.exists():
        return
    skip_dirs = {".git", ".svn", ".hg", "__pycache__"}
    exts = {".json", ".yaml", ".yml"}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs]  # prune in-place
        for name in filenames:
            if Path(name).suffix.lower() in exts:
                yield Path(dirpath) / name


def copy_metadata_snapshot(src_dir: Path, dst_dir: Path) -> dict[str, str]:
    """Copy a read-only snapshot of metadata config files for provenance.

    Copies JSON/YAML configuration files from `src_dir` into `dst_dir`, preserving
    relative paths, and returns a mapping of relative paths to SHA-256 hashes.

    This supports auditability and reproducibility by embedding the configuration
    state used for an archive scan.

    Parameters
    ----------
    src_dir:
        Source metadata directory (e.g., "metadata/").
    dst_dir:
        Destination directory under the scan bundle (e.g., "<scan>/config_snapshot").

    Returns
    -------
    dict[str, str]
        Mapping {relative_path_posix: sha256} for copied files.
        Returns an empty mapping if `src_dir` does not exist.
    """
    result: dict[str, str] = {}
    if not src_dir.exists():
        return result
    for p in _iter_config_files(src_dir):
        rel = p.relative_to(src_dir).as_posix()
        out = dst_dir / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, out)
        result[rel] = sha256_file(out)
    return result


def _git_info(repo_root: Path) -> dict | None:
    """Collect minimal git information for a repository.

    This helper avoids any hard dependency on GitPython by invoking the `git`
    executable directly. All failures are swallowed; callers should treat a
    None return as "git info unavailable".

    Fields (when available)
    -----------------------
    - git_sha: HEAD commit sha
    - git_branch: current branch (abbrev-ref)
    - git_dirty: True if working tree has modifications (porcelain output)

    Parameters
    ----------
    repo_root:
        Path to the repository root (used as cwd for git commands).

    Returns
    -------
    dict | None
        Git metadata dict, or None if git is not available / not a repo / error.
    """
    try:

        def cmd(args: list[str]) -> str:
            return subprocess.check_output(args, cwd=repo_root, stderr=subprocess.DEVNULL).decode().strip()

        sha = cmd(["git", "rev-parse", "HEAD"])
        branch = cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"])
        dirty = bool(cmd(["git", "status", "--porcelain"]))
        return {"git_sha": sha, "git_branch": branch, "git_dirty": dirty}
    except Exception:
        return None


def build_manifest(
    *,
    scan_id: str,
    repo_root: Path,
    files_meta: list[dict],
    config_map: dict | None = None,
    errors: list[str] | None = None,
) -> dict:
    """Build a JSON-serializable manifest describing one archive scan.

    The manifest is written by the archive CLI into `<scan_dir>/manifest.json`.
    It is designed to be stable, readable, and sufficient for provenance and
    troubleshooting.

    Parameters
    ----------
    scan_id:
        Scan identifier, usually produced by `iso_utc_now_for_path()`.
    repo_root:
        Repository root used for optional git metadata lookup.
    files_meta:
        List of per-file metadata dicts, typically produced by the archive CLI.
        Each entry commonly includes:
        - source_name, archived_name
        - compression, compression_level
        - original_size, compressed_size
        - sha256_uncompressed, sha256_compressed
        - optional line_count
    config_map:
        Optional mapping returned by `copy_metadata_snapshot()`.
    errors:
        Optional list of non-fatal errors encountered during archiving.

    Returns
    -------
    dict
        JSON-serializable manifest structure.
    """
    run_ts = datetime.now(UTC).isoformat()
    git = _git_info(repo_root)
    return {
        "scan_id": scan_id,
        "run_ts": run_ts,
        "host": (os.uname().nodename if hasattr(os, "uname") else os.getenv("COMPUTERNAME", "")),
        "python": sys.version.split()[0],
        "git": git,
        "files": files_meta,
        "config_snapshot": config_map or {},
        "errors": errors or [],
        "tool": {"name": "cpt_ops_log_pipeline.archive", "version": "0.2.0"},
    }
