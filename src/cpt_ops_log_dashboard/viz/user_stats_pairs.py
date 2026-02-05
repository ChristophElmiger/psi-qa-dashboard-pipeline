# src/cpt_ops_log_dashboard/viz/user_stats_pairs.py
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Dict, Tuple

import duckdb
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

try:
    from cpt_shared import GOLD_MARTS  # type: ignore
except Exception:
    GOLD_MARTS = Path("data/gold/marts")

"""
User Stats "pair plots" visualization helpers.

This module backs the "User Stats Pair Plots" dashboard page. It provides:
- access to the `user_stats_daily_angle_long` mart via DuckDB (Parquet glob)
- a small set of curated pair options (left metric vs right metric)
- loaders that return daily-per-angle left/right values and their delta
- two figure builders:
  - a "parallelism" view: rolling medians and baseline-centered delta with control limits
  - a "legacy" view: per-angle scatter panels for left/right values over time

DuckDB usage
------------
A single in-memory DuckDB connection is cached per process. A view is created over
the Parquet mart glob so the loaders can query efficiently without reading all files
into memory.

The DataService layer is expected to cache small metadata (e.g. day bounds) and call
these loaders for actual data frames.
"""

MART_DIR = Path(GOLD_MARTS) / "user_stats_daily_angle_long"
"""Directory containing the user-stats daily-per-angle mart (long format)."""

MART_GLOB = str(MART_DIR / "*.parquet")
"""Parquet glob used to build the DuckDB view for user stats daily long mart."""

PAIR_OPTIONS: Dict[str, Tuple[str, str]] = {
    "u_mean_unweighted / t_mean_unweighted": ("u_mean_unweighted", "t_mean_unweighted"),
    "u_mean_weighted / t_mean_weighted": ("u_mean_weighted", "t_mean_weighted"),
    "u_std_unweighted / t_std_unweighted": ("u_std_unweighted", "t_std_unweighted"),
    "u_std_weighted / t_std_weighted": ("u_std_weighted", "t_std_weighted"),
    "u_scanning_range / t_scanning_range": ("u_scanning_range", "t_scanning_range"),
    "m1_dose_dev_mu / m2_dose_dev_mu": ("m1_dose_dev_mu", "m2_dose_dev_mu"),
    "m1_mean_dev_mu / m2_mean_dev_mu": ("m1_mean_dev_mu", "m2_mean_dev_mu"),
    "m1_mean_dev_pct / m2_mean_dev_pct": ("m1_mean_dev_pct", "m2_mean_dev_pct"),
}
"""Curated metric pair definitions shown to users.

Keys are display labels; values are (left_metric, right_metric) names as stored in the mart.
"""


def robust_sigma_mad(x: pd.Series) -> float:
    """Return a robust scale estimate using MAD (median absolute deviation).

    The result is scaled by 1.4826 so that it approximates standard deviation under
    normality assumptions.

    Parameters
    ----------
    x:
        Input series (numeric or coercible to numeric).

    Returns
    -------
    float
        Robust sigma estimate. Returns NaN for empty/all-missing input.
    """
    x = pd.to_numeric(x, errors="coerce").dropna()
    if x.empty:
        return np.nan
    med = x.median()
    mad = (x - med).abs().median()
    return 1.4826 * mad


def auto_ylim(
    left: pd.Series,
    right: pd.Series,
    *,
    q_lo: float = 1.0,
    q_hi: float = 99.0,
    pad_frac: float = 0.08,
    symmetric: bool | None = None,
    left_name: str = "",
    right_name: str = "",
) -> tuple[float, float]:
    """Compute a reasonable y-axis range from two series.

    This is used by the legacy pair plot to keep y-limits stable and readable.

    Strategy
    --------
    - Combine both series and drop NaNs
    - Use percentile range [q_lo, q_hi]
    - Apply a padding fraction
    - Optionally enforce symmetry around 0 for "deviation-like" metrics

    Parameters
    ----------
    left, right:
        Series to consider for the y-axis range.
    q_lo, q_hi:
        Percentile bounds used to ignore extreme outliers.
    pad_frac:
        Fraction of the span to pad on both sides.
    symmetric:
        If True, enforce symmetric limits around 0. If None, infer based on names.
    left_name, right_name:
        Metric labels used only for symmetry inference when `symmetric` is None.

    Returns
    -------
    tuple[float, float]
        (ymin, ymax) axis limits.
    """
    s = pd.concat(
        [pd.to_numeric(left, errors="coerce"), pd.to_numeric(right, errors="coerce")],
        axis=0,
    ).dropna()
    if s.empty:
        return (-1.0, 1.0)

    lo = float(np.percentile(s.to_numpy(), q_lo))
    hi = float(np.percentile(s.to_numpy(), q_hi))

    if not np.isfinite(lo) or not np.isfinite(hi) or lo == hi:
        m = float(s.median()) if np.isfinite(float(s.median())) else 0.0
        return (m - 1.0, m + 1.0)

    if symmetric is None:
        name = f"{left_name} {right_name}".lower()
        symmetric = any(k in name for k in ["dev", "mean", "std", "corr", "residual", "delta", "pct"])

    if symmetric:
        m = max(abs(lo), abs(hi))
        lo, hi = -m, m

    span = hi - lo
    pad = pad_frac * span
    return (lo - pad, hi + pad)


