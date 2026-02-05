"""
Dash page: BTVS pair drifts.

This page renders an interactive time-series view of drift metrics computed from the
BTVS left/right pair daily mart. Users can filter by tune energy and date range, and
control smoothing/normalization via rolling and baseline windows.

Data access is delegated to the DataService (see getters.get_data_service()) and the
plot construction is delegated to viz.btvs_pair_drifts.build_figure().
"""

from __future__ import annotations

import dash
import pandas as pd
from dash import Input, Output, callback, dcc, html

from cpt_ops_log_dashboard.services.getters import get_data_service
from cpt_ops_log_dashboard.viz.btvs_pair_drifts import build_figure

dash.register_page(__name__, path="/btvs-pair-drifts", name="BTVS Pair Drifts")


def sidebar_controls():
    """Build the sidebar UI controls for the BTVS pair drifts page.

    The controls are initialized from the DataService:
    - Tune energy dropdown values come from the available mart data.
    - Date range defaults to the full available bounds of the dataset.

    Returns
    -------
    dash.html.Div
        Sidebar panel containing tune-energy, date range, rolling window, and baseline window controls.
    """
    svc = get_data_service()
    tune_vals = svc.btvs_pair_drifts_tune_energy_options()
    dmin, dmax = svc.btvs_pair_drifts_bounds()

    return html.Div(
        className="sidebar-panel",
        children=[
            html.Div(
                className="ctrl",
                children=[
                    html.Label("Tune energy"),
                    dcc.Dropdown(
                        id="drift-tune-energy",
                        options=[{"label": str(v), "value": int(v)} for v in tune_vals],
                        value=int(tune_vals[0]) if tune_vals else None,
                        clearable=True,
                        placeholder="All",
                        persistence=True,
                        persistence_type="session",
                    ),
                ],
            ),
            html.Hr(className="sidebar-sep"),
            html.Div(
                className="ctrl",
                children=[
                    html.Label("Date range"),
                    html.Div(
                        className="date-range-inputs",
                        children=[
                            dcc.Input(
                                id="drift-date-start",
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
                                id="drift-date-end",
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
                ],
            ),
            html.Hr(className="sidebar-sep"),
            html.Div(
                className="ctrl",
                children=[
                    html.Label("Rolling window (days)"),
                    dcc.Slider(
                        id="drift-rolling-days",
                        min=1,
                        max=30,
                        step=1,
                        value=7,
                        marks=None,
                        tooltip={"placement": "bottom", "always_visible": False},
                        persistence=True,
                        persistence_type="session",
                    ),
                ],
            ),
            html.Div(
                className="ctrl",
                children=[
                    html.Label("Baseline window (days)"),
                    dcc.Slider(
                        id="drift-baseline-days",
                        min=14,
                        max=180,
                        step=1,
                        value=60,
                        marks=None,
                        tooltip={"placement": "bottom", "always_visible": False},
                        persistence=True,
                        persistence_type="session",
                    ),
                ],
            ),
        ],
    )


layout = html.Div(
    className="viz-only",
    children=[
        dcc.Loading(
            dcc.Graph(
                id="drift-fig",
                className="graph-primary",
                config={"displayModeBar": True, "responsive": True},
            ),
            type="default",
        )
    ],
)


def _parse_day(s: str | None) -> str | None:
    """Parse a user-entered date string into `YYYY-MM-DD`.

    Parameters
    ----------
    s:
        User-supplied text (expected format is `YYYY-MM-DD`, but other pandas-parseable
        formats are accepted).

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


@callback(
    Output("drift-fig", "figure"),
    Input("drift-date-start", "value"),
    Input("drift-date-end", "value"),
    Input("drift-tune-energy", "value"),
    Input("drift-rolling-days", "value"),
    Input("drift-baseline-days", "value"),
    prevent_initial_call=False,
)
def update_pair_drifts(start_text, end_text, tune_energy, rolling_days, baseline_days):
    """Update the drift figure based on sidebar inputs.

    Behavior:
    - Date inputs are parsed and clamped to the dataset bounds.
    - If the user swaps start/end, the range is corrected automatically.
    - Data is retrieved via the DataService, then rendered by `build_figure`.

    Parameters
    ----------
    start_text, end_text:
        User-entered date strings. Invalid values fall back to dataset min/max.
    tune_energy:
        Optional tune energy filter. If None, data is loaded unfiltered, while the
        figure may still use a default tune energy for labeling/plot conventions.
    rolling_days:
        Rolling window (days) used for smoothing/aggregation in the visualization.
    baseline_days:
        Baseline window (days) used for computing reference statistics in the visualization.

    Returns
    -------
    plotly.graph_objects.Figure
        The updated figure for display in the page graph component.
    """
    svc = get_data_service()

    dmin, dmax = svc.btvs_pair_drifts_bounds()
    lo = pd.to_datetime(dmin).strftime("%Y-%m-%d")
    hi = pd.to_datetime(dmax).strftime("%Y-%m-%d")

    day_start = _parse_day(start_text) or lo
    day_end = _parse_day(end_text) or hi

    day_start = min(max(day_start, lo), hi)
    day_end = min(max(day_end, lo), hi)

    if day_end < day_start:
        day_start, day_end = day_end, day_start

    daily = svc.btvs_pair_drifts_df(day_start=day_start, day_end=day_end, tune_energy=tune_energy)
    return build_figure(
        daily,
        tune_energy=int(tune_energy or 220),
        rolling_days=int(rolling_days or 7),
        baseline_days=int(baseline_days or 60),
        height=None,  # CSS drives height
    )
