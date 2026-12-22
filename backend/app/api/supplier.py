"""
Supplier intelligence endpoints (Engine 3).

    GET /api/suppliers/risk
        Scorecard for every supplier, delayed-supplier alerts, and
        contradiction checks between the brief, documents and data.

    GET /api/suppliers/comparison?product_id=P101&quantity=50
        Alternative-supplier comparison for one product (price, lead time,
        reliability, availability, deadline feasibility) plus evidence-backed
        sourcing recommendations. quantity is optional; when given, total and
        premium costs are calculated.
"""

from fastapi import APIRouter, Query

from app.engines.supplier_risk.engine import compare_suppliers
from app.schemas.supplier import SupplierComparisonResponse, SupplierRiskResponse
from app.services.analysis_service import get_default_shortage, get_supplier_risk
from app.services.data_service import get_bundle

router = APIRouter(prefix="/suppliers", tags=["Supplier intelligence"])


@router.get("/risk", response_model=SupplierRiskResponse)
def supplier_risk() -> dict:
    """Supplier scorecard, alerts and contradiction checks."""
    return get_supplier_risk()


@router.get("/comparison", response_model=SupplierComparisonResponse)
def supplier_comparison(
    product_id: str = Query(..., description="Product ID, e.g. P101"),
    quantity: float | None = Query(None, ge=0, description="Units to source (optional)"),
) -> dict:
    """Compare suppliers for one product and recommend sourcing options."""
    return compare_suppliers(get_bundle(), product_id.upper(), quantity=quantity, shortage=get_default_shortage())
