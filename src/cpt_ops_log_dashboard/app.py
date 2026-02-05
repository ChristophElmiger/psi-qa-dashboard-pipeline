from __future__ import annotations

import importlib
from datetime import timedelta
from pathlib import Path
from typing import Any

import dash
import pandas as pd
from dash import Dash, Input, Output, dcc, html

from cpt_ops_log_dashboard.services import locator
from cpt_ops_log_dashboard.services.cache import init_cache
from cpt_ops_log_dashboard.services.data_access import DataService
from cpt_ops_log_dashboard.services.getters import get_data_service
from cpt_ops_log_dashboard.services.metadata import format_header_meta
from cpt_ops_log_dashboard.settings import Settings

"""
Dash application entrypoint and factory.

This module builds the Dash application layout, wires the shared `DataService`,
and defines the top-level callbacks used across all pages:

- Header title and meta line (pipeline timestamp, cache backend, last patient scan)
- Sidebar controls that change depending on the current page
- Warnings panel (recent, unaudited warnings refreshed periodically)
- A small clientside callback that stores viewport dimensions for responsive plots

Production entrypoint
---------------------
The module exposes a WSGI `server` object for gunicorn:

    gunicorn cpt_ops_log_dashboard.app:server

Local run
---------
Run the module directly to start a development server:

    python -m cpt_ops_log_dashboard.app --host 127.0.0.1 --port 8050 --debug
"""


# ----------------------------
# Small formatting helpers
# ----------------------------
def _fmt_num(x: Any) -> str:
    """Format a numeric or missing value for display.

    - `None` / NaN -> "-"
    - numbers -> compact `g` formatting
    - everything else -> `str(...)`
    """
    if x is None:
        return "-"
    try:
        if pd.isna(x):
            return "-"
    except Exception:
        pass
    if isinstance(x, (int, float)):
        return f"{x:g}"
    return str(x)


def _fmt_val_unit(v: Any, unit: Any) -> str:
    """Format a numeric value with its unit, if both are present."""
    v_str = _fmt_num(v)
    u = "" if unit is None else str(unit).strip()
    if not u or u == "-" or v_str == "-":
        return v_str
    return f"{v_str}{u}"


def _render_warnings(df: pd.DataFrame) -> html.Component:
    """Render warnings as compact two-row blocks.

    Expects warning columns (if available):
    - Date, Patient, Fraction, Treatment, Status, Parameter
    - Expected value, Measured value, Tolerance, Unit

    Returns an "empty state" message if the frame is empty.
    """
    if df is None or df.empty:
        return html.Div("No warnings found.", className="empty-state")

    blocks: list[html.Component] = []
    df = df.reset_index(drop=True)

    for i, row in df.iterrows():
        date = str(row.get("Date", "-"))
        patient = str(row.get("Patient", "-"))
        fraction = str(row.get("Fraction", "-"))
        treatment = str(row.get("Treatment", "-"))
        status = str(row.get("Status", "-"))
        param = str(row.get("Parameter", "-"))

        expected = row.get("Expected value", None)
        measured = row.get("Measured value", None)
        tolerance = row.get("Tolerance", None)
        unit = row.get("Unit", None)

        tbl = html.Table(
            [
                html.Tbody(
                    [
                        html.Tr(
                            [
                                html.Td(date),
                                html.Td("Parameter"),
                                html.Td("Expected"),
                                html.Td("Measured"),
                                html.Td("Tolerance"),
                                html.Td("Pt Information"),
                            ],
                            className="warning-row-top",
                        ),
                        html.Tr(
                            [
                                html.Td(status),
                                html.Td(param),
                                html.Td(_fmt_val_unit(expected, unit)),
                                html.Td(_fmt_val_unit(measured, unit)),
                                html.Td(_fmt_val_unit(tolerance, unit)),
                                html.Td(f"{patient}|{fraction}|{treatment}"),
                            ],
                            className="warning-row-bottom",
                        ),
                    ]
                )
            ],
            className="warning-two-row-table",
        )

        blocks.append(tbl)
        if i < len(df) - 1:
            blocks.append(html.Hr(className="warning-sep"))

    return html.Div(blocks, className="warnings-list")


# ----------------------------
# Page helpers
# ----------------------------
def _page_from_path(pathname: str | None) -> dict[str, Any] | None:
    """Resolve a URL pathname to a Dash page registry entry."""
    if not pathname:
        pathname = "/"
    for _, p in dash.page_registry.items():
        if p.get("path") == pathname:
            return p
    return None


def _page_title_from_path(pathname: str | None) -> str:
    """Return the page title for a pathname (falls back to 'Dashboard')."""
    page = _page_from_path(pathname)
    return str(page.get("name")) if page else "Dashboard"


def _controls_for_path(pathname: str | None) -> html.Component:
    """Return the sidebar controls component for the current page.

    Pages may define a `sidebar_controls` attribute (callable or component). If missing,
    an empty placeholder is returned.
    """
    page = _page_from_path(pathname)
    if not page:
        return html.Div("Select a page to see its settings.", className="sidebar-hint")

    module_name = page.get("module")
    if not module_name:
        return html.Div()

    try:
        mod = importlib.import_module(module_name)
        controls = getattr(mod, "sidebar_controls", None)
        if controls is None:
            return html.Div()
        return controls() if callable(controls) else controls
    except Exception:
        return html.Div()


