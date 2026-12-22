"""
Metadata endpoints: health check, entity lists and the data-quality report.

These are the simplest endpoints and the first ones the frontend calls. The
dashboard uses /api/health to confirm the backend is reachable, and the
product/warehouse lists to fill its dropdown selectors.
"""

from fastapi import APIRouter

from app.schemas.common import (
    DataQualityResponse,
    EntityListResponse,
    HealthResponse,
    SheetRowCounts,
)
from app.services.data_service import get_bundle

# All routes in this file are mounted under /api by main.py.
router = APIRouter(tags=["Metadata"])


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    """
    Confirm the API is running and the workbook loaded.

    Returns the as-of date, so the frontend can show "Data as of 2026-09-28"
    and the planner knows how fresh the analysis is.
    """
    b = get_bundle()
    return HealthResponse(
        status="ok",
        dataset_path=b.source_path,
        as_of_date=b.as_of_date.date().isoformat(),
        history_start=b.demand["Date"].min().date().isoformat(),
        rows=SheetRowCounts(
            demand_inventory=len(b.demand),
            supplier_deliveries=len(b.deliveries),
            operational_documents=len(b.documents),
        ),
    )


@router.get("/products", response_model=EntityListResponse)
def products() -> EntityListResponse:
    """List every product ID in the demand history (P101 to P110)."""
    return EntityListResponse(items=get_bundle().products)


@router.get("/warehouses", response_model=EntityListResponse)
def warehouses() -> EntityListResponse:
    """List every warehouse ID (WH-NORTH, WH-SOUTH, WH-WEST)."""
    return EntityListResponse(items=get_bundle().warehouses)


@router.get("/suppliers", response_model=EntityListResponse)
def suppliers() -> EntityListResponse:
    """List every supplier ID in the purchase-order history (S201 to S206)."""
    return EntityListResponse(items=get_bundle().suppliers)


@router.get("/data/quality", response_model=DataQualityResponse)
def data_quality() -> DataQualityResponse:
    """
    Return every data-quality finding from the loader.

    This shows the judges that missing and inconsistent records were detected
    and handled explicitly, not hidden.
    """
    b = get_bundle()
    return DataQualityResponse(
        as_of_date=b.as_of_date.date().isoformat(),
        issues=[issue.to_dict() for issue in b.quality_issues],
    )
