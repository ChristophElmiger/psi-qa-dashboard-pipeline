from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Dashboard runtime settings loaded from environment variables.

    This class centralizes the small set of configuration values the dashboard needs.
    Values are read from environment variables using the prefix configured in `model_config`
    (default: ``GANTRY_``), with sane defaults for local development.

    Examples
    --------
    - ``GANTRY_TZ=Europe/Zurich``
    - ``GANTRY_CACHE_BACKEND=disk`` (or ``memory`` / ``none``)
    - ``GANTRY_CACHE_DIR=/var/tmp/cpt-ops-cache``
    - ``GANTRY_CACHE_TTL_SEC=600``
    - ``GANTRY_MAX_POINTS=120000``
    - ``GANTRY_GOLD_MARTS_DIR=/path/to/data/gold/marts``

    Notes
    -----
    - Pydantic v2 uses `pydantic-settings`.
    - `gold_marts_dir` is optional and is primarily intended for deployments where the
      marts directory is mounted at a non-default location.
    """

    tz: str = Field(default="Europe/Zurich")
    """Timezone used for display and time-based filtering (IANA identifier)."""

    cache_backend: Literal["disk", "memory", "none"] = Field(default="disk")
    """Cache backend used by the dashboard (`diskcache` if available for `disk`)."""

    cache_dir: Path = Field(default=Path(".cache"))
    """Directory used for the disk cache backend."""

    cache_ttl_sec: int = Field(default=600)
    """Cache TTL in seconds (disk backend only; <=0 disables expiration)."""

    max_points: int = Field(default=120_000)
    """Soft cap on points plotted in some visualizations (to keep UI responsive)."""

    gold_marts_dir: Path | None = Field(default=None)
    """Optional override for the marts root directory (deployment-friendly)."""

    # Pydantic settings configuration.
    model_config = SettingsConfigDict(
        env_prefix="GANTRY_",
        case_sensitive=False,
    )
