from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional


@dataclass(frozen=True)
class Paths:
    """Resolved filesystem paths used by the ingest/pipeline.

    Instances are produced by `get_paths()` and may be overridden via environment
    variables (see `get_paths` docstring for the full list).

    The dataclass separates:
    - **roots**: repo/data/state/cache/metadata roots
    - **layers**: landing/archive/bronze/silver/gold/marts
    - **misc**: logs
    """

    # roots
    repo_root: Path
    data_root: Path
    state_root: Path
    cache_root: Path
    metadata_root: Path

    # data layers
    landing: Path
    archive: Path
    bronze: Path
    silver: Path
    gold: Path
    gold_marts: Path

    # misc
    logs: Path


def _find_repo_root() -> Path:
    """Best-effort heuristic to locate the repository root.

    Strategy
    --------
    - Walk upward from this file looking for either:
      - `pyproject.toml` (preferred), or
      - `.git` (common in dev checkouts)
    - If neither is found, fall back to the current working directory.

    Returns
    -------
    pathlib.Path
        Candidate repository root.
    """
    here = Path(__file__).resolve()
    for p in [here] + list(here.parents):
        if (p / "pyproject.toml").exists() or (p / ".git").exists():
            return p
    return Path.cwd()


def _resolve_under(root: Path, value: str | Path) -> Path:
    """Resolve a path under a root unless it is already absolute.

    Parameters
    ----------
    root:
        Base directory used for relative values.
    value:
        A path-like value. If absolute, it is returned unchanged.

    Returns
    -------
    pathlib.Path
        Absolute path.
    """
    v = Path(value)
    return v if v.is_absolute() else (root / v)


def get_paths(
    *,
    repo_root: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
) -> Paths:
    """Compute canonical paths with environment-variable overrides.

    The pipeline uses a consistent directory layout by default, but every component
    can be overridden via environment variables.

    Override rules
    --------------
    - All values are interpreted as **relative to `repo_root`** unless absolute.
    - `repo_root` defaults to `_find_repo_root()`.

    Environment variables
    ---------------------
    Roots:
    - `GANTRY_DATA_ROOT`   (default: `data`)
    - `GANTRY_STATE_ROOT`  (default: `<data_root>/state`)
    - `GANTRY_CACHE_ROOT`  (default: `.cache`)
    - `GANTRY_METADATA`    (default: `metadata`)

    Layers:
    - `GANTRY_LANDING`     (default: `landing`)
    - `GANTRY_ARCHIVE`     (default: `<data_root>/archive`)
    - `GANTRY_BRONZE`      (default: `<data_root>/bronze`)
    - `GANTRY_SILVER`      (default: `<data_root>/silver`)
    - `GANTRY_GOLD`        (default: `<data_root>/gold`)
    - `GANTRY_GOLD_MARTS`  (default: `<gold>/marts`)
    - `GANTRY_LOGS`        (default: `<data_root>/logs`)

    Directory creation policy
    -------------------------
    - The function attempts to create all *writable* directories (parents=True).
    - The **landing directory is not created** because it is often an external,
      read-only mount point in deployments.
    - On read-only environments, `PermissionError` is ignored for best-effort startup.

    Parameters
    ----------
    repo_root:
        Explicit repository root override. If None, auto-detected.
    env:
        Mapping to read environment variables from. Defaults to `os.environ`.

    Returns
    -------
    Paths
        Fully resolved paths object.
    """
    root = (repo_root or _find_repo_root()).resolve()
    env_map: Mapping[str, str] = env if env is not None else os.environ

    # Base directories
    data_root = _resolve_under(root, env_map.get("GANTRY_DATA_ROOT", "data")).resolve()
    state_root = _resolve_under(root, env_map.get("GANTRY_STATE_ROOT", str(data_root / "state"))).resolve()
    cache_root = _resolve_under(root, env_map.get("GANTRY_CACHE_ROOT", ".cache")).resolve()
    metadata_root = _resolve_under(root, env_map.get("GANTRY_METADATA", "metadata")).resolve()

    # Layered data directories (can be overridden individually)
    landing_default = "landing"
    landing = _resolve_under(root, env_map.get("GANTRY_LANDING", landing_default)).resolve()

    archive = _resolve_under(root, env_map.get("GANTRY_ARCHIVE", str(data_root / "archive"))).resolve()
    bronze = _resolve_under(root, env_map.get("GANTRY_BRONZE", str(data_root / "bronze"))).resolve()
    silver = _resolve_under(root, env_map.get("GANTRY_SILVER", str(data_root / "silver"))).resolve()
    gold = _resolve_under(root, env_map.get("GANTRY_GOLD", str(data_root / "gold"))).resolve()
    gold_marts = _resolve_under(root, env_map.get("GANTRY_GOLD_MARTS", str(gold / "marts"))).resolve()

    logs = _resolve_under(root, env_map.get("GANTRY_LOGS", str(data_root / "logs"))).resolve()

    # Ensure only writable dirs exist.
    # Do NOT create the landing dir here (it is usually a read-only external mount).
    def _ensure(p: Path) -> None:
        """Best-effort mkdir for writable paths."""
        try:
            p.mkdir(parents=True, exist_ok=True)
        except PermissionError:
            # On read-only hosts (e.g., volume mount targets) just skip
            pass

    for p in (
        data_root,
        state_root,
        cache_root,
        metadata_root,
        archive,
        bronze,
        silver,
        gold,
        gold_marts,
        logs,
    ):
        _ensure(p)

    return Paths(
        repo_root=root,
        data_root=data_root,
        state_root=state_root,
        cache_root=cache_root,
        metadata_root=metadata_root,
        landing=landing,
        archive=archive,
        bronze=bronze,
        silver=silver,
        gold=gold,
        gold_marts=gold_marts,
        logs=logs,
    )


# Global, eagerly-resolved paths (handy for simple modules and notebooks)
P: Paths = get_paths()

# Convenience aliases (import what you need)
ROOT: Path = P.repo_root
DATA: Path = P.data_root
STATE: Path = P.state_root
CACHE: Path = P.cache_root
METADATA: Path = P.metadata_root

LANDING: Path = P.landing
ARCHIVE: Path = P.archive
BRONZE: Path = P.bronze
SILVER: Path = P.silver
GOLD: Path = P.gold
GOLD_MARTS: Path = P.gold_marts

LOGS: Path = P.logs

__all__ = [
    "Paths",
    "get_paths",
    "P",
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
