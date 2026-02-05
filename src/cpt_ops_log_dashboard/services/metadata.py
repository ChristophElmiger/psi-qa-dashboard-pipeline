from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import duckdb

# --- Optional project constants (safe fallbacks) ---
try:
    from cpt_shared import STATE as _STATE  # type: ignore
except Exception:
    _STATE = Path("data/state")

try:
    from cpt_shared import GOLD as _GOLD  # type: ignore
except Exception:
    _GOLD = Path("data/gold")


FILE_INDEX_PATH = Path(_STATE) / "file_index.jsonl"
USER_STATS_PATH = Path(_GOLD) / "user_stats.parquet"


@dataclass(frozen=True)
class LastPatientScan:
    """Small record describing the most recent patient scan in `user_stats.parquet`."""

    day: str
    patient_id: str
    fraction: str
    field: str
    gantry_angle: str


# ----------------------------
# Time parsing
# ----------------------------
def _scan_id_to_dt(scan_id: str) -> Optional[datetime]:
    """Parse a pipeline scan id into a timezone-aware datetime.

    The ingest pipeline may produce "scan ids" that encode timestamps in ISO-like form.
    This helper accepts common variations, including filesystem-safe time separators.

    Supported examples
    ------------------
    - ``2026-01-22T08-03-19Z``   (path-safe time; converted to ``T08:03:19Z``)
    - ``2026-01-22T08:03:19Z``
    - ``2026-01-22T08:03:19+01:00``

    Behavior
    --------
    - Normalizes path-safe separators (``-`` to ``:``) in the time part.
    - Converts ``Z`` suffix to ``+00:00`` for `datetime.fromisoformat`.
    - If no timezone is present, assumes UTC.

    Parameters
    ----------
    scan_id:
        Scan id string from `file_index.jsonl`.

    Returns
    -------
    datetime | None
        A timezone-aware datetime if parsing succeeds, otherwise None.
    """
    s = (scan_id or "").strip()
    if not s:
        return None

    # normalize "path-safe" time separators: T08-03-19Z -> T08:03:19Z
    if "T" in s:
        head, tail = s.split("T", 1)
        if len(tail) >= 8 and tail[2:3] == "-" and tail[5:6] == "-":
            tail = tail[:2] + ":" + tail[3:5] + ":" + tail[6:]
        s = head + "T" + tail

    # normalize Z suffix
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"

    try:
        dt = datetime.fromisoformat(s)
    except Exception:
        return None

    # Ensure tz-aware if possible
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)

    return dt


