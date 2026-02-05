from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from cpt_shared import GOLD_MARTS

DEFAULT_MART = Path(GOLD_MARTS) / "btvs_lr_pairs_daily.parquet"
"""Default Parquet mart used by the BTVS Pair Drifts page.

This mart is expected to contain daily medians for left/right values per pair and tune energy.
"""


# -----------------------------
# Robust helpers
# -----------------------------
def robust_sigma_mad(x: pd.Series) -> float:
    """Return a robust scale estimate using MAD (median absolute deviation).

    The result is scaled by 1.4826 so that it matches the standard deviation for a
    normally distributed signal.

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


def time_roll_mean(s: pd.Series, days: int, min_periods: int = 3) -> pd.Series:
    """Compute a time-based rolling mean over a `days`-day window.

    Assumes `s` is indexed by a DatetimeIndex (or will be after the caller sets it).
    """
    return s.rolling(f"{int(days)}D", min_periods=min_periods).mean()


def add_baseline_centered_z(
    daily: pd.DataFrame,
    *,
    baseline_days: int = 60,
    rolling_days: int = 7,
) -> pd.DataFrame:
    """Add baseline-centered, robustly normalized drift features.

    This function is used by the pair-drifts visualization to transform raw daily deltas
    (ΔFMA and ΔDMAD) into baseline-centered values and robust z-scores.

    Steps
    -----
    1) Sort by day and select a baseline window starting at the first day:
       [start, start + baseline_days)
    2) Compute baseline means for ΔFMA and ΔDMAD (used for centering)
    3) Compute robust sigmas using MAD (used for normalization)
    4) Create centered signals (`dFMA_c`, `dDMAD_c`) and robust z-scores (`zFMA`, `zDMAD`)
    5) Compute rolling means of the z-scores over a time window (`rolling_days`)

    Parameters
    ----------
    daily:
        DataFrame expected to contain `day`, `dFMA`, and `dDMAD`.
    baseline_days:
        Number of days used to define the baseline window (starting at the first day).
    rolling_days:
        Time-based rolling mean window length in days.

    Returns
    -------
    pandas.DataFrame
        A copy of the input data with additional columns:
        `dFMA_c`, `dDMAD_c`, `zFMA`, `zDMAD`, `zDiff`, and their rolling variants.
    """
    if daily.empty:
        return daily.copy()

    g = daily.copy()
    g["day"] = pd.to_datetime(g["day"])
    g = g.sort_values("day")

    start = g["day"].min()
    base_end = start + pd.Timedelta(days=int(baseline_days))
    base = g[(g["day"] >= start) & (g["day"] < base_end)]

    mu_f = float(base["dFMA"].mean()) if base["dFMA"].notna().any() else 0.0
    mu_d = float(base["dDMAD"].mean()) if base["dDMAD"].notna().any() else 0.0

    sig_f = robust_sigma_mad(base["dFMA"])
    sig_d = robust_sigma_mad(base["dDMAD"])

    g["dFMA_c"] = g["dFMA"] - mu_f
    g["dDMAD_c"] = g["dDMAD"] - mu_d

    g["zFMA"] = g["dFMA_c"] / sig_f if np.isfinite(sig_f) and sig_f > 0 else g["dFMA_c"]
    g["zDMAD"] = g["dDMAD_c"] / sig_d if np.isfinite(sig_d) and sig_d > 0 else g["dDMAD_c"]
    g["zDiff"] = g["zFMA"] - g["zDMAD"]

    g = g.set_index("day")
    g["zFMA_roll"] = time_roll_mean(g["zFMA"], rolling_days)
    g["zDMAD_roll"] = time_roll_mean(g["zDMAD"], rolling_days)
    g["zDiff_roll"] = time_roll_mean(g["zDiff"], rolling_days)

    return g.reset_index()


def load_mart(mart_path: Path) -> pd.DataFrame:
    """Load the pair-drifts mart and apply basic typing.

    - `day` is converted to datetime
    - `tune_energy` is coerced to nullable Int64

    Parameters
    ----------
    mart_path:
        Path to the Parquet mart.

    Returns
    -------
    pandas.DataFrame
        Loaded mart with normalized dtypes.
    """
    df = pd.read_parquet(mart_path)
    df["day"] = pd.to_datetime(df["day"])
    df["tune_energy"] = pd.to_numeric(df["tune_energy"], errors="coerce").astype("Int64")
    return df


def mart_bounds(mart: pd.DataFrame) -> tuple[str, str]:
    """Return the available (min_day, max_day) bounds of a mart as ISO date strings."""
    if mart.empty:
        today = pd.Timestamp.today().date().isoformat()
        return today, today
    return mart["day"].min().date().isoformat(), mart["day"].max().date().isoformat()


def tune_energy_options(mart: pd.DataFrame) -> list[int]:
    """Return sorted unique tune-energy values available in the mart."""
    if mart.empty:
        return []
    return mart["tune_energy"].dropna().astype(int).sort_values().unique().tolist()


def mart_to_daily_wide(
    mart: pd.DataFrame,
    *,
    tune_energy: Optional[int],
    date_range: Optional[Tuple[str, str]],
) -> pd.DataFrame:
    """Convert the long mart format into a daily-wide table used by the UI.

    The input mart is expected to contain daily medians for multiple "pairs".
    This function filters the mart down to the pairs used by the visualization
    (`FMA1x` and `DMAD1`), pivots left/right medians into wide columns, and
    computes daily deltas:

    - `dFMA`  = FMA1xL - FMA1xR
    - `dDMAD` = DMAD1L - DMAD1R

    Parameters
    ----------
    mart:
        Long-form mart DataFrame.
    tune_energy:
        Optional tune-energy filter. If None, no tune-energy filtering is applied.
    date_range:
        Optional (start, end) date bounds as strings. Empty strings are ignored.

    Returns
    -------
    pandas.DataFrame
        Daily-wide DataFrame with columns:
        `day`, `FMA1xL`, `FMA1xR`, `DMAD1L`, `DMAD1R`, `n`, `dFMA`, `dDMAD`.
    """
    d = mart.copy()
    if tune_energy is not None:
        d = d[d["tune_energy"] == int(tune_energy)]

    if date_range is not None:
        start, end = date_range
        if start:
            d = d[d["day"] >= pd.to_datetime(start)]
        if end:
            d = d[d["day"] <= pd.to_datetime(end)]

    d = d[d["pair"].isin(["FMA1x", "DMAD1"])]

    piv_l = d.pivot_table(index="day", columns="pair", values="left_median", aggfunc="first")
    piv_r = d.pivot_table(index="day", columns="pair", values="right_median", aggfunc="first")
    piv_n = d.pivot_table(index="day", columns="pair", values="n", aggfunc="first")

    out = pd.DataFrame(index=sorted(d["day"].unique()))
    out.index.name = "day"

    out["FMA1xL"] = piv_l.get("FMA1x")
    out["FMA1xR"] = piv_r.get("FMA1x")
    out["DMAD1L"] = piv_l.get("DMAD1")
    out["DMAD1R"] = piv_r.get("DMAD1")

    out["n"] = piv_n.get("FMA1x")
    if "DMAD1" in piv_n.columns:
        out["n"] = out["n"].fillna(piv_n.get("DMAD1"))

    out = out.reset_index()
    out["dFMA"] = out["FMA1xL"] - out["FMA1xR"]
    out["dDMAD"] = out["DMAD1L"] - out["DMAD1R"]
    return out.sort_values("day")


# -----------------------------
# Figure builder (from prototype)
# -----------------------------
def build_figure(
    daily: pd.DataFrame,
    *,
    tune_energy: Optional[int],
    rolling_days: int,
    baseline_days: int,
    height: int | None = None,
) -> go.Figure:
    """Build the Plotly figure for the BTVS Pair Drifts page.

    The figure has three stacked panels:
    1) FMA1x left/right daily medians
    2) DMAD1 left/right daily medians
    3) Baseline-centered robust z-score deltas (rolling mean)

    Parameters
    ----------
    daily:
        Daily-wide DataFrame (typically from `mart_to_daily_wide`).
    tune_energy:
        Tune-energy value used for filtering/annotation (optional).
    rolling_days:
        Rolling window length in days used for z-score smoothing.
    baseline_days:
        Baseline window length in days used for centering/normalization.
    height:
        Optional explicit figure height in pixels. If None, the page CSS controls height.

    Returns
    -------
    plotly.graph_objects.Figure
        Configured figure ready to be displayed in Dash.
    """
    title = f"BTVS drift: FMA1x vs DMAD1 (rolling {rolling_days}D, baseline {baseline_days}D)"
    if tune_energy is not None:
        title += f" — tune_energy={tune_energy}"

    g = add_baseline_centered_z(daily, baseline_days=baseline_days, rolling_days=rolling_days)

    fig = make_subplots(
        rows=3,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.08,
        row_heights=[0.36, 0.36, 0.28],
    )

    fig.add_trace(
        go.Scatter(x=daily["day"], y=daily["FMA1xL"], mode="lines", name="FMA1xL (daily median)"),
        row=1,
        col=1,
    )
    fig.add_trace(
        go.Scatter(x=daily["day"], y=daily["FMA1xR"], mode="lines", name="FMA1xR (daily median)"),
        row=1,
        col=1,
    )
    fig.update_yaxes(title_text="FMA1x", row=1, col=1)

    fig.add_trace(
        go.Scatter(x=daily["day"], y=daily["DMAD1L"], mode="lines", name="DMAD1L (daily median)"),
        row=2,
        col=1,
    )
    fig.add_trace(
        go.Scatter(x=daily["day"], y=daily["DMAD1R"], mode="lines", name="DMAD1R (daily median)"),
        row=2,
        col=1,
    )
    fig.update_yaxes(title_text="DMAD1", row=2, col=1)

    fig.add_trace(
        go.Scatter(x=g["day"], y=g["zFMA_roll"], mode="lines", name="ΔFMA z-score (rolling)"),
        row=3,
        col=1,
    )
    fig.add_trace(
        go.Scatter(x=g["day"], y=g["zDMAD_roll"], mode="lines", name="ΔDMAD z-score (rolling)"),
        row=3,
        col=1,
    )
    fig.add_hline(y=0, line_width=1, row=3, col=1)
    fig.update_yaxes(title_text="Normalized<br>delta", row=3, col=1)

    # NOTE: layout_kwargs is defined twice in the current code; the second definition wins.
    layout_kwargs = dict(
        title=dict(text=title, x=0.01, xanchor="left"),
        margin=dict(l=60, r=30, t=90, b=50),
        hovermode="x unified",
        autosize=True,
    )
    if height is not None:
        layout_kwargs["height"] = int(height)

    fig.update_layout(**layout_kwargs)
    h = int(height) if height is not None else 900

    if h < 620:
        fig.update_layout(
            legend=dict(
                orientation="v",
                x=0.01,
                xanchor="left",
                y=0.99,
                yanchor="top",
                bgcolor="rgba(255,255,255,0.6)",
            )
        )
    else:
        fig.update_layout(
            legend=dict(
                orientation="h",
                yanchor="bottom",
                y=1.02,
                xanchor="left",
                x=0,
            )
        )

    fig.update_xaxes(title_standoff=6, automargin=True)
    fig.update_yaxes(title_standoff=6, row=3, col=1, automargin=True)
    fig.update_xaxes(title_text="Day", row=3, col=1)
    return fig
