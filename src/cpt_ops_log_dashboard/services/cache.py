from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Optional

CacheBackend = Literal["disk", "memory", "none"]


@dataclass
class Cache:
    """Small, opinionated cache wrapper used by the dashboard.

    The dashboard frequently performs repeated data loads / transforms (e.g., reading
    Parquet marts, running simple DuckDB queries). This class provides a minimal
    cache interface with three backends:

    - ``disk``: persistent cache using `diskcache.Cache` (if available)
    - ``memory``: per-process dict cache
    - ``none``: caching disabled

    Notes
    -----
    - TTL is applied only for the disk backend (via diskcache's `expire` argument).
      The in-memory backend currently does not enforce TTL; it is a simple dict.
    - Backend objects are stored on private fields (`_disk`, `_mem`) so callers only
      interact through `get()` and `set()`.
    """

    backend: CacheBackend
    """Selected backend: ``"disk"``, ``"memory"``, or ``"none"``."""

    ttl: int
    """Time-to-live in seconds. ``<= 0`` means "no expiration" (disk backend only)."""

    _disk: Any = None
    """Underlying diskcache object when ``backend == "disk"`` (kept as Any to avoid hard dependency)."""

    _mem: Optional[dict[str, Any]] = None
    """Underlying dict store when ``backend == "memory"``."""

    def get(self, key: str) -> Any | None:
        """Fetch a cached value.

        Parameters
        ----------
        key:
            Cache key.

        Returns
        -------
        Any | None
            Cached value if present, otherwise None.
        """
        if self.backend == "disk" and self._disk is not None:
            return self._disk.get(key)
        if self.backend == "memory" and self._mem is not None:
            return self._mem.get(key)
        return None

    def set(self, key: str, value: Any) -> None:
        """Store a value in the cache.

        Parameters
        ----------
        key:
            Cache key.
        value:
            Value to cache. Must be serializable for disk caching.

        Notes
        -----
        - For the disk backend, TTL is passed to `diskcache` as `expire` (seconds).
        - For the memory backend, the value is stored in a dict without expiration.
        """
        if self.backend == "disk" and self._disk is not None:
            expire = None if self.ttl <= 0 else int(self.ttl)
            self._disk.set(key, value, expire=expire)
            return
        if self.backend == "memory" and self._mem is not None:
            self._mem[key] = value


def init_cache(backend: str, directory: str, ttl: int) -> Cache:
    """Create and initialize a cache instance for the requested backend.

    Parameters
    ----------
    backend:
        Backend selector (case-insensitive): ``"disk"``, ``"memory"``, or ``"none"``.
        Unknown values are treated as ``"none"``.
    directory:
        Directory for the disk backend cache.
    ttl:
        Time-to-live in seconds. ``<= 0`` disables expiration (disk backend only).

    Returns
    -------
    Cache
        Initialized cache wrapper. If disk cache initialization fails, the function
        falls back to ``backend="none"`` and logs a single line to stdout.
    """
    b = (backend or "none").strip().lower()
    if b == "disk":
        try:
            import diskcache  # type: ignore

            c = diskcache.Cache(directory)
            return Cache(backend="disk", ttl=int(ttl), _disk=c)
        except Exception as e:
            print(f"[cache] diskcache init failed; falling back to none. directory={directory!r} err={e!r}")
            return Cache(backend="none", ttl=int(ttl))

    if b == "memory":
        return Cache(backend="memory", ttl=int(ttl), _mem={})

    return Cache(backend="none", ttl=int(ttl))
