"""
Dash page: BTVS KPI & Hysteresis.

This is the main dashboard view. It lets the user:
- pick a BTVS parameter,
- choose a date range, and
- select a tune-energy window for the "absolute" panel.

The page loads three daily datasets via the DataService and renders a single combined
figure through `build_dashboard_figure()`:
- hysteresis (daily)
- KPI (daily)
- absolute vs tune energy (daily, filtered by energy window)
"""

from __future__ import annotations

import dash
import pandas as pd
from dash import Input, Output, State, callback, dcc, html

from cpt_ops_log_dashboard.services.getters import get_data_service
from cpt_ops_log_dashboard.viz.btvs_viz import build_dashboard_figure

dash.register_page(__name__, path="/", name="BTVS KPI & Hysteresis")


DEFAULT_ENERGY_WINDOW = (220, 230)


def _clamp_energy_window(emin: int, emax: int) -> list[int]:
    """Return the default tune-energy window clamped to the available bounds.

    The UI uses a preferred default window (220–230). Because each parameter can have
    different available energy bounds, the default must be clamped into [emin, emax].

    Parameters
    ----------
    emin, emax:
        Inclusive energy bounds available for the selected parameter.

    Returns
    -------
    list[int]
        Two-element list [lo, hi] suitable for a Dash RangeSlider value.
    """
    if emin > emax:
        emin, emax = emax, emin
    lo = max(int(emin), min(int(DEFAULT_ENERGY_WINDOW[0]), int(emax)))
    hi = min(int(emax), max(lo, min(int(DEFAULT_ENERGY_WINDOW[1]), int(emax))))
    return [lo, hi]


def sidebar_controls():
    """Build the sidebar UI controls for the BTVS KPI & Hysteresis page.

    Initializes:
    - Parameter dropdown from available mart data.
    - Date inputs from dataset day bounds.
    - Energy RangeSlider bounds from the default parameter (best-effort).

    Returns
    -------
    dash.html.Div
        Sidebar panel containing parameter selection, date range inputs, and energy window slider.
    """
    svc = get_data_service()
    params = svc.btvs_viz_param_options()
    dmin, dmax = svc.btvs_viz_day_bounds()

    default_param = params[0] if params else None

    # Energy bounds depend on param; we load defaults for initial render.
    try:
        emin, emax = svc.btvs_viz_energy_bounds(param=default_param) if default_param else (0, 0)
    except Exception:
        emin, emax = (0, 0)

    return html.Div(
        className="sidebar-panel",
        children=[
            html.Div(
                className="ctrl",
                children=[
                    html.Label("Parameter"),
                    dcc.Dropdown(
                        id="btvs-param",
                        options=[{"label": p, "value": p} for p in params],
                        value=default_param,
                        clearable=False,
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
                                id="btvs-date-start",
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
                                id="btvs-date-end",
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
                    html.Label("Tune energy window (absolute panel)"),
                    dcc.RangeSlider(
                        id="btvs-energy-window",
                        min=int(emin),
                        max=int(emax),
                        step=1,
                        value=_clamp_energy_window(int(emin), int(emax)),
                        marks=None,
                        tooltip={"placement": "bottom", "always_visible": False},
                        allowCross=False,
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
                id="btvs-fig",
                className="graph-primary",
                config={"displayModeBar": True, "responsive": True},
            ),
            type="default",
        )
    ],
)


@callback(
    Output("btvs-energy-window", "min"),
    Output("btvs-energy-window", "max"),
    Output("btvs-energy-window", "value"),
    Input("btvs-param", "value"),
    State("btvs-energy-window", "value"),
    prevent_initial_call=False,
)
def _sync_energy_bounds(param: str | None, current_window):
    """Synchronize energy slider bounds when the parameter changes.

    Each parameter can have different valid energy bounds. This callback updates the
    RangeSlider min/max accordingly while trying to preserve the user's current
    selection:

    - On first load, uses the preferred default window (220–230) clamped to bounds.
    - If the previous selection falls outside the new bounds, it is clamped.
    - If the selection becomes invalid after clamping, falls back to the default.

    Parameters
    ----------
    param:
        Selected parameter name.
    current_window:
        Current RangeSlider selection [lo, hi] (may be None/invalid).

    Returns
    -------
    tuple[int, int, list[int]]
        (emin, emax, [lo, hi]) for the RangeSlider.
    """
    svc = get_data_service()
    if not param:
        return 0, 0, [0, 0]

    emin, emax = svc.btvs_viz_energy_bounds(param=param)
    emin, emax = int(emin), int(emax)

    default_window = _clamp_energy_window(emin, emax)

    # If nothing selected yet, use default.
    if not current_window or len(current_window) != 2:
        return emin, emax, default_window

    try:
        lo, hi = sorted([int(current_window[0]), int(current_window[1])])
    except Exception:
        return emin, emax, default_window

    lo = max(emin, lo)
    hi = min(emax, hi)
    if lo > hi:
        return emin, emax, default_window

    return emin, emax, [lo, hi]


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


@callback(
    Output("btvs-fig", "figure"),
    Input("btvs-param", "value"),
    Input("btvs-date-start", "value"),
    Input("btvs-date-end", "value"),
    Input("btvs-energy-window", "value"),
    prevent_initial_call=False,
)
def update_btvs(param, start_text, end_text, energy_window):
    """Load BTVS datasets for the selected controls and render the combined figure.

    Steps:
    - Validate and clamp date range to available dataset bounds.
    - Normalize the energy window selection (ensure [min, max]).
    - Load three daily datasets via the DataService:
      - hysteresis
      - KPI
      - absolute (filtered by tune-energy window)
    - Render a single dashboard figure with `build_dashboard_figure()`.

    Parameters
    ----------
    param:
        Selected parameter name (required).
    start_text, end_text:
        User-entered date strings. Invalid values fall back to dataset min/max.
    energy_window:
        RangeSlider selection [te_min, te_max]. Invalid/missing values fall back to 0,0.

    Returns
    -------
    plotly.graph_objects.Figure
        The updated dashboard figure.
    """
    svc = get_data_service()

    if not param:
        return build_dashboard_figure("", "", "", 0, 0, pd.DataFrame(), pd.DataFrame(), pd.DataFrame())

    # Normalize / validate dates (text inputs)
    dmin, dmax = svc.btvs_viz_day_bounds()
    lo = pd.to_datetime(dmin).strftime("%Y-%m-%d")
    hi = pd.to_datetime(dmax).strftime("%Y-%m-%d")

    day_start = _parse_day(start_text) or lo
    day_end = _parse_day(end_text) or hi

    # Clamp to available data bounds
    day_start = min(max(day_start, lo), hi)
    day_end = min(max(day_end, lo), hi)

    if day_end < day_start:
        day_start, day_end = day_end, day_start

    te_min, te_max = (energy_window or [0, 0])[:2]
    te_min, te_max = int(te_min), int(te_max)
    if te_min > te_max:
        te_min, te_max = te_max, te_min

    hyst_df = svc.btvs_viz_hysteresis_df(param=param, day_start=day_start, day_end=day_end)
    kpi_df = svc.btvs_viz_kpi_df(param=param, day_start=day_start, day_end=day_end)
    abs_df = svc.btvs_viz_abs_df(param=param, day_start=day_start, day_end=day_end, te_min=te_min, te_max=te_max)

    return build_dashboard_figure(
        param,
        day_start,
        day_end,
        te_min,
        te_max,
        hyst_df,
        kpi_df,
        abs_df,
        height=None,  # CSS (vh/clamp) drives height; figure stays autosize
    )
