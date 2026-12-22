"""
Demand forecasting endpoints (Engine 1).

    GET /api/demand/forecast?product_id=P101&warehouse_id=WH-WEST
        History, 7-day forecast with band, backtest overlay, methodology.
        warehouse_id is optional; omit it (or pass ALL) for the product total.

    GET /api/demand/evaluation
        Model comparison table and per-week backtest scores.

    GET /api/demand/overview
        7-day outlook for all 30 product x warehouse series.

The routers stay thin: they read the cached engine result and hand it to a
view function. No calculation happens here.
"""

from fastapi import APIRouter, Query

from app.engines.forecasting.views import ALL, evaluation_view, forecast_view, overview_view
from app.schemas.forecast import EvaluationResponse, ForecastResponse, OverviewResponse
from app.services.analysis_service import get_forecast
from app.services.data_service import get_bundle

router = APIRouter(prefix="/demand", tags=["Demand forecasting"])


@router.get("/forecast", response_model=ForecastResponse)
def demand_forecast(
    product_id: str = Query(..., description="Product ID, e.g. P101"),
    warehouse_id: str = Query(ALL, description="Warehouse ID, or ALL for all warehouses"),
) -> dict:
    """7-day demand forecast for one product (optionally one warehouse)."""
    return forecast_view(get_forecast(), get_bundle(), product_id.upper(), warehouse_id.upper())


@router.get("/evaluation", response_model=EvaluationResponse)
def demand_evaluation() -> dict:
    """How every candidate model performed in the rolling-origin backtest."""
    return evaluation_view(get_forecast())


@router.get("/overview", response_model=OverviewResponse)
def demand_overview() -> dict:
    """7-day outlook (base, band, planning, surge flag) for every series."""
    return overview_view(get_forecast())
