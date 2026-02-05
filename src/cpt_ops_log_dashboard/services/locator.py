# services/locator.py
from __future__ import annotations

from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from .data_access import DataService

#: Process-wide service locator for the dashboard.
#:
#: The dashboard is typically configured once at startup (e.g. in `create_app()`),
#: where the application constructs a `DataService` and assigns it here:
#:
#:     from cpt_ops_log_dashboard.services import locator
#:     locator.data_service = DataService(...)
#:
#: Runtime callback code can then retrieve the service via `get_data_service()`
#: without needing to thread an instance through every module.
#:
#: Notes
#: -----
#: - This is intentionally minimal (one global variable). Treat it as read-only
#:   after initialization.
#: - Type checking uses a forward reference to avoid import cycles at runtime.
data_service: Optional["DataService"] = None