def _make_duckdb_connection() -> duckdb.DuckDBPyConnection:
    """Create an in-memory DuckDB connection with dashboard-friendly pragmas."""
    con = duckdb.connect(database=":memory:")
    con.execute("PRAGMA enable_progress_bar=false;")
    con.execute("PRAGMA enable_object_cache=true;")
    return con


@lru_cache(maxsize=1)
def _get_con() -> duckdb.DuckDBPyConnection:
    """Return a singleton DuckDB connection and register the mart view.

    The view name is `user_stats_daily_long` and reads from the Parquet glob `MART_GLOB`.

    Returns
    -------
    duckdb.DuckDBPyConnection
        Cached connection object.
    """
    con = _make_duckdb_connection()
    con.execute(f"CREATE OR REPLACE VIEW user_stats_daily_long AS SELECT * FROM read_parquet('{MART_GLOB}');")
    return con


def get_day_bounds() -> tuple[str, str]:
    """Return available (min_day, max_day) bounds for the user stats mart.

    Returns ISO date strings (`YYYY-MM-DD`). If the mart is empty/unavailable, returns
    today's date for both bounds.
    """
    con = _get_con()
    row = con.execute("SELECT min(day)::DATE AS mn, max(day)::DATE AS mx FROM user_stats_daily_long;").fetchone()
    if row is None or row[0] is None or row[1] is None:
        today = pd.Timestamp.today().date().isoformat()
        return today, today
    return row[0].isoformat(), row[1].isoformat()


def load_pair_daily_angle(day_start: str, day_end: str, left_metric: str, right_metric: str) -> pd.DataFrame:
    """Load daily per-angle values for a (left_metric, right_metric) pair.

    The underlying mart is long format with columns:
    - day, gantry_angle, metric, value_median_masked, ...

    This loader:
    - filters to the requested date range and metrics
    - joins left/right on (day, gantry_angle)
    - computes `delta = left_value - right_value`

    Notes
    -----
    The loader uses `value_median_masked`, assuming the mart already applies minimum-N
    filtering (masked values are null).

    Parameters
    ----------
    day_start, day_end:
        Inclusive bounds as `YYYY-MM-DD`.
    left_metric, right_metric:
        Metric names as stored in the mart.

    Returns
    -------
    pandas.DataFrame
        Columns: day, gantry_angle, left_value, right_value, delta.
        Values are numeric with rows containing NaNs dropped.
    """
    con = _get_con()
    df = con.execute(
        """
        WITH src AS (
          SELECT
            day::DATE AS day,
            gantry_angle,
            metric,
            value_median_masked AS v
          FROM user_stats_daily_long
          WHERE day >= ?::DATE
            AND day <= ?::DATE
            AND metric IN (?, ?)
            AND gantry_angle IS NOT NULL
            AND v IS NOT NULL
        )
        SELECT
          l.day,
          l.gantry_angle,
          l.v AS left_value,
          r.v AS right_value,
          (l.v - r.v) AS delta
        FROM src l
        JOIN src r
          ON l.day = r.day
         AND l.gantry_angle = r.gantry_angle
        WHERE l.metric = ?
          AND r.metric = ?
        ORDER BY l.day, l.gantry_angle
        """,
        [day_start, day_end, left_metric, right_metric, left_metric, right_metric],
    ).df()

    if not df.empty:
        df["day"] = pd.to_datetime(df["day"])
        df["gantry_angle"] = pd.to_numeric(df["gantry_angle"], errors="coerce")
        df["left_value"] = pd.to_numeric(df["left_value"], errors="coerce")
        df["right_value"] = pd.to_numeric(df["right_value"], errors="coerce")
        df["delta"] = pd.to_numeric(df["delta"], errors="coerce")
        df = df.dropna(subset=["day", "gantry_angle", "left_value", "right_value", "delta"])
    return df


def blank_figure(msg: str, *, height: int = 360) -> go.Figure:
    """Return a simple placeholder figure containing a centered message."""
    fig = go.Figure()
    fig.add_annotation(text=msg, x=0.5, y=0.5, xref="paper", yref="paper", showarrow=False)
    fig.update_layout(height=height, margin=dict(l=40, r=20, t=50, b=40))
    return fig


