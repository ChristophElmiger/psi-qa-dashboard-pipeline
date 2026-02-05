from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path

import blake3

"""
Landing change detection via lightweight file fingerprinting.

This module implements a pragmatic, two-tier change detector for a landing
directory (raw inbound files):

Tier 0: metadata gate
---------------------
If a file's (size_bytes, mtime_ns) matches the last recorded fingerprint, it is
treated as unchanged without re-reading its contents.

Tier 1: content fingerprint confirmation
----------------------------------------
If metadata differs (or file is new), the module computes a content fingerprint
(sha256 by default) and optional "sentinel" hashes (head/tail blocks). Only files
whose content digest differs from the index are flagged for processing.

Index format
------------
The index is stored as a JSONL (one JSON record per line) append-only file. This
keeps updates simple and robust under batch runs (and friendly to tail/grep).
The latest record per `path` wins when loading.

Operational considerations
--------------------------
- A cooloff window (`cooloff_s`) prevents hashing freshly-modified files to avoid
  partial copies (e.g., a file being written into landing while the pipeline is
  scanning).
- The index can grow over time; you can compact it by rewriting only the latest
  record per path (not implemented here).
- blake3 support is included for faster hashing, but the default fingerprint uses
  sha256 for compatibility and minimal dependencies.

Security note
-------------
The digest validation here is not a security boundary; it is for correctness and
avoiding unnecessary work. Still, the use of strong digests (sha256/blake3) makes
accidental collisions vanishingly unlikely.
"""


CHUNK = 1 << 20  # 1 MiB


def _sha256_stream(fin) -> str:
    """Compute a SHA-256 hex digest from a binary stream.

    Parameters
    ----------
    fin:
        File-like object opened in binary mode.

    Returns
    -------
    str
        SHA-256 digest as hex string.
    """
    h = hashlib.sha256()
    for chunk in iter(lambda: fin.read(CHUNK), b""):
        h.update(chunk)
    return h.hexdigest()


def _sentinel_hash(p: Path, size: int, block: int = 64 * 1024) -> tuple[str, str]:
    """Compute sentinel hashes for a file: SHA-256 of head and tail blocks.

    Sentinel hashes provide an inexpensive "signature" that can be useful for
    debugging or future optimizations (e.g., skip full hashing if sentinels match).

    Parameters
    ----------
    p:
        File path.
    size:
        File size in bytes (typically from stat()).
    block:
        Number of bytes to read from the head and tail. Defaults to 64 KiB.

    Returns
    -------
    tuple[str, str]
        (head_sha256, tail_sha256) as hex strings.
    """
    head = tail = b""
    with p.open("rb") as f:
        head = f.read(block)
        if size > block:
            f.seek(max(0, size - block))
            tail = f.read(block)
    h1 = hashlib.sha256(head).hexdigest()
    h2 = hashlib.sha256(tail).hexdigest()
    return h1, h2


@dataclass(frozen=True)
class Fingerprint:
    """A durable fingerprint record for one landing file.

    Fields
    ------
    path:
        Absolute or relative path string used as the index key (stringified Path).
    size_bytes:
        File size in bytes at fingerprint time.
    mtime_ns:
        File modification time in nanoseconds at fingerprint time.
    sha256:
        Full-file SHA-256 digest (hex). (You can swap to BLAKE3 if desired.)
    head64k_sha256, tail64k_sha256:
        Sentinel digests of the first/last 64 KiB, used mainly for diagnostics.
    first_seen_ts:
        Unix epoch seconds when this file content was first recorded.
    last_seen_ts:
        Unix epoch seconds when this file content was last recorded.
    last_scan_id:
        Scan identifier associated with this fingerprint computation.
    """

    path: str
    size_bytes: int
    mtime_ns: int
    sha256: str  # or blake3
    head64k_sha256: str  # sentinel
    tail64k_sha256: str  # sentinel
    first_seen_ts: float
    last_seen_ts: float
    last_scan_id: str


