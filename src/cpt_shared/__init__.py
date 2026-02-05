# src/cpt_shared/__init__.py
"""
Convenience exports + helpers for canonical paths.

Usage
-----
from cpt_ops_log_pipeline.config import (
    P, ROOT, DATA, STATE, CACHE, METADATA,
    LANDING, ARCHIVE, BRONZE, SILVER, GOLD, GOLD_MARTS, LOGS,
    paths_dict, format_paths,
)

print(format_paths())   # pretty, multi-line overview
d = paths_dict()        # machine-friendly mapping
"""

from __future__ import annotations

from .paths import (
    ARCHIVE,
    BRONZE,
    CACHE,
    DATA,
    GOLD,
    GOLD_MARTS,
    LANDING,
    LOGS,
    METADATA,
    ROOT,
    SILVER,
    STATE,
    P,
    Paths,
    get_paths,
)

__all__ = [
    # types + factories
    "Paths",
    "get_paths",
    # global resolved object
    "P",
    # individual path aliases
    "ROOT",
    "DATA",
    "STATE",
    "CACHE",
    "METADATA",
    "LANDING",
    "ARCHIVE",
    "BRONZE",
    "SILVER",
    "GOLD",
    "GOLD_MARTS",
    "LOGS",
    # helpers
    "paths_dict",
    "format_paths",
]


def paths_dict() -> dict[str, str]:
    """Return all canonical paths as a plain dict of strings (absolute)."""
    return {
        "ROOT": str(ROOT),
        "DATA": str(DATA),
        "STATE": str(STATE),
        "CACHE": str(CACHE),
        "METADATA": str(METADATA),
        "LANDING": str(LANDING),
        "ARCHIVE": str(ARCHIVE),
        "BRONZE": str(BRONZE),
        "SILVER": str(SILVER),
        "GOLD": str(GOLD),
        "GOLD_MARTS": str(GOLD_MARTS),
        "LOGS": str(LOGS),
    }


def format_paths(prefix: str = "• ") -> str:
    """Pretty multi-line representation of all canonical paths."""
    d = paths_dict()
    order = [
        "ROOT",
        "DATA",
        "STATE",
        "CACHE",
        "METADATA",
        "LANDING",
        "ARCHIVE",
        "BRONZE",
        "SILVER",
        "GOLD",
        "GOLD_MARTS",
        "LOGS",
    ]
    lines = ["Paths:"]
    for k in order:
        lines.append(f"{prefix}{k:10s} {d[k]}")
    return "\n".join(lines)
