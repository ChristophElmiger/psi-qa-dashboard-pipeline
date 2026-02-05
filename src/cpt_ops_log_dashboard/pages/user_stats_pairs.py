"""
Dash page: User Stats pair plots.

This page visualizes paired "user stats" metrics over time using two complementary views:
- a "parallelism" drift-style plot (top), with rolling and baseline windows
- a legacy paired-timeseries/quantile view (bottom)

Users pick a metric pair and date range in the sidebar. Data is loaded from the
dashboard DataService and rendered via `viz.user_stats_pairs` figure builders.
"""

from __future__ import annotations

import dash
import pandas as pd
from dash import Input, Output, State, callback, dcc, html

from cpt_ops_log_dashboard.services.getters import get_data_service
from cpt_ops_log_dashboard.viz.user_stats_pairs import (
    blank_figure,
    build_legacy_pair_figure,
    build_parallelism_figure,
)

dash.register_page(__name__, path="/user-stats-pairs", name="User Stats Pair Plots")


# ----------------------------
# UI helpers
# ----------------------------
def _clamp(v: int, lo: int, hi: int) -> int:
    """Clamp an integer into an inclusive [lo, hi] range."""
    return max(lo, min(hi, v))


def _compute_two_heights(vp: dict | None) -> tuple[int, int]:
    """Compute responsive heights for two stacked graphs.

    The page displays two vertically stacked figures. This helper allocates the
    available viewport height (from `ui-viewport`) between the top and bottom
    graphs while enforcing minimum sizes to keep both readable.

    Parameters
    ----------
    vp:
        Viewport dictionary (typically from a clientside store). Expected keys include
        `h` (height in px). If missing, a reasonable default is assumed.

    Returns
    -------
    tuple[int, int]
        (top_height_px, bottom_height_px)
    """
    vh = int((vp or {}).get("h", 900))
    usable = _clamp(vh - 280, 560, 980)
    top = max(300, int(usable * 0.55))
    bot = max(260, usable - top)
    return top, bot


def _short_metric(m: str) -> str:
    """Create a compact metric name for dropdown display.

    This applies conservative, readability-oriented abbreviations. It is only used
    for UI labels (values remain the original metric identifiers).

    Parameters
    ----------
    m:
        Full metric name.

    Returns
    -------
    str
        Abbreviated metric name suitable for UI display.
    """
    if not m:
        return ""
    # Conservative, readability-oriented abbreviations
    s = m
    s = s.replace("unweighted", "unw").replace("weighted", "w")
    s = s.replace("scanning_range", "scan_rng")
    s = s.replace("mean_unweighted", "mean_unw").replace("mean_weighted", "mean_w")
    s = s.replace("std_unweighted", "std_unw").replace("std_weighted", "std_w")
    s = s.replace("dose_dev_mu", "dose_dev")
    s = s.replace("mean_dev_mu", "mean_dev")
    s = s.replace("mean_dev_pct", "mean_dev_pct")
    s = s.replace("mean_dev_pct", "mean_dev_%")
    return s


def _pair_label(left: str, right: str) -> str:
    """Build a compact, user-facing label for a (left, right) metric pair."""
    return f"{_short_metric(left)} / {_short_metric(right)}"


def _parse_day(s: str | None) -> str | None:
    """Parse a user-entered date string into `YYYY-MM-DD`.

    Parameters
    ----------
    s:
        User-supplied text (expected `YYYY-MM-DD`, but other pandas-parseable formats are accepted).

    Returns
    -------
    str | None
        Normalized date string (`YYYY-MM-DD`) or None if parsing fails.
    """
    if not s:
        return None
    try:
        ts = pd.to_datetime(s, errors="coerce")
        if pd.isna(ts):
            return None
        return ts.strftime("%Y-%m-%d")
    except Exception:
        return None


