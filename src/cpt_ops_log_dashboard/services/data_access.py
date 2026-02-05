from __future__ import annotations

import hashlib
import json
from typing import Callable, TypeVar

import pandas as pd

from .cache import Cache

T = TypeVar("T")


def _key(ns: str, **kwargs) -> str:
    """Build a stable cache key from a namespace and JSON-serializable arguments."""
    raw = json.dumps(kwargs, default=str, sort_keys=True).encode()
    return ns + ":" + hashlib.sha1(raw).hexdigest()


class DataService:
    """Centralized access to dashboard data marts.

    This service is the single place where the dashboard:
    - discovers available options (e.g. parameters, bounds),
    - loads data from marts (typically Parquet via DuckDB in the viz loaders), and
    - applies small-object caching for metadata.

    Caching policy
    --------------
    The dashboard *does* cache small metadata objects (options, bounds) because they are
    inexpensive and stable within a session.

    The dashboard intentionally *does not* cache large DataFrames by default:
    DuckDB + Parquet reads are fast, marts are typically small, and caching large frames
    increases memory pressure and staleness risk.

    Parameters
    ----------
    cache:
        Cache backend used for small metadata objects and a few small frames (e.g. latest warnings).
    tz:
        Timezone identifier used by data loaders that need consistent time handling.
    max_points:
        Soft limit used by some visualizations to cap plotted points.
    """

    def __init__(self, cache: Cache, tz: str, max_points: int):
        self.cache = cache
        self.tz = tz
        self.max_points = int(max_points)

    # -------------------------
    # Small helper: cache wrapper (ONLY for small metadata objects)
    # -------------------------
    def _cached_small(self, ns: str, compute: Callable[[], T], **kwargs) -> T:
        """Compute a small value once and cache it under a stable key.

        This helper is intended for small, stable metadata such as:
        - dropdown options
        - dataset bounds
        - per-parameter bounds

        Parameters
        ----------
        ns:
            Cache namespace (used as the key prefix).
        compute:
            Zero-arg function that computes the value on cache miss.
        **kwargs:
            Arguments that should participate in the cache key.

        Returns
        -------
        T
            The cached or computed value.
        """
        k = _key(ns, **kwargs)
        hit = self.cache.get(k)
        if hit is not None:
            return hit
        val = compute()
        self.cache.set(k, val)
        return val

    # -------------------------
    # Warnings (small + safe to cache)
    # -------------------------
    def warnings_latest(self, *, n: int = 5) -> pd.DataFrame:
        """Load the latest warnings table for display in the dashboard.

        This is cached because it is small, frequently requested, and used across pages.

        Parameters
        ----------
        n:
            Number of warning rows to return.

        Returns
        -------
        pandas.DataFrame
            Latest warnings, typically already sorted by recency.
        """
        from cpt_ops_log_dashboard.viz.warnings import load_latest_warnings

        k = _key("warnings_latest", n=int(n), tz=self.tz)
        hit = self.cache.get(k)
        if hit is not None:
            return hit
        df = load_latest_warnings(n=int(n), tz=self.tz)
        self.cache.set(k, df)
        return df

    # -------------------------
    # BTVS KPI & Hysteresis (btvs_viz)
    # -------------------------
    def btvs_viz_param_options(self) -> list[str]:
        """Return available BTVS parameters for the main KPI & hysteresis page."""
        from cpt_ops_log_dashboard.viz.btvs_viz import get_param_options

        return self._cached_small("btvs_viz:param_options", get_param_options)

    def btvs_viz_day_bounds(self) -> tuple[str, str]:
        """Return (min_day, max_day) bounds for the BTVS viz dataset."""
        from cpt_ops_log_dashboard.viz.btvs_viz import get_day_bounds

        return self._cached_small("btvs_viz:day_bounds", get_day_bounds)

    def btvs_viz_energy_bounds(self, *, param: str) -> tuple[int, int]:
        """Return (emin, emax) tune-energy bounds available for a given parameter."""
        from cpt_ops_log_dashboard.viz.btvs_viz import get_energy_bounds

        return self._cached_small("btvs_viz:energy_bounds", lambda: get_energy_bounds(param), param=param)

    # NOTE: dataframe getters intentionally do NOT cache (DuckDB parquet reads are fast and marts are small).
    def btvs_viz_hysteresis_df(self, *, param: str, day_start: str, day_end: str) -> pd.DataFrame:
        """Load hysteresis daily data for a parameter and date range."""
        from cpt_ops_log_dashboard.viz.btvs_viz import load_hysteresis

        return load_hysteresis(param, day_start, day_end)

    def btvs_viz_kpi_df(self, *, param: str, day_start: str, day_end: str) -> pd.DataFrame:
        """Load KPI daily data for a parameter and date range."""
        from cpt_ops_log_dashboard.viz.btvs_viz import load_kpi

        return load_kpi(param, day_start, day_end)

    def btvs_viz_abs_df(self, *, param: str, day_start: str, day_end: str, te_min: int, te_max: int) -> pd.DataFrame:
        """Load absolute-vs-energy daily data for a parameter and date range.

        Parameters
        ----------
        te_min, te_max:
            Inclusive tune-energy filter bounds. If inverted, the values are swapped.

        Returns
        -------
        pandas.DataFrame
            Data filtered to the requested tune-energy window.
        """
        from cpt_ops_log_dashboard.viz.btvs_viz import load_abs

        if te_min > te_max:
            te_min, te_max = te_max, te_min
        return load_abs(param, day_start, day_end, te_min, te_max)

    # -------------------------
    # BTVS Pair Drifts
    # -------------------------
    def btvs_pair_drifts_tune_energy_options(self) -> list[int]:
        """Return available tune-energy options for the BTVS Pair Drifts page."""
        from cpt_ops_log_dashboard.viz.btvs_pair_drifts import (
            DEFAULT_MART,
            load_mart,
            tune_energy_options,
        )

        def _compute() -> list[int]:
            mart = load_mart(DEFAULT_MART)
            return tune_energy_options(mart)

        return self._cached_small("btvs_pair_drifts:tune_energy_options", _compute)

    def btvs_pair_drifts_bounds(self) -> tuple[str, str]:
        """Return (min_day, max_day) bounds for the BTVS Pair Drifts mart."""
        from cpt_ops_log_dashboard.viz.btvs_pair_drifts import (
            DEFAULT_MART,
            load_mart,
            mart_bounds,
        )

        def _compute() -> tuple[str, str]:
            mart = load_mart(DEFAULT_MART)
            return mart_bounds(mart)

        return self._cached_small("btvs_pair_drifts:bounds", _compute)

    def btvs_pair_drifts_df(self, *, day_start: str, day_end: str, tune_energy: int | None) -> pd.DataFrame:
        """Load the derived daily-wide dataframe used by the Pair Drifts page.

        The underlying mart is loaded and converted to a daily-wide representation,
        filtered by date range and optionally by tune energy.

        Notes
        -----
        The full mart DataFrame is not cached on purpose. Only small metadata (bounds
        and options) is cached via `_cached_small()`.

        Parameters
        ----------
        day_start, day_end:
            Inclusive date bounds as `YYYY-MM-DD`.
        tune_energy:
            Optional tune-energy filter. If None, data is returned unfiltered by tune energy.

        Returns
        -------
        pandas.DataFrame
            Daily-wide dataframe ready for plotting.
        """
        from cpt_ops_log_dashboard.viz.btvs_pair_drifts import (
            DEFAULT_MART,
            load_mart,
            mart_to_daily_wide,
        )

        mart = load_mart(DEFAULT_MART)
        return mart_to_daily_wide(mart, tune_energy=tune_energy, date_range=(day_start, day_end))

    def btvs_pair_drifts_daily_wide_df(self, *, tune_energy: int | None, day_start: str, day_end: str) -> pd.DataFrame:
        """Backwards-compatible alias for `btvs_pair_drifts_df()`."""
        return self.btvs_pair_drifts_df(day_start=day_start, day_end=day_end, tune_energy=tune_energy)

    # -------------------------
    # User Stats Pair Plots
    # -------------------------
    def user_stats_pair_options(self) -> list[str]:
        """Return available pair keys for the User Stats Pair Plots dropdown."""
        from cpt_ops_log_dashboard.viz.user_stats_pairs import PAIR_OPTIONS

        return list(PAIR_OPTIONS.keys())

    def user_stats_pairs_options(self) -> dict[str, tuple[str, str]]:
        """Return the mapping of pair key -> (left_metric, right_metric)."""
        from cpt_ops_log_dashboard.viz.user_stats_pairs import PAIR_OPTIONS

        return PAIR_OPTIONS

    def user_stats_day_bounds(self) -> tuple[str, str]:
        """Return (min_day, max_day) bounds for the user-stats daily dataset."""
        from cpt_ops_log_dashboard.viz.user_stats_pairs import get_day_bounds

        return self._cached_small("user_stats:day_bounds", get_day_bounds)

    def user_stats_pairs_day_bounds(self) -> tuple[str, str]:
        """Backwards-compatible alias for `user_stats_day_bounds()`."""
        return self.user_stats_day_bounds()

    def user_stats_pair_df(self, *, pair: str, day_start: str, day_end: str) -> pd.DataFrame:
        """Resolve a pair key to metrics and load the underlying daily-angle data.

        Parameters
        ----------
        pair:
            Pair key as used in the UI dropdown (must exist in `PAIR_OPTIONS`).
        day_start, day_end:
            Inclusive date bounds as `YYYY-MM-DD`.

        Returns
        -------
        pandas.DataFrame
            Daily-angle pair data. Returns an empty DataFrame if the pair key is missing.
        """
        from cpt_ops_log_dashboard.viz.user_stats_pairs import (
            PAIR_OPTIONS,
            load_pair_daily_angle,
        )

        if not pair:
            return pd.DataFrame()

        metrics = PAIR_OPTIONS.get(pair)
        if not metrics:
            # Keep pages robust even if options drift; empty frame yields empty charts.
            return pd.DataFrame()

        left_metric, right_metric = metrics
        return load_pair_daily_angle(day_start, day_end, left_metric, right_metric)

    def user_stats_pair_daily_angle_df(
        self, *, day_start: str, day_end: str, left_metric: str, right_metric: str
    ) -> pd.DataFrame:
        """Load user-stats pair daily-angle data for explicit metric names.

        This is the more explicit API used by the current page implementation.

        Parameters
        ----------
        day_start, day_end:
            Inclusive date bounds as `YYYY-MM-DD`.
        left_metric, right_metric:
            Metric identifiers to load.

        Returns
        -------
        pandas.DataFrame
            Daily-angle pair data for the requested metrics.
        """
        from cpt_ops_log_dashboard.viz.user_stats_pairs import load_pair_daily_angle

        return load_pair_daily_angle(day_start, day_end, left_metric, right_metric)
