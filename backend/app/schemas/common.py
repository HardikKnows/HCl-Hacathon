"""
Pydantic response models shared across the API.

WHY PYDANTIC MODELS
-------------------
FastAPI uses these classes to (1) validate what the backend sends, (2)
convert it to JSON, and (3) generate the interactive API documentation at
http://localhost:8000/docs. If an engine accidentally returns a wrong type,
FastAPI raises an error instead of sending malformed data to the frontend.
"""

from pydantic import BaseModel, Field


class SheetRowCounts(BaseModel):
    """Number of rows loaded from each workbook sheet."""

    demand_inventory: int
    supplier_deliveries: int
    operational_documents: int


class HealthResponse(BaseModel):
    """Response of GET /api/health: shows the server is up and the data loaded."""

    status: str = Field(description="'ok' when the dataset loaded successfully")
    dataset_path: str
    as_of_date: str = Field(description="Last date in the demand history, treated as 'today'")
    history_start: str
    rows: SheetRowCounts


class EntityListResponse(BaseModel):
    """A simple list of IDs (products, warehouses or suppliers)."""

    items: list[str]


class DataQualityIssueOut(BaseModel):
    """One data-quality finding (mirrors loader.DataQualityIssue)."""

    sheet: str
    check: str
    severity: str = Field(description="info | warning | critical")
    count: int
    detail: str
    action: str = Field(description="What the system did about it")
    examples: list[dict] = Field(default_factory=list)


class DataQualityResponse(BaseModel):
    """Response of GET /api/data/quality."""

    as_of_date: str
    issues: list[DataQualityIssueOut]