def build_parallelism_figure(
    df_pair: pd.DataFrame,
    *,
    left_label: str,
    right_label: str,
    rolling_days: int = 7,
    baseline_days: int = 60,
    center_on: str = "median",
    show_zero_line: bool = True,
    height: int | None = None,
) -> go.Figure:
    """Build the "parallelism" view for a metric pair.

    This view is designed to quickly assess whether the two metrics move together
    (top panel) and whether their difference (delta) is stable (bottom panel).

    The input `df_pair` is expected to contain per-day/per-angle rows with:
    `day`, `left_value`, `right_value`, and `delta`.

    Processing
    ----------
    - Collapse per-angle data to a daily median for left/right/delta
    - Apply a time-based rolling mean (window = `rolling_days`)
    - Compute a baseline-centered reference for delta from the first `baseline_days`
      (starting at the first available day):
        - center level = mean or median of baseline delta
        - ±2σ band where σ is MAD-based robust sigma

    Parameters
    ----------
    df_pair:
        Output of `load_pair_daily_angle` for a selected pair.
    left_label, right_label:
        Human-readable labels for the two metrics.
    rolling_days:
        Rolling window length (time-based) in days.
    baseline_days:
        Baseline window length in days used to estimate center/band.
    center_on:
        Either `"mean"` or `"median"` (controls baseline center estimate).
    show_zero_line:
        Whether to draw a horizontal y=0 reference line on the delta panel.
    height:
        Optional explicit figure height in pixels.

    Returns
    -------
    plotly.graph_objects.Figure
        Two-row figure: rolling left/right (top) and rolling delta (bottom) with
        optional center/band overlays.
    """
    if df_pair.empty:
        return blank_figure("No data available for selected window and pair (check date range / thresholds).")

    daily = (
        df_pair.groupby("day", as_index=False)
        .agg(
            left=("left_value", "median"),
            right=("right_value", "median"),
            delta=("delta", "median"),
            n_angles=("delta", lambda x: int(pd.Series(x).notna().sum())),
        )
        .sort_values("day")
    )

    d = daily.set_index("day").copy()
    d["left_roll"] = d["left"].rolling(f"{rolling_days}D", min_periods=3).mean()
    d["right_roll"] = d["right"].rolling(f"{rolling_days}D", min_periods=3).mean()
    d["delta_roll"] = d["delta"].rolling(f"{rolling_days}D", min_periods=3).mean()
    daily = d.reset_index()

    mu0 = band_lo = band_hi = None
    if not daily.empty:
        start = daily["day"].min()
        base_end = start + pd.Timedelta(days=int(baseline_days))
        base = daily[(daily["day"] >= start) & (daily["day"] < base_end)]
        base_delta = base["delta"].dropna()
        if not base_delta.empty:
            mu0 = float(base_delta.mean()) if (center_on == "mean") else float(base_delta.median())
            sigma = robust_sigma_mad(base_delta)
            if np.isfinite(sigma):
                band_hi = mu0 + 2.0 * sigma
                band_lo = mu0 - 2.0 * sigma

    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.08,
        subplot_titles=(
            f"{left_label} vs {right_label} (rolling {rolling_days}D)",
            f"Delta = {left_label} − {right_label} (rolling {rolling_days}D, baseline centered)",
        ),
    )

    fig.add_trace(
        go.Scatter(x=daily["day"], y=daily["left_roll"], mode="lines", name=left_label),
        row=1,
        col=1,
    )
    fig.add_trace(
        go.Scatter(x=daily["day"], y=daily["right_roll"], mode="lines", name=right_label),
        row=1,
        col=1,
    )
    fig.add_trace(
        go.Scatter(x=daily["day"], y=daily["delta_roll"], mode="lines", name="delta (rolling)"),
        row=2,
        col=1,
    )

    shapes = []
    x0 = daily["day"].min()
    x1 = daily["day"].max()

    if show_zero_line:
        shapes.append(
            dict(
                type="line",
                xref="x",
                yref="y2",
                x0=x0,
                x1=x1,
                y0=0,
                y1=0,
                line=dict(width=1, color="rgba(0,0,0,0.35)"),
            )
        )
    if mu0 is not None:
        shapes.append(
            dict(
                type="line",
                xref="x",
                yref="y2",
                x0=x0,
                x1=x1,
                y0=mu0,
                y1=mu0,
                line=dict(width=2, color="rgba(0,0,0,0.65)"),
            )
        )
    if band_lo is not None and band_hi is not None:
        shapes.append(
            dict(
                type="line",
                xref="x",
                yref="y2",
                x0=x0,
                x1=x1,
                y0=band_hi,
                y1=band_hi,
                line=dict(width=1, dash="dash", color="rgba(0,0,0,0.55)"),
            )
        )
        shapes.append(
            dict(
                type="line",
                xref="x",
                yref="y2",
                x0=x0,
                x1=x1,
                y0=band_lo,
                y1=band_lo,
                line=dict(width=1, dash="dash", color="rgba(0,0,0,0.55)"),
            )
        )

    layout_kwargs = dict(
        margin=dict(l=50, r=20, t=70, b=40),
        shapes=shapes,
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
        autosize=True,
    )
    if height is not None:
        layout_kwargs["height"] = int(height)
    fig.update_layout(**layout_kwargs)
    fig.update_xaxes(showgrid=True, gridcolor="rgba(0,0,0,0.08)")
    fig.update_yaxes(showgrid=True, gridcolor="rgba(0,0,0,0.08)")
    fig.update_yaxes(title_text="Value", row=1, col=1)
    fig.update_yaxes(title_text="Delta", row=2, col=1)
    fig.update_xaxes(title_text="Day", row=2, col=1)
    return fig


