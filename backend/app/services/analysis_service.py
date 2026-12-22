"""
Cached results of the analytical engines.

Each engine is run once on the cached dataset and its result is kept in
memory (same lazy-singleton pattern as data_service). The forecasting run
takes under a second, but the dashboard calls it from several pages, and every
page must show the same numbers, so we compute once and share.

``reset_all()`` clears every cache. POST /api/analysis/run calls it to reload
the workbook and recompute everything.
"""

from functools import lru_cache

from app.engines.document_intelligence.retriever import DocumentRetriever
from app.engines.forecasting.engine import ForecastResult, run_forecasting
from app.engines.shortage.engine import run_shortage
from app.engines.supplier_risk.engine import run_supplier_risk
from app.services.data_service import get_bundle, reload_bundle


@lru_cache(maxsize=1)
def get_forecast() -> ForecastResult:
    """Forecasting engine output (backtest, selected model, 7-day forecasts)."""
    return run_forecasting(get_bundle())


@lru_cache(maxsize=1)
def get_default_shortage() -> dict:
    """
    Shortage engine output with planning demand and NO customer commitments.
    Commitment scenarios are computed per request (POST /api/shortages/simulate).
    """
    return run_shortage(get_bundle(), get_forecast(), commitments=None, demand_basis="planning")


@lru_cache(maxsize=1)
def get_supplier_risk() -> dict:
    """Supplier scorecard, alerts and contradiction checks (Engine 3)."""
    return run_supplier_risk(get_bundle())


@lru_cache(maxsize=1)
def get_retriever() -> DocumentRetriever:
    """TF-IDF index over the operational documents (Engine 4), built once."""
    return DocumentRetriever(get_bundle().documents)


@lru_cache(maxsize=1)
def get_dashboard() -> dict:
    """Executive dashboard roll-up of all engines (no new calculations)."""
    from app.services.dashboard_service import build_dashboard  # local import avoids a cycle
    return build_dashboard(get_bundle(), get_forecast(), get_default_shortage(), get_supplier_risk())


def reset_all() -> None:
    """Reload the workbook and drop every cached engine result."""
    reload_bundle()
    get_forecast.cache_clear()
    get_default_shortage.cache_clear()
    get_supplier_risk.cache_clear()
    get_retriever.cache_clear()
    get_dashboard.cache_clear()
