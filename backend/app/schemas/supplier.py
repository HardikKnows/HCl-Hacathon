"""
Response models for the supplier endpoints (Engine 3).

Rates are fractions (0.465 = 46.5%), delays and lead times are calendar days,
costs are INR. Fields that cannot be computed (e.g. no deliveries) are null.
"""

from pydantic import BaseModel, Field


class RiskItem(BaseModel):
    points: int
    reason: str
    source: str = Field(description="Document ID or data sheet the signal came from")


class SupplierDoc(BaseModel):
    doc_id: str
    type: str
    title: str
    effective_date: str
    status: str = Field(description="Current or Superseded")
    products: list[str]
    signals: list[str]
    text: str


class SupplierScore(BaseModel):
    supplier_id: str
    pos_total: int
    delivered_pos: int
    late_pos: int
    on_time_rate: float | None
    avg_delay_days: float | None
    avg_delay_when_late: float | None
    p90_delay_days: float | None = Field(description="1 in 10 deliveries is at least this late")
    max_delay_days: float | None
    unit_fill_rate: float | None
    full_fill_share: float | None
    avg_lead_days: float | None
    median_lead_days: float | None
    p10_lead_days: float | None
    p90_lead_days: float | None
    avg_promised_lead_days: float | None
    lead_overrun_days: float | None = Field(description="Actual minus promised lead time, on average")
    cost_index: float | None = Field(description="Unit cost / standard cost (1.25 = +25%)")
    open_pos: int
    open_units: int
    overdue_pos: int
    overdue_units: int
    unconfirmed_pos: int
    unconfirmed_units: int
    recent_on_time_rate: float | None
    recent_n: int
    prior_on_time_rate: float | None
    prior_n: int
    trend: str
    risk_points: int
    risk_level: str = Field(description="high | medium | low")
    risk_items: list[RiskItem]
    current_documents: list[SupplierDoc]
    superseded_documents: list[SupplierDoc]


class AffectedPO(BaseModel):
    po_id: str
    product_id: str
    warehouse_id: str
    units: int
    promised_date: str | None
    status: str


class SupplierAlert(BaseModel):
    supplier_id: str
    severity: str = Field(description="critical | warning | info")
    kind: str = Field(description="notice | outstanding_pos | trend")
    doc_id: str | None
    title: str
    detail: str
    affected_pos: list[AffectedPO]


class Contradiction(BaseModel):
    status: str = Field(description="contradiction | consistent")
    topic: str
    sources: list[str]
    detail: str


class SupplierRiskResponse(BaseModel):
    """Response of GET /api/suppliers/risk."""

    as_of_date: str
    fleet: dict[str, float | None]
    suppliers: list[SupplierScore]
    alerts: list[SupplierAlert]
    contradictions: list[Contradiction]
    assumptions: list[str]


class SupplierOption(BaseModel):
    supplier_id: str
    unit_cost: float | None
    standard_cost: float | None
    premium_pct: float | None
    total_cost: float | None
    premium_cost: float | None
    product_delivered_n: int
    product_on_time_rate: float | None
    product_avg_delay_days: float | None
    product_fill_rate: float | None
    small_sample: bool = Field(description="Fewer than 10 delivered POs for this product")
    supplier_on_time_rate: float | None
    supplier_median_lead_days: float | None
    supplier_p10_lead_days: float | None
    volume_share: float | None
    recent_volume_share: float | None
    pending_units: int
    pending_pos: list[str]
    availability: str = Field(description="normal | advisory | disrupted | emergency offer (unconfirmed)")
    earliest_arrival: str | None
    typical_arrival: str | None
    arrival_basis: str = Field(description="'estimate' (history) or 'stated range' (from a notice)")
    can_meet_deadline: str = Field(description="likely | unlikely | possible, not confirmed | no")
    supplier_risk_level: str | None
    notes: list[str]


class Evidence(BaseModel):
    kind: str = Field(description="fact | estimate | assumption")
    text: str


class Recommendation(BaseModel):
    priority: int
    title: str
    action: str
    evidence: list[Evidence]
    sources: list[str]
    requires_approval: bool = Field(description="Needs authorised human approval (DOC-017)")


class SupplierComparisonResponse(BaseModel):
    """Response of GET /api/suppliers/comparison."""

    product_id: str
    as_of_date: str
    order_date: str
    deadline: str
    quantity: float | None
    standard_cost: float | None
    suppliers: list[SupplierOption]
    recommendations: list[Recommendation]
    assumptions: list[str]
