# src/cpt_ops_log_dashboard/viz/btvs_viz.py
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import List, Tuple

import duckdb
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from cpt_shared import GOLD_MARTS

"""
Visualization data access + figure building for the main BTVS dashboard page.

This module provides:
- DuckDB-backed loaders for Parquet marts (hysteresis / KPI / absolute-by-energy)
- small metadata queries (parameter options, day bounds, energy bounds)
- figure construction for the 2x2 "KPI & Hysteresis" dashboard

DuckDB usage
------------
A single in-memory DuckDB connection is cached per process. Three views are created
over Parquet file globs:
- `hyst`: hysteresis signature mart (per day / tune_id / energy)
- `kpi`:  daily KPI mart (aggregated per day)
- `abs`:  daily absolute value mart (per day / tune_energy)

The DataService layer is responsible for caching small metadata and coordinating calls.
"""


# ----------------------------
# Mart paths
# ----------------------------

_BASE = Path(GOLD_MARTS) / "btvs_viz"
"""Base directory containing BTVS viz marts."""

_HYST_GLOB = str(_BASE / "hysteresis_tune_daily" / "**" / "*.parquet")
"""Parquet glob for hysteresis-per-tune daily mart."""

_KPI_GLOB = str(_BASE / "hysteresis_kpi_daily" / "**" / "*.parquet")
"""Parquet glob for KPI daily mart."""

_ABS_GLOB = str(_BASE / "absolute_daily_energy" / "**" / "*.parquet")
"""Parquet glob for absolute-by-energy daily mart."""


# ----------------------------
# Robust scale helper
# ----------------------------


