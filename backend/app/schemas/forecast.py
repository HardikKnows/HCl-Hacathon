"""
Response models for the demand-forecasting endpoints.

Field names are snake_case and every quantity is in UNITS (customer orders)
unless the name says otherwise (_pct, _ratio, wape, bias are fractions:
0.116 means 11.6%).
"""

from pydantic import BaseModel, Field


class HistoryPoint(BaseModel):
    """One historical day for the selected product/warehouse."""

    date: str
    orders: float = Field(description="Demand signal (customer orders, gaps filled by the loader)")
    units_sold: float
    is_stockout: bool = Field(description="Sales were capped by stock; orders > sales")
    estimated: bool = Field(description="Orders value was filled in, not recorded")


class ForecastPoint(BaseModel):
    """One future day."""

    date: str
    forecast: float = Field(description="Base forecast from the selected model")
    lower: float = Field(description="Lower edge of the 80% empirical band")
    upper: float = Field(description="Upper edge of the 80% empirical band")
    planning: float = Field(description="Surge-aware planning demand (equals forecast if no surge)")


class BacktestPoint(BaseModel):
    """One back-tested day: what the selected model predicted vs what happened."""

    date: str
    actual: float
    forecast: float
    fold: int


class ForecastSummary(BaseModel):
    """Headline numbers for the next 7 days."""

    forecast_7d: float
    forecast_7d_lower: float
    forecast_7d_upper: float
    planning_7d: float
    planning_7d_upper: float
    last_7d_actual: float
    prior_4wk_avg_7d: float = Field(description="Average weekly orders over the 4 weeks before last week")
    surge_ratio: float = Field(description="Last-7-day mean / prior-28-day mean")
    is_surging: bool
    stockout_days_28: int = Field(description="Stockout days in the last 28 days (history understates demand)")
    series_backtest_wape: float | None = Field(description="Selected model's backtest WAPE for this selection")


class ForecastResponse(BaseModel):
    """Response of GET /api/demand/forecast."""

    product_id: str
    warehouse_id: str = Field(description="A warehouse ID, or 'ALL' for the product total")
    as_of_date: str
    horizon_days: int
    model: str
    model_description: str
    summary: ForecastSummary
    history: list[HistoryPoint]
    forecast: list[ForecastPoint]
    backtest: list[BacktestPoint]
    methodology: list[str]
    limitations: list[str]


class ModelScore(BaseModel):
    """One row of the model-comparison table."""

    model: str
    description: str
    wape: float
    mae: float
    rmse: float
    bias: float
    wape_weekly: float = Field(description="WAPE of 7-day totals per series")
    selected: bool


class FoldScore(BaseModel):
    """One model's accuracy on one backtest week."""

    model: str
    fold: int
    origin: str
    wape: float
    bias: float


class EvaluationResponse(BaseModel):
    """Response of GET /api/demand/evaluation."""

    selected_model: str
    selection_reason: str
    backtest_origins: list[str]
    models: list[ModelScore]
    folds: list[FoldScore]
    day_of_week_index: dict[str, float]
    interval_quantiles: dict[str, list[float]]


class WeeklyRow(BaseModel):
    """7-day outlook for one product x warehouse (used by the overview table)."""

    product_id: str
    warehouse_id: str
    forecast_7d: float
    forecast_7d_lower: float
    forecast_7d_upper: float
    planning_7d: float
    last_7d_actual: float
    prior_4wk_avg_7d: float
    surge_ratio: float
    is_surging: bool
    stockout_days_28: int


class OverviewResponse(BaseModel):
    """Response of GET /api/demand/overview."""

    as_of_date: str
    horizon_days: int
    rows: list[WeeklyRow]
