"""
Request and response models for the shortage endpoints (Engine 2).

All quantities are in units. Dates are ISO strings (YYYY-MM-DD).
"available" values may be NEGATIVE: a negative number is unmet demand.
"""

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Request
# ---------------------------------------------------------------------------

class CommitmentIn(BaseModel):
    """A customer commitment entered by the planner (not in the dataset)."""

    product_id: str = Field(examples=["P101"])
    warehouse_id: str = Field(examples=["WH-WEST"])
    quantity: float = Field(ge=0, description="Units promised to the customer, IN ADDITION to forecast demand")
    due_date: str | None = Field(None, description="Within the horizon; defaults to its last day")
    label: str | None = None


class ShortageRequest(BaseModel):
    """Body of POST /api/shortages/simulate."""

    demand_basis: str = Field("planning", description="'planning' (stress case, default) or 'base'")
    commitments: list[CommitmentIn] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Response building blocks
# ---------------------------------------------------------------------------

class ScenarioDay(BaseModel):
    date: str
    receipts: float
    demand: float
    commitments: float
    available: float = Field(description="Projected end-of-day stock; negative = unmet demand")


class ScenarioProjection(BaseModel):
    supply_total: float = Field(description="Receipts counted in this scenario")
    end_stock: float
    min_stock: float
    shortfall: float = Field(description="max(0, -min_stock)")
    stockout_date: str | None
    daily: list[ScenarioDay]


class Scenarios(BaseModel):
    confirmed: ScenarioProjection
    expected: ScenarioProjection
    best_case: ScenarioProjection


class DemandInfo(BaseModel):
    basis: str
    base_7d: float
    base_7d_lower: float
    base_7d_upper: float
    planning_7d: float
    planning_7d_upper: float
    used_7d: float = Field(description="Demand used in the projections (per basis)")
    used_7d_upper: float
    is_surging: bool
    surge_ratio: float


class CommitmentOut(BaseModel):
    product_id: str
    warehouse_id: str
    quantity: float
    due_date: str
    label: str


class PurchaseOrderOut(BaseModel):
    po_id: str
    supplier_id: str
    status: str
    promised_date: str | None
    ordered_units: int
    category: str = Field(description="expected | overdue | unconfirmed | notice_affected | beyond_horizon")
    reason: str
    notice_doc: str | None
    in_expected: bool
    expected_arrival: str | None
    expected_qty: int
    in_best_case: bool
    best_arrival: str | None
    best_qty: int


class Receipts(BaseModel):
    expected_7d: float
    best_case_7d: float
    uncertain_7d: float = Field(description="Best case minus expected: supply that may not come")
    purchase_orders: list[PurchaseOrderOut]


class Driver(BaseModel):
    driver: str
    points: int
    sources: list[str]
    evidence: str


class SeriesShortage(BaseModel):
    product_id: str
    warehouse_id: str
    on_hand: float = Field(description="Physical stock at end of as-of date (CONFIRMED)")
    demand: DemandInfo
    commitments_7d: float
    commitments: list[CommitmentOut]
    safety_stock: int
    safety_stock_sigma: float | None
    receipts: Receipts
    scenarios: Scenarios
    projected_available: float = Field(description="EXPECTED-scenario stock at horizon end")
    projected_shortfall: float = Field(description="EXPECTED-scenario shortfall")
    days_of_cover: float | None
    risk_level: str = Field(description="critical | high | medium | low")
    risk_reasons: list[str]
    emerging_score: int
    emerging_drivers: list[Driver]
    stockout_days_28: int


class RankingRow(BaseModel):
    product_id: str
    warehouse_id: str
    shortfall: float
    best_case_shortfall: float
    risk_level: str
    days_of_cover: float | None
    emerging_score: int
    drivers: list[str]


class ProductRanking(BaseModel):
    product_id: str
    shortfall: float
    best_case_shortfall: float
    locations: list[str]
    emerging_score: int
    top_location: str | None
    min_cover: float | None
    worst_risk: str


class Rankings(BaseModel):
    absolute_series: list[RankingRow]
    absolute_products: list[ProductRanking]
    emerging_series: list[RankingRow]
    emerging_products: list[ProductRanking]


class TransferCheck(BaseModel):
    check: str
    passed: bool
    detail: str


class PolicyNote(BaseModel):
    doc: str
    note: str


class TransferRecommendation(BaseModel):
    product_id: str
    from_warehouse: str | None
    to_warehouse: str
    quantity: int
    status: str = Field(description="recommended | partial | not_feasible | no_source")
    need: int
    summary: str
    checks: list[TransferCheck]
    policy_notes: list[PolicyNote]
    dispatch_date: str | None = None
    arrival_date: str | None = None
    source_on_hand: float | None = None
    source_remaining_on_hand: float | None = None
    source_end_after_stress: float | None = None
    source_safety_stock: float | None = None
    destination_end_before: float | None = None
    destination_end_after: float | None = None
    destination_safety_stock: float | None = None
    unmet_before_arrival: float | None = None


class DelayNoticeOut(BaseModel):
    doc_id: str
    title: str
    effective_date: str
    suppliers: list[str]
    products: list[str]
    delay_min_days: int | None
    delay_max_days: int | None
    provisional: bool
    related_docs: list[str]
    text: str


class ShortageResponse(BaseModel):
    """Response of GET /api/shortages and POST /api/shortages/simulate."""

    as_of_date: str
    horizon_start: str
    horizon_end: str
    demand_basis: str
    commitments: list[CommitmentOut]
    series: list[SeriesShortage]
    rankings: Rankings
    transfers: list[TransferRecommendation]
    delay_notices: list[DelayNoticeOut]
    assumptions: list[str]
    data_warnings: list[str]


class DemoScenario(BaseModel):
    id: str
    label: str
    note: str
    commitments: list[CommitmentIn]


class DemoScenariosResponse(BaseModel):
    scenarios: list[DemoScenario]