def _to_local_str(dt: datetime, tz: str) -> str:
    """Format a datetime as a local-time string in the requested timezone.

    Parameters
    ----------
    dt:
        Datetime to display.
    tz:
        IANA timezone string (e.g. ``"Europe/Zurich"``).

    Returns
    -------
    str
        Formatted timestamp string ``YYYY-MM-DD HH:MM:SS``. Falls back to naive formatting
        if `zoneinfo` is unavailable or the timezone cannot be applied.
    """
    try:
        from zoneinfo import ZoneInfo  # py3.9+

        return dt.astimezone(ZoneInfo(tz)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return dt.strftime("%Y-%m-%d %H:%M:%S")


# ----------------------------
# file_index.jsonl reading
# ----------------------------
def _read_last_jsonl_record(path: Path) -> Optional[Dict[str, Any]]:
    """Read and parse the last non-empty JSON line from a JSONL file.

    Parameters
    ----------
    path:
        Path to a `.jsonl` file where each non-empty line is a JSON object.

    Returns
    -------
    dict[str, Any] | None
        Parsed JSON object from the last non-empty line, or None if the file is missing,
        unreadable, empty, or the last record is invalid JSON.
    """
    if not path.exists():
        return None

    last_line = None
    try:
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if s:
                    last_line = s
    except Exception:
        return None

    if not last_line:
        return None

    try:
        return json.loads(last_line)
    except Exception:
        return None


def get_last_pipeline_run_local(tz: str) -> Optional[str]:
    """Return the most recent pipeline scan timestamp as a local-time string.

    Reads the last record of `file_index.jsonl` and extracts the most reliable time signal.

    Priority order
    --------------
    1) ``last_scan_id`` (preferred; explicit scan identifier)
    2) ``last_seen_ts`` (epoch seconds)
    3) ``first_seen_ts`` (epoch seconds)

    Parameters
    ----------
    tz:
        IANA timezone string used for display (e.g. ``"Europe/Zurich"``).

    Returns
    -------
    str | None
        Local timestamp string ``YYYY-MM-DD HH:MM:SS`` or None if no usable record exists.
    """
    rec = _read_last_jsonl_record(FILE_INDEX_PATH)
    if not rec:
        return None

    scan_id = rec.get("last_scan_id")
    if isinstance(scan_id, str) and scan_id.strip():
        dt = _scan_id_to_dt(scan_id)
        if dt:
            return _to_local_str(dt, tz)

    for k in ("last_seen_ts", "first_seen_ts"):
        v = rec.get(k)
        if isinstance(v, (int, float)):
            try:
                dt = datetime.fromtimestamp(float(v), tz=timezone.utc)
                return _to_local_str(dt, tz)
            except Exception:
                pass

    return None


# ----------------------------
# user_stats.parquet tail(1)
# ----------------------------
def get_last_patient_scan() -> Optional[LastPatientScan]:
    """Read the most recent patient scan entry from `user_stats.parquet`.

    Uses DuckDB to avoid loading the full Parquet file into memory. The query selects a
    small set of identifying columns and orders by recency (day desc) with additional
    tie-breakers.

    Returns
    -------
    LastPatientScan | None
        A compact record for the most recent row, or None if the parquet does not exist
        or the query cannot be executed (e.g. missing columns).

    Notes
    -----
    The DuckDB query explicitly casts columns for robustness. If the parquet schema
    differs (missing columns / incompatible types), this function returns None.
    """
    if not USER_STATS_PATH.exists():
        return None

    con = duckdb.connect(database=":memory:")
    try:
        q = f"""
        SELECT
          CAST(patient_id AS VARCHAR) AS patient_id,
          CAST(day AS VARCHAR) AS day,
          CAST(fraction AS INT) AS fraction,
          CAST(field AS VARCHAR) AS field,
          CAST(gantry_angle AS INT) AS gantry_angle
        FROM read_parquet('{USER_STATS_PATH.as_posix()}')
        ORDER BY day DESC, patient_id DESC, fraction DESC, field DESC, gantry_angle DESC
        LIMIT 1
        """
        row = con.execute(q).fetchone()
    except Exception:
        return None
    finally:
        try:
            con.close()
        except Exception:
            pass

    if not row:
        return None

    # NOTE: The row tuple ordering follows the SELECT list:
    #   (patient_id, day, fraction, field, gantry_angle)
    # Ensure the dataclass mapping matches this order.
    return LastPatientScan(
        patient_id=row[0] or "n/a",
        day=row[1] or "n/a",
        fraction=row[2] or "n/a",
        field=row[3] or "n/a",
        gantry_angle=row[4] or "n/a",
    )


# ----------------------------
# Header formatting
# ----------------------------
def format_header_meta(*, tz: str, cache_backend: str) -> str:
    """Build a compact one-line status string for the dashboard header.

    The header is meant to give quick operational context:
    - timezone currently used by the app
    - selected cache backend
    - last pipeline run time (from `file_index.jsonl`)
    - last patient scan identifiers (from `user_stats.parquet`)

    Parameters
    ----------
    tz:
        IANA timezone string used for time display.
    cache_backend:
        Selected cache backend label (e.g. ``disk``, ``memory``, ``none``).

    Returns
    -------
    str
        A single-line string with ` | ` separators, suitable for display in the UI.
    """
    last_run = get_last_pipeline_run_local(tz) or "n/a"
    last_pt = get_last_patient_scan()

    parts = [f"TZ: {tz}", f"Cache: {cache_backend}", f"Pipeline: {last_run}"]

    if last_pt:
        parts.append(
            "Last patient: "
            f"{last_pt.day} | {last_pt.patient_id} | fx {last_pt.fraction} | "
            f"field {last_pt.field} | ga {last_pt.gantry_angle}"
        )
    else:
        parts.append("Last patient: n/a")

    return " | ".join(parts)
