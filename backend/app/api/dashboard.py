"""
Executive dashboard endpoint.

    GET /api/dashboard/summary
        One payload for the landing page: overall status, KPI counts, the
        product x warehouse risk matrix, the decision that is needed now,
        network demand trend, supplier summary and prioritised alerts.

Everything is read from the cached engine results (see dashboard_service), so
the dashboard always agrees with the detail pages.
"""

from fastapi import APIRouter

from app.schemas.dashboard import DashboardResponse
from app.services.analysis_service import get_dashboard

router = APIRouter(prefix="/dashboard", tags=["Dashboard"])


@router.get("/summary", response_model=DashboardResponse)
def dashboard_summary() -> dict:
    """Roll-up of all engines for the executive dashboard."""
    return get_dashboard()