def robust_sigma_mad(x: pd.Series) -> float:
    """Return a robust scale estimate using MAD (median absolute deviation).

    The result is scaled by 1.4826 so that it approximates standard deviation for
    normally distributed residuals.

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


# ----------------------------
# DuckDB connection + views (lazy singleton per process)
# ----------------------------


def _make_duckdb_connection() -> duckdb.DuckDBPyConnection:
    """Create an in-memory DuckDB connection with dashboard-friendly pragmas."""
    con = duckdb.connect(database=":memory:")
    con.execute("PRAGMA enable_progress_bar=false;")
    con.execute("PRAGMA enable_object_cache=true;")
    return con


@lru_cache(maxsize=1)
def _get_con() -> duckdb.DuckDBPyConnection:
    """Return a singleton DuckDB connection and register Parquet views.

    Views created:
    - `hyst` from `_HYST_GLOB`
    - `kpi`  from `_KPI_GLOB`
    - `abs`  from `_ABS_GLOB`

    Returns
    -------
    duckdb.DuckDBPyConnection
        Cached connection object.
    """
    con = _make_duckdb_connection()
    con.execute(f"CREATE OR REPLACE VIEW hyst AS SELECT * FROM read_parquet('{_HYST_GLOB}');")
    con.execute(f"CREATE OR REPLACE VIEW kpi  AS SELECT * FROM read_parquet('{_KPI_GLOB}');")
    con.execute(f"CREATE OR REPLACE VIEW abs  AS SELECT * FROM read_parquet('{_ABS_GLOB}');")
    return con


# ----------------------------
# Metadata queries (options/bounds)
# ----------------------------


def get_param_options() -> List[str]:
    """Return available parameter names for the BTVS dashboard."""
    con = _get_con()
    rows = con.execute("SELECT DISTINCT param FROM hyst ORDER BY param;").fetchall()
    return [r[0] for r in rows]


def get_day_bounds() -> Tuple[str, str]:
    """Return (min_day, max_day) bounds for the KPI mart as ISO date strings."""
    con = _get_con()
    mn, mx = con.execute("SELECT min(day), max(day) FROM kpi;").fetchone()
    return mn.isoformat(), mx.isoformat()


def get_energy_bounds(param: str) -> Tuple[int, int]:
    """Return (min_energy, max_energy) bounds available for a given parameter."""
    con = _get_con()
    row = con.execute(
        "SELECT min(tune_energy), max(tune_energy) FROM abs WHERE param = ?;",
        [param],
    ).fetchone()
    return int(row[0]), int(row[1])


# ----------------------------
# Loaders (no lru_cache here; DataService caches)
# ----------------------------


def load_hysteresis(param: str, day_start: str, day_end: str) -> pd.DataFrame:
    """Load hysteresis signature data for a parameter over a date range.

    Returns a per-day/per-tune view containing positive/negative components and diff.

    Parameters
    ----------
    param:
        Parameter name.
    day_start, day_end:
        Inclusive bounds as `YYYY-MM-DD`.

    Returns
    -------
    pandas.DataFrame
        Columns: day, tune_id, tune_energy, pos, neg, diff
    """
    con = _get_con()
    df = con.execute(
        """
        SELECT day, tune_id, tune_energy, pos, neg, diff
        FROM hyst
        WHERE param = ?
          AND day >= ?::DATE
          AND day <= ?::DATE
        ORDER BY day, tune_id
        """,
        [param, day_start, day_end],
    ).df()
    df["day"] = pd.to_datetime(df["day"])
    return df


def load_kpi(param: str, day_start: str, day_end: str) -> pd.DataFrame:
    """Load daily KPI data for a parameter over a date range.

    Parameters
    ----------
    param:
        Parameter name.
    day_start, day_end:
        Inclusive bounds as `YYYY-MM-DD`.

    Returns
    -------
    pandas.DataFrame
        Columns: day, diff_sum, diff_mean, diff_abs_mean, diff_rms, diff_max_abs, n_tunes
    """
    con = _get_con()
    df = con.execute(
        """
        SELECT day, diff_sum, diff_mean, diff_abs_mean, diff_rms, diff_max_abs, n_tunes
        FROM kpi
        WHERE param = ?
          AND day >= ?::DATE
          AND day <= ?::DATE
        ORDER BY day
        """,
        [param, day_start, day_end],
    ).df()
    df["day"] = pd.to_datetime(df["day"])
    return df


def load_abs(param: str, day_start: str, day_end: str, te_min: int, te_max: int) -> pd.DataFrame:
    """Load absolute-by-energy daily data for a parameter, filtered by tune energy.

    Parameters
    ----------
    param:
        Parameter name.
    day_start, day_end:
        Inclusive bounds as `YYYY-MM-DD`.
    te_min, te_max:
        Tune-energy bounds (inclusive).

    Returns
    -------
    pandas.DataFrame
        Columns: day, tune_energy, value_median, value_q05, value_q95
    """
    con = _get_con()
    df = con.execute(
        """
        SELECT day, tune_energy, value_median, value_q05, value_q95
        FROM abs
        WHERE param = ?
          AND day >= ?::DATE
          AND day <= ?::DATE
          AND tune_energy BETWEEN ? AND ?
        ORDER BY tune_energy, day
        """,
        [param, day_start, day_end, int(te_min), int(te_max)],
    ).df()
    df["day"] = pd.to_datetime(df["day"])
    return df


# ----------------------------
# Figure builder (mostly from your standalone app.py)
# ----------------------------


def _build_hysteresis_panel(hyst_df: pd.DataFrame):
    """Build traces for the hysteresis signature subplot.

    The panel compares:
    - baseline median per tune_energy (all days except the last day)
    - last day points (highlighted)

    Returns
    -------
    tuple[go.Scatter | None, go.Scatter | None, pandas.Timestamp | None]
        (baseline_trace, last_day_trace, last_day_timestamp)
    """
    if hyst_df.empty:
        return None, None, None

    last_day = hyst_df["day"].max()
    base = hyst_df[hyst_df["day"] < last_day]
    last = hyst_df[hyst_df["day"] == last_day]

    base_med = base.groupby("tune_energy", as_index=False)["diff"].median().rename(columns={"diff": "diff_base"})

    tr_base = go.Scatter(
        x=base_med["tune_energy"],
        y=base_med["diff_base"],
        mode="markers",
        marker=dict(size=5, opacity=0.35),
        name="baseline median",
        showlegend=False,
    )
    tr_last = go.Scatter(
        x=last["tune_energy"],
        y=last["diff"],
        mode="markers",
        marker=dict(size=7, color="red", opacity=0.9),
        name="last day",
        showlegend=False,
    )
    return tr_base, tr_last, last_day


def _build_kpi_panel(kpi_df: pd.DataFrame, last_day):
    """Build traces + shapes for the daily KPI subplot.

    - Always plots `diff_sum` as markers.
    - Optionally highlights last-day marker in red.
    - Computes a robust ±2σ band (MAD-based) from baseline days (excluding last day).

    Returns
    -------
    tuple[list[go.Scatter], list[dict]]
        (traces, shapes)
    """
    if kpi_df.empty:
        return [], []

    base = kpi_df
    if last_day is not None:
        base = kpi_df[kpi_df["day"] < last_day]
        if base.empty:
            base = kpi_df

    sigma = robust_sigma_mad(base["diff_sum"])
    band = 2.0 * sigma if np.isfinite(sigma) else None
    mu = base["diff_sum"].mean()

    traces = [
        go.Scatter(
            x=kpi_df["day"],
            y=kpi_df["diff_sum"],
            mode="markers",
            marker=dict(size=7),
            name="diff_sum",
            showlegend=False,
        )
    ]

    if last_day is not None:
        last_row = kpi_df[kpi_df["day"] == last_day]
        if not last_row.empty:
            traces.append(
                go.Scatter(
                    x=last_row["day"],
                    y=last_row["diff_sum"],
                    mode="markers",
                    marker=dict(size=10, color="red"),
                    name="last day",
                    showlegend=False,
                )
            )

    shapes = []
    x0 = kpi_df["day"].min() - pd.Timedelta(days=0.5)
    x1 = kpi_df["day"].max() + pd.Timedelta(days=0.5)

    if band is not None:
        shapes.append(
            dict(
                type="rect",
                x0=kpi_df["day"].min(),
                x1=kpi_df["day"].max(),
                y0=mu - band,
                y1=mu + band,
                fillcolor="rgba(0,0,0,0.06)",
                line=dict(width=0),
                layer="below",
            )
        )
        shapes.append(
            dict(type="line", x0=x0, x1=x1, y0=mu + band, y1=mu + band, line=dict(width=1, color="rgba(0,0,0,0.35)"))
        )
        shapes.append(
            dict(type="line", x0=x0, x1=x1, y0=mu - band, y1=mu - band, line=dict(width=1, color="rgba(0,0,0,0.35)"))
        )

    return traces, shapes


def _build_abs_panel(abs_df: pd.DataFrame, last_day):
    """Build traces for the absolute-by-energy subplot.

    Produces one line trace per tune_energy, and optionally highlights last-day points.
    """
    if abs_df.empty:
        return []

    traces = []
    for te, g in abs_df.groupby("tune_energy", sort=True):
        traces.append(
            go.Scatter(
                x=g["day"],
                y=g["value_median"],
                mode="lines",
                line=dict(width=1),
                opacity=0.7,
                name=str(te),
                showlegend=False,
            )
        )

    if last_day is not None:
        g_last = abs_df[abs_df["day"] == last_day]
        if not g_last.empty:
            traces.append(
                go.Scatter(
                    x=g_last["day"],
                    y=g_last["value_median"],
                    mode="markers",
                    marker=dict(size=9, color="red"),
                    name="last day",
                    showlegend=False,
                )
            )
    return traces


def _build_residual_hist_panel(hyst_df: pd.DataFrame, last_day):
    """Build histogram traces + shapes for last-day residuals.

    Residual definition:
    `residual = last_day.diff - baseline_median_per_tune_id`

    Returns
    -------
    tuple[list[go.Histogram], list[dict]]
        (traces, shapes)
    """
    if hyst_df.empty or last_day is None:
        return [], []

    base = hyst_df[hyst_df["day"] < last_day]
    last = hyst_df[hyst_df["day"] == last_day]
    if base.empty or last.empty:
        return [], []

    base_med = base.groupby("tune_id", as_index=False)["diff"].median().rename(columns={"diff": "diff_base"})
    m = last[["tune_id", "diff"]].merge(base_med, on="tune_id", how="inner")
    m["residual"] = pd.to_numeric(m["diff"], errors="coerce") - pd.to_numeric(m["diff_base"], errors="coerce")
    m = m.dropna(subset=["residual"])
    if m.empty:
        return [], []

    traces = [go.Histogram(x=m["residual"], nbinsx=30, showlegend=False, opacity=0.85)]
    counts, _ = np.histogram(m["residual"].to_numpy(), bins=30)
    ymax = float(counts.max()) if counts.size else 1.0
    shapes = [dict(type="line", x0=0, x1=0, y0=0, y1=ymax, line=dict(width=1, color="rgba(0,0,0,0.45)"))]
    return traces, shapes


def build_dashboard_figure(
    param: str,
    day_start: str,
    day_end: str,
    te_min: int,
    te_max: int,
    hyst_df: pd.DataFrame,
    kpi_df: pd.DataFrame,
    abs_df: pd.DataFrame,
    height: int | None = None,
) -> go.Figure:
    """Build the 2x2 BTVS dashboard figure.

    Subplots
    --------
    1) Hysteresis signature: baseline median vs last day (scatter, tune_energy axis)
    2) Daily KPI: diff_sum vs day with robust ±2σ band (markers + shaded band)
    3) Absolute value: daily median vs day for each tune_energy (many lines)
    4) Residual histogram: last day residuals vs baseline median per tune_id

    Parameters
    ----------
    param:
        Parameter name (used in subplot titles).
    day_start, day_end:
        Date bounds as strings (informational here; filtering is done by the loaders).
    te_min, te_max:
        Tune-energy bounds (informational here; filtering is done by the loader for `abs_df`).
    hyst_df, kpi_df, abs_df:
        Pre-loaded data frames (typically from DataService loaders).
    height:
        Optional explicit figure height in pixels. If None, page CSS controls height.

    Returns
    -------
    plotly.graph_objects.Figure
        Dashboard figure ready for display.
    """
    tr_base, tr_last, last_day = _build_hysteresis_panel(hyst_df)
    kpi_traces, kpi_shapes = _build_kpi_panel(kpi_df, last_day)
    abs_traces = _build_abs_panel(abs_df, last_day)
    hist_traces, hist_shapes = _build_residual_hist_panel(hyst_df, last_day)

    fig = make_subplots(
        rows=2,
        cols=2,
        subplot_titles=(
            f"{param}: Hysteresis signature (baseline vs last day)",
            f"{param}: Daily KPI (diff_sum) with ±2σ band",
            f"{param}: Absolute value (daily median) by tune_energy",
            f"{param}: Residual distribution (last day − baseline median)",
        ),
        horizontal_spacing=0.08,
        vertical_spacing=0.18,
    )

    fig.update_xaxes(title_standoff=6, automargin=True)
    fig.update_yaxes(title_standoff=6, automargin=True)
    fig.update_annotations(yshift=8)

    if tr_base is not None:
        fig.add_trace(tr_base, row=1, col=1)
    if tr_last is not None:
        fig.add_trace(tr_last, row=1, col=1)
    fig.update_xaxes(title_text="Tune Energy [MeV]", row=1, col=1)
    fig.update_yaxes(title_text="Hysteresis Delta", row=1, col=1)

    for t in kpi_traces:
        fig.add_trace(t, row=1, col=2)
    fig.update_xaxes(title_text="Date", row=1, col=2)
    fig.update_yaxes(title_text="Hysteresis Delta Sum", row=1, col=2)

    for t in abs_traces:
        fig.add_trace(t, row=2, col=1)
    fig.update_xaxes(title_text="Date", row=2, col=1)
    fig.update_yaxes(title_text="Value (daily median)", row=2, col=1)

    for t in hist_traces:
        fig.add_trace(t, row=2, col=2)
    fig.update_xaxes(title_text="Residuals", row=2, col=2)
    fig.update_yaxes(title_text="Count", row=2, col=2)

    # Tighten KPI x-range
    if not kpi_df.empty:
        kx0 = kpi_df["day"].min()
        kx1 = kpi_df["day"].max()
        kpad = pd.Timedelta(days=0.5)
        fig.update_xaxes(range=[(kx0 - kpad), (kx1 + kpad)], row=1, col=2)

    # Shapes to correct subplot axes
    shapes = []
    for s in kpi_shapes:
        s2 = dict(s)
        s2["xref"] = "x2"
        s2["yref"] = "y2"
        shapes.append(s2)
    for s in hist_shapes:
        s2 = dict(s)
        s2["xref"] = "x4"
        s2["yref"] = "y4"
        shapes.append(s2)

    layout_kwargs = dict(margin=dict(l=40, r=20, t=60, b=40), shapes=shapes, autosize=True)
    if height is not None:
        layout_kwargs["height"] = int(height)
    fig.update_layout(**layout_kwargs)
    fig.update_xaxes(showgrid=True, gridcolor="rgba(0,0,0,0.08)")
    fig.update_yaxes(showgrid=True, gridcolor="rgba(0,0,0,0.08)")
    return fig
