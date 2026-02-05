from __future__ import annotations

import dash
from flask import current_app

from .locator import data_service as _data_service


def get_data_service():
    """Return the active `DataService` instance for the dashboard.

    The dashboard uses a single shared `DataService` to load marts and small metadata.
    During the transition to the service locator pattern, this function supports
    multiple resolution strategies (in priority order):

    1) **Service locator** (`services.locator.data_service`):
       Fast-path and preferred approach.

    2) **Dash app server config** (`dash.get_app().server.config["GANTRY_DATA_SERVICE"]`):
       Backwards-compatible path for older wiring.

    3) **Flask `current_app` config** (`current_app.config["GANTRY_DATA_SERVICE"]`):
       Useful when called within a Flask request context (e.g. callbacks), even if
       the Dash app object is not directly available.

    Returns
    -------
    DataService
        The configured data service instance.

    Raises
    ------
    RuntimeError
        If no `DataService` can be found via any strategy. This typically means the
        application factory did not initialize the service and/or did not register it
        in the locator/config.
    """
    # 1) Prefer the locator (fast path)
    if _data_service is not None:
        return _data_service

    # 2) Fallback: Dash app config
    # Keep this for compatibility during migration.
    try:
        app = dash.get_app()
        svc = app.server.config.get("GANTRY_DATA_SERVICE")
        if svc is not None:
            return svc
    except Exception:
        pass

    # 3) Fallback: Flask current_app config (when called within request context)
    try:
        svc = current_app.config.get("GANTRY_DATA_SERVICE")  # type: ignore[attr-defined]
        if svc is not None:
            return svc
    except Exception:
        pass

    raise RuntimeError(
        "DataService not initialized. Ensure create_app() constructs DataService and sets services.locator.data_service "
        "(and optionally server.config['GANTRY_DATA_SERVICE'])."
    )
