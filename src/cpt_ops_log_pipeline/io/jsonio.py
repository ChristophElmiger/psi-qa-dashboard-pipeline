# cpt_ops_log_pipeline/utils/jsonio.py
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

"""
Small JSON I/O utilities with BOM-tolerant reads and atomic writes.

This module intentionally stays lightweight (stdlib-only) and is used for reading
and writing small configuration/state payloads (e.g., metadata specs, pipeline
reports, and state files).

Key behaviors
-------------
- **BOM-tolerant reads**: `load_json` strips a UTF-8 BOM if present. This is
  occasionally necessary when JSON files are edited with tools that emit BOMs.
- **Atomic writes**: `save_json` writes to a temporary file in the target
  directory and then replaces the destination via `os.replace`, which is atomic
  on POSIX filesystems when source and destination are on the same filesystem.

These functions are intended for relatively small JSON documents. For very large
payloads, a streaming approach may be more appropriate.
"""


def load_json(path: str | Path) -> dict:
    """Load and parse JSON from a file.

    The reader is tolerant to a leading UTF-8 BOM character, which can appear in
    JSON files created by certain editors.

    Parameters
    ----------
    path:
        Path to the JSON file.

    Returns
    -------
    dict
        Parsed JSON content.

    Raises
    ------
    RuntimeError
        If the file cannot be read or the contents cannot be parsed as JSON.
    """
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
        if text and text[0] == "\ufeff":
            text = text.lstrip("\ufeff")
        return json.loads(text)
    except Exception as e:
        raise RuntimeError(f"Failed to read JSON from {p}: {e}") from e


def save_json(path: str | Path, obj: dict, *, indent: int = 2, sort_keys: bool = False) -> None:
    """Serialize an object to JSON and write it to disk atomically.

    The destination directory is created if needed. The write is performed by:
    1) writing JSON to a temporary file inside the destination directory
    2) atomically replacing the target path using `os.replace`

    Parameters
    ----------
    path:
        Destination path for the JSON file.
    obj:
        Object to serialize (must be JSON-serializable).
    indent:
        Indentation level for pretty-printing.
    sort_keys:
        If True, sort keys in the JSON output for stable diffs.

    Returns
    -------
    None
    """
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(obj, indent=indent, sort_keys=sort_keys)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False, dir=str(p.parent)) as tmp:
        tmp.write(data)
        tmp_path = Path(tmp.name)
    os.replace(tmp_path, p)