def compute_fingerprint(p: Path, scan_id: str, cooloff_s: int = 10) -> Fingerprint | None:
    """Compute a fingerprint for a file, optionally skipping "fresh" files.

    A cooloff window prevents hashing a file that was just modified, which helps
    avoid reading partial copies (common when upstream processes are still writing).

    Parameters
    ----------
    p:
        File path to fingerprint.
    scan_id:
        Identifier for the current pipeline scan/run.
    cooloff_s:
        Minimum age (seconds) since last modification required to fingerprint.
        If the file is newer than this, returns None.

    Returns
    -------
    Fingerprint | None
        Fingerprint if stable enough to read, else None.
    """
    st = p.stat()
    # ignore freshly-modified files to avoid partial copies
    if (time.time_ns() - st.st_mtime_ns) < cooloff_s * 1_000_000_000:
        return None

    size = st.st_size
    mtime = st.st_mtime_ns

    # Sentinels (head/tail) for diagnostics and potential future optimizations
    h_head, h_tail = _sentinel_hash(p, size)

    # Full digest (sha256 default for portability)
    with p.open("rb") as fin:
        h_full = _sha256_stream(fin)

    now = time.time()
    return Fingerprint(
        path=str(p),
        size_bytes=size,
        mtime_ns=mtime,
        sha256=h_full,
        head64k_sha256=h_head,
        tail64k_sha256=h_tail,
        first_seen_ts=now,
        last_seen_ts=now,
        last_scan_id=scan_id,
    )


def load_index(idx_path: Path) -> dict[str, Fingerprint]:
    """Load an append-only JSONL fingerprint index.

    The index format is JSON Lines (one record per line). When multiple records
    exist for the same `path`, the last one encountered wins (the most recent
    appended record).

    Parameters
    ----------
    idx_path:
        Path to the JSONL index file.

    Returns
    -------
    dict[str, Fingerprint]
        Mapping from file path string to the most recent Fingerprint record.
    """
    if not idx_path.exists():
        return {}
    out: dict[str, Fingerprint] = {}
    with idx_path.open("r", encoding="utf-8") as f:
        for line in f:
            rec = json.loads(line)
            out[rec["path"]] = Fingerprint(**rec)
    return out


def append_index(idx_path: Path, fps: Iterable[Fingerprint]) -> None:
    """Append fingerprint records to a JSONL index.

    This function is intentionally append-only to minimize risk of index corruption
    and to keep the write path simple. For long-lived deployments, consider adding
    an occasional "compaction" job that rewrites only the latest record per path.

    Parameters
    ----------
    idx_path:
        Path to the JSONL index file.
    fps:
        Fingerprint records to append.
    """
    idx_path.parent.mkdir(parents=True, exist_ok=True)
    with idx_path.open("a", encoding="utf-8") as f:
        for fp in fps:
            f.write(json.dumps(asdict(fp)) + "\n")


def detect_changes(
    landing_dir: Path,
    index: dict[str, Fingerprint],
    scan_id: str,
    patterns: tuple[str, ...] = (),
) -> tuple[list[Path], list[Fingerprint]]:
    """Detect changed/new landing files relative to a prior fingerprint index.

    The detector uses a two-stage approach:
    1) Fast metadata gate: if size+mtime matches the index, the file is unchanged.
    2) Content confirmation: otherwise compute a fingerprint; mark changed if the
       full digest differs from the indexed digest.

    Files modified within the cooloff window are skipped for this run (not treated
    as changed yet).

    Parameters
    ----------
    landing_dir:
        Directory to scan for input files.
    index:
        Existing mapping of path -> Fingerprint (typically from `load_index`).
    scan_id:
        Identifier for the current scan/run.
    patterns:
        Optional glob patterns relative to `landing_dir`. If provided, only those
        matches are considered. If empty, scans all top-level non-hidden files.

    Returns
    -------
    tuple[list[pathlib.Path], list[Fingerprint]]
        (to_process, new_fingerprints)

        - to_process: files whose content differs from the index (or are new)
        - new_fingerprints: fingerprints computed for those files (append to index)
    """
    # 1) find candidates by mtime/size (fast)
    if patterns:
        files = sorted({p for pat in patterns for p in landing_dir.glob(pat) if p.is_file()})
    else:
        files = sorted([p for p in landing_dir.iterdir() if p.is_file() and not p.name.startswith(".")])

    to_process: list[Path] = []
    new_fps: list[Fingerprint] = []

    for p in files:
        st = p.stat()
        key = str(p)
        prev = index.get(key)

        # Tier 0: unchanged by metadata
        if prev and prev.size_bytes == st.st_size and prev.mtime_ns == st.st_mtime_ns:
            continue

        # Tier 1: confirm by content fingerprint
        fp = compute_fingerprint(p, scan_id)
        if fp is None:
            continue  # cooling off; skip this run

        if prev and prev.sha256 == fp.sha256:
            # content identical; optional: update last_seen only (not implemented)
            # Note: skipping append avoids index growth when only mtime changes.
            continue

        to_process.append(p)
        new_fps.append(fp)

    return to_process, new_fps