# ----------------------------
# Sidebar controls
# ----------------------------
def sidebar_controls():
    """Build the sidebar UI for selecting a metric pair and time window.

    The metric pairs and available date bounds are sourced from the DataService.

    Returns
    -------
    dash.html.Div
        Sidebar panel containing pair dropdown, date range inputs, and rolling/baseline sliders.
    """
    svc = get_data_service()
    pairs = svc.user_stats_pairs_options()  # dict[key -> (left_metric, right_metric)]
    dmin, dmax = svc.user_stats_pairs_day_bounds()

    # Build clean, compact dropdown labels while keeping the original key as value
    pairs = svc.user_stats_pairs_options()  # returns the dict in the order you define it
    options = [{"label": _pair_label(left, right), "value": k} for k, (left, right) in pairs.items()]

    return html.Div(
        className="sidebar-panel",
        children=[
            html.Label("Pair"),
            dcc.Dropdown(
                id="usp-pair",
                options=options,
                value=options[0]["value"] if options else None,
                clearable=False,
                searchable=True,
                placeholder="Search pair…",
                optionHeight=36,
                persistence=True,
                persistence_type="session",
            ),
            html.Hr(className="sidebar-sep"),
            html.Label("Date range"),
            html.Div(
                className="date-range-inputs",
                children=[
                    dcc.Input(
                        id="usp-date-start",
                        className="text-input",
                        type="text",
                        placeholder="YYYY-MM-DD",
                        value=str(dmin) if dmin else "",
                        debounce=True,
                        persistence=True,
                        persistence_type="session",
                    ),
                    html.Span("→", className="date-range-arrow"),
                    dcc.Input(
                        id="usp-date-end",
                        className="text-input",
                        type="text",
                        placeholder="YYYY-MM-DD",
                        value=str(dmax) if dmax else "",
                        debounce=True,
                        persistence=True,
                        persistence_type="session",
                    ),
                ],
            ),
            html.Div("Format: YYYY-MM-DD", className="control-hint"),
            html.Hr(className="sidebar-sep"),
            html.Label("Rolling (days)"),
            dcc.Slider(
                id="usp-rolling",
                min=1,
                max=30,
                step=1,
                value=7,
                marks=None,
                tooltip={"placement": "bottom", "always_visible": False},
            ),
            html.Div(style={"height": "10px"}),
            html.Label("Baseline (days)"),
            dcc.Slider(
                id="usp-baseline",
                min=14,
                max=180,
                step=1,
                value=60,
                marks=None,
                tooltip={"placement": "bottom", "always_visible": False},
            ),
        ],
    )


# ----------------------------
# Page layout
# ----------------------------
layout = html.Div(
    className="viz-only",
    children=[
        dcc.Loading(
            type="default",
            children=[
                html.Div(style={"height": "12px"}),
                dcc.Graph(
                    id="usp-fig-legacy",
                    config={"displayModeBar": True, "responsive": True},
                ),
                dcc.Graph(
                    id="usp-fig-parallel",
                    config={"displayModeBar": True, "responsive": True},
                ),
            ],
        )
    ],
)


# ----------------------------
# Callback
# ----------------------------
@callback(
    Output("usp-fig-parallel", "figure"),
    Output("usp-fig-legacy", "figure"),
    Input("usp-pair", "value"),
    Input("usp-date-start", "value"),
    Input("usp-date-end", "value"),
    Input("usp-rolling", "value"),
    Input("usp-baseline", "value"),
    State("ui-viewport", "data"),  # viewport info for responsive figure heights
    prevent_initial_call=False,
)
def update_user_stats(pair_key, start_text, end_text, rolling_days, baseline_days, vp):
    """Update both figures (parallelism + legacy) based on the selected pair and date range.

    Behavior:
    - Date inputs are parsed and clamped to the dataset bounds.
    - Invalid/missing pair selections return a placeholder figure with guidance text.
    - Figure heights are computed from the viewport so the two graphs remain readable.

    Parameters
    ----------
    pair_key:
        Key identifying the selected metric pair (maps to (left_metric, right_metric)).
    start_text, end_text:
        User-entered date strings. Invalid values fall back to dataset min/max.
    rolling_days:
        Rolling window (days) used in the parallelism figure.
    baseline_days:
        Baseline window (days) used in the parallelism figure.
    vp:
        Viewport dict used to compute responsive figure heights.

    Returns
    -------
    tuple[plotly.graph_objects.Figure, plotly.graph_objects.Figure]
        (parallelism_figure, legacy_figure)
    """
    svc = get_data_service()
    dmin, dmax = svc.user_stats_pairs_day_bounds()
    lo = pd.to_datetime(dmin).strftime("%Y-%m-%d")
    hi = pd.to_datetime(dmax).strftime("%Y-%m-%d")

    start_date = _parse_day(start_text) or lo
    end_date = _parse_day(end_text) or hi

    start_date = min(max(start_date, lo), hi)
    end_date = min(max(end_date, lo), hi)

    if end_date < start_date:
        start_date, end_date = end_date, start_date

    if not pair_key:
        msg = "Select a pair and date range."
        return blank_figure(msg), blank_figure(msg, height=360)

    pair_map = svc.user_stats_pairs_options()
    if pair_key not in pair_map:
        msg = "Selected pair not available."
        return blank_figure(msg), blank_figure(msg, height=360)

    left_metric, right_metric = pair_map[pair_key]

    # Data
    df_pair = svc.user_stats_pair_daily_angle_df(
        day_start=start_date,
        day_end=end_date,
        left_metric=left_metric,
        right_metric=right_metric,
    )

    # Responsive heights
    h_top, h_bot = _compute_two_heights(vp)

    # Figures
    fig_parallel = build_parallelism_figure(
        df_pair,
        left_label=left_metric,
        right_label=right_metric,
        rolling_days=int(rolling_days or 7),
        baseline_days=int(baseline_days or 60),
        center_on="mean",
        show_zero_line=True,
        height=h_top,
    )

    fig_legacy = build_legacy_pair_figure(
        df_pair,
        left_label=left_metric,
        right_label=right_metric,
        q_lo=1.0,
        q_hi=99.0,
        pad_frac=0.08,
        symmetric=None,
        height=h_bot,
    )

    return fig_parallel, fig_legacy