def build_legacy_pair_figure(
    df_pair: pd.DataFrame,
    *,
    left_label: str,
    right_label: str,
    q_lo: float = 1.0,
    q_hi: float = 99.0,
    pad_frac: float = 0.08,
    symmetric: bool | None = None,
    height: int | None = None,
) -> go.Figure:
    """Build the legacy "two scatter panels" view for a metric pair.

    This view plots the raw per-angle values as scatter points:
    - top panel: left metric value vs day
    - bottom panel: right metric value vs day
    Marker color encodes gantry_angle.

    Y-limits are shared and computed using `auto_ylim` to keep the panels comparable.

    Parameters
    ----------
    df_pair:
        Output of `load_pair_daily_angle` for a selected pair.
    left_label, right_label:
        Human-readable labels for the two metrics.
    q_lo, q_hi, pad_frac, symmetric:
        Parameters passed through to `auto_ylim`.
    height:
        Optional explicit figure height in pixels.

    Returns
    -------
    plotly.graph_objects.Figure
        Two-row scatter figure with shared x-axis.
    """
    if df_pair.empty:
        return blank_figure(
            "No data available for selected window and pair (check date range / thresholds).",
            height=int(height or 520),
        )

    y0, y1 = auto_ylim(
        df_pair["left_value"],
        df_pair["right_value"],
        q_lo=q_lo,
        q_hi=q_hi,
        pad_frac=pad_frac,
        symmetric=symmetric,
        left_name=left_label,
        right_name=right_label,
    )

    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.08,
        subplot_titles=(left_label, right_label),
    )

    fig.add_trace(
        go.Scatter(
            x=df_pair["day"],
            y=df_pair["left_value"],
            mode="markers",
            marker=dict(
                size=6,
                color=df_pair["gantry_angle"],
                colorscale="Turbo",
                showscale=False,
                opacity=0.8,
            ),
            showlegend=False,
        ),
        row=1,
        col=1,
    )

    fig.add_trace(
        go.Scatter(
            x=df_pair["day"],
            y=df_pair["right_value"],
            mode="markers",
            marker=dict(
                size=6,
                color=df_pair["gantry_angle"],
                colorscale="Turbo",
                showscale=True,
                colorbar=dict(title="gantry_angle (deg)"),
                opacity=0.8,
            ),
            showlegend=False,
        ),
        row=2,
        col=1,
    )

    x0 = df_pair["day"].min()
    x1 = df_pair["day"].max()
    shapes = [
        dict(
            type="line",
            xref="x",
            yref="y",
            x0=x0,
            x1=x1,
            y0=0,
            y1=0,
            line=dict(width=1, color="rgba(0,0,0,0.35)"),
        ),
        dict(
            type="line",
            xref="x2",
            yref="y2",
            x0=x0,
            x1=x1,
            y0=0,
            y1=0,
            line=dict(width=1, color="rgba(0,0,0,0.35)"),
        ),
    ]

    layout_kwargs = dict(margin=dict(l=50, r=20, t=70, b=40), shapes=shapes, autosize=True)
    if height is not None:
        layout_kwargs["height"] = int(height)
    fig.update_layout(**layout_kwargs)
    fig.update_yaxes(range=[y0, y1], row=1, col=1, title_text=left_label)
    fig.update_yaxes(range=[y0, y1], row=2, col=1, title_text=right_label)
    fig.update_xaxes(title_text="Day", row=2, col=1)
    fig.update_xaxes(showgrid=True, gridcolor="rgba(0,0,0,0.08)")
    fig.update_yaxes(showgrid=True, gridcolor="rgba(0,0,0,0.08)")
    return fig
