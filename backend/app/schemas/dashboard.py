"""Response model for GET /api/dashboard/summary."""

from pydantic import BaseModel, Field


class Counts(BaseModel):
    products: int
    warehouses: int
    suppliers: int
    locations: int = Field(description="Product x warehouse combinations")
    products_at_risk: int = Field(description="Products with a high or critical location")
    risk_levels: dict[str, int]


class Cell(BaseModel):
    warehouse_id: str
    risk_level: str
    shortfall: float
    days_of_cover: float | None
    on_hand: float
    emerging_score: int


class ProductRow(BaseModel):
    product_id: str
    worst_risk: str
    shortfall: float
    emerging_score: int
    is_surging: bool
    cells: list[Cell]


class Driver(BaseModel):
    driver: str
    evidence: str
    sources: list[str]


class Option(BaseModel):
    title: str
    requires_approval: bool
    sources: list[str]


class Decision(BaseModel):
    product_id: str
    warehouse_id: str
    score: int
    days_of_cover: float | None
    shortfall: float
    deadline: str
    drivers: list[Driver]
    options: list[Option]


class WeekPoint(BaseModel):
    week_ending: str
    orders: float
    kind: str = Field(description="actual | forecast")
    planning: float | None = None


class Alert(BaseModel):
    severity: str
    page: str = Field(description="Dashboard page to open for details")
    title: str
    detail: str


class ForecastInfo(BaseModel):
    model: str
    wape: float
    wape_weekly: float
    surging_products: list[str]


class SupplierSummary(BaseModel):
    by_level: dict[str, list[str]]
    on_time_rate: float | None
    critical_alerts: int
    deteriorating: list[str]


class DashboardResponse(BaseModel):
    as_of_date: str
    horizon_start: str
    horizon_end: str
    counts: Counts
    status: str = Field(description="critical | at risk | watch | stable")
    status_reason: str
    forecast: ForecastInfo
    products: list[ProductRow]
    decision: Decision | None
    largest_shortfall: dict | None
    supplier_summary: SupplierSummary
    weekly_demand: list[WeekPoint]
    alerts: list[Alert]
    data_quality: dict[str, int]