# ----------------------------
# App factory
# ----------------------------
def create_app() -> Dash:
    """Create and configure the Dash application.

    This function is responsible for:
    - reading settings (env-based) via `Settings()`
    - initializing the cache and `DataService`
    - wiring the `DataService` into the locator (preferred) and server config (compat)
    - building the global app layout (header/nav/sidebar/warnings/page container)
    - registering top-level callbacks

    Returns
    -------
    dash.Dash
        Fully configured Dash app instance.
    """
    s = Settings()
    cache = init_cache(str(s.cache_backend), str(s.cache_dir), int(s.cache_ttl_sec))
    data = DataService(cache=cache, tz=s.tz, max_points=int(s.max_points))

    app = Dash(
        __name__,
        use_pages=True,
        pages_folder=str(Path(__file__).parent / "pages"),
        suppress_callback_exceptions=True,
        title="Gantry Dashboard",
        assets_folder=str(Path(__file__).parent / "assets"),
    )

    # Make DataService accessible to page callbacks
    locator.data_service = data
    app.server.config["GANTRY_DATA_SERVICE"] = data

    nav_links = [
        html.A(p["name"], href=p["path"]) for _, p in sorted(dash.page_registry.items(), key=lambda kv: kv[1]["path"])
    ]

    app.layout = html.Div(
        id="app-grid",
        children=[
            dcc.Location(id="url"),
            # Viewport store; keep low frequency to avoid redraw churn
            dcc.Store(id="ui-viewport", storage_type="memory"),
            dcc.Interval(id="viewport-tick", interval=60_000, n_intervals=0),
            # Header meta refresh (10 minutes)
            dcc.Interval(id="header-meta-tick", interval=600_000, n_intervals=0),
            html.Header(
                id="header",
                children=[
                    html.Div(
                        className="header-left",
                        children=[
                            html.Div(id="header-title"),
                            html.Div(
                                id="header-meta",
                                children=format_header_meta(tz=s.tz, cache_backend=str(s.cache_backend)),
                            ),
                        ],
                    ),
                    html.Nav(nav_links),
                ],
            ),
            html.Aside(
                id="sidebar",
                children=[
                    html.H3("Pages"),
                    html.Nav(nav_links),
                    html.Hr(className="sidebar-sep"),
                    html.Div(id="sidebar-controls", className="sidebar-controls"),
                ],
            ),
            html.Section(
                id="alerts",
                children=[
                    html.H3("Warnings"),
                    dcc.Interval(id="warnings-tick", interval=60_000, n_intervals=0),
                    html.Div(id="alerts-body"),
                ],
            ),
            html.Main(id="plot", children=dash.page_container),
        ],
    )

    # ----------------------------
    # Clientside: keep viewport store updated
    # ----------------------------
    app.clientside_callback(
        """
        function(n) {
          const w = window.innerWidth || document.documentElement.clientWidth || 0;
          const h = window.innerHeight || document.documentElement.clientHeight || 0;
          return {w: w, h: h};
        }
        """,
        Output("ui-viewport", "data"),
        Input("viewport-tick", "n_intervals"),
    )

    # ----------------------------
    # Callbacks
    # ----------------------------
    @app.callback(Output("header-title", "children"), Input("url", "pathname"))
    def _update_header_title(pathname: str | None) -> str:
        """Update the header title to match the active page."""
        return _page_title_from_path(pathname)

    @app.callback(Output("sidebar-controls", "children"), Input("url", "pathname"))
    def _update_sidebar_controls(pathname: str | None) -> html.Component:
        """Swap sidebar controls based on the active page."""
        return _controls_for_path(pathname)

    @app.callback(Output("header-meta", "children"), Input("header-meta-tick", "n_intervals"))
    def _update_header_meta(_: int) -> str:
        """Refresh the header meta line periodically (pipeline time + last patient scan)."""
        return format_header_meta(tz=s.tz, cache_backend=str(s.cache_backend))

    @app.callback(Output("alerts-body", "children"), Input("warnings-tick", "n_intervals"))
    def _update_warnings(_: int) -> html.Component:
        """Refresh the warnings panel (recent unaudited warnings over the last 14 days)."""
        svc = get_data_service()
        try:
            df = svc.warnings_latest(n=200)
        except Exception:
            return html.Div("Failed to load warnings.", className="empty-state")

        if df is None or df.empty:
            return html.Div("No warnings found.", className="empty-state")

        dff = df.copy()

        if "Status" not in dff.columns or "Date" not in dff.columns:
            return html.Div("No recent unaudited warnings.", className="empty-state")

        dff["__status"] = dff["Status"].astype(str).str.strip().str.lower()

        # System current date; compare at date granularity
        today = pd.Timestamp.now().date()
        cutoff_date = today - timedelta(days=14)

        dff["__date"] = pd.to_datetime(dff["Date"], errors="coerce").dt.date

        dff = dff[
            (dff["__status"] != "audited")
            & (dff["__date"].notna())
            & (dff["__date"] >= cutoff_date)
            & (dff["__date"] <= today)
        ].drop(columns=["__date", "__status"], errors="ignore")

        if dff.empty:
            return html.Div("No recent unaudited warnings.", className="empty-state")

        dff = dff.sort_values(by="Date", ascending=False)
        return _render_warnings(dff)

    return app


# ----------------------------
# Production WSGI entrypoint for gunicorn
# ----------------------------
_APP: Dash | None = None


def get_app() -> Dash:
    """Return a singleton Dash app instance (lazy-initialized)."""
    global _APP
    if _APP is None:
        _APP = create_app()
    return _APP


# gunicorn cpt_ops_log_dashboard.app:server
server = get_app().server


def main() -> None:
    """CLI entrypoint for local development."""
    import argparse

    p = argparse.ArgumentParser(prog="cpt-ops-log-dashboard")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8050)
    p.add_argument("--debug", action="store_true")
    args = p.parse_args()

    app = get_app()
    app.run(host=args.host, port=args.port, debug=args.debug)


if __name__ == "__main__":
    main()
