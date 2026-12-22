"""
Turn the cached ForecastResult into API-ready dicts for one selection.

WHY A SEPARATE MODULE
---------------------
engine.py computes; this module only selects, aggregates and formats. Keeping
them apart means the calculations can be unit-tested without the web layer,
and the API routers stay a few lines long.

AGGREGATION ("ALL" warehouses)
------------------------------
When the user picks a product without a warehouse, we ADD the three
warehouse series together (bottom-up aggregation). The 7-day band uses the
product-level backtest quantiles, which are narrower than adding the three
warehouse bands, because warehouse errors partly cancel out.
"""

from __future__ import annotations

import pandas as pd

from app.data.loader import DataBundle
from app.engines.forecasting.engine import SEP, ForecastResult
from app.engines.forecasting.metrics import wape
from app.engines.forecasting.models import MODEL_REGISTRY

ALL = "ALL"


def _validate(bundle: DataBundle, product_id: str, warehouse_id: str) -> None:
    """Raise ValueError (-> HTTP 400) for IDs that are not in the dataset."""
    if product_id not in bundle.products:
        raise ValueError(f"Unknown product_id '{product_id}'. Valid: {bundle.products}")
    if warehouse_id != ALL and warehouse_id not in bundle.warehouses:
        raise ValueError(f"Unknown warehouse_id '{warehouse_id}'. Valid: {bundle.warehouses + [ALL]}")


def _series_keys(bundle: DataBundle, product_id: str, warehouse_id: str) -> list[str]:
    """Series keys ("P101|WH-WEST") covered by the selection."""
    whs = bundle.warehouses if warehouse_id == ALL else [warehouse_id]
    return [f"{product_id}{SEP}{w}" for w in whs]


def _iso(ts) -> str:
    return pd.Timestamp(ts).date().isoformat()


def methodology_notes(result: ForecastResult) -> list[str]:
    """Plain-English description of how the forecast was produced (shown in the UI)."""
    q = result.interval_quantiles
    return [
        "Demand signal = customer orders, not units sold: on stockout days sales are "
        "capped by stock and would understate demand (DOC-010).",
        f"Five models were compared with a rolling-origin backtest over 4 past weeks "
        f"(cut-offs {', '.join(q['origins'])}); each model only saw data before its cut-off.",
        f"Selected model: {result.selected_model}. {result.selection_reason}",
        "Forecast = recent 14-day level x day-of-week factor (Fridays and Saturdays run "
        f"~{(result.dow_index[4] - 1):.0%} above an average day; Mondays "
        f"~{(1 - result.dow_index[0]):.0%} below).",
        f"The 80% band comes from the model's own backtest errors: weekly totals fell between "
        f"{q['weekly_series'][0]:+.0%} and {q['weekly_series'][1]:+.0%} of the forecast in 80% of cases.",
        "Planning demand: where a surge is detected (last 7 days >= 25% above the prior 28), "
        "the planning figure assumes the surge level persists for the next 7 days.",
    ]


def limitation_notes(summary: dict) -> list[str]:
    """Caveats that apply to every forecast, plus selection-specific ones."""
    notes = [
        "Only 90 days of history: no annual seasonality, holidays or long-term trend can be learned.",
        "No model can anticipate a surge before it starts; in the surge week of 22-28 Sep, all "
        "five models under-forecast P101 by about 38%.",
        "Whether a current surge continues is unknown: the planning figure is a scenario, not a prediction.",
        "Promotion_Flag is not used: all promotions fall on Sun/Mon/Tue, so their effect cannot "
        "be separated from the weekday pattern, and future promotion dates are not given.",
    ]
    if summary["stockout_days_28"] > 0:
        notes.append(
            f"This selection had {summary['stockout_days_28']} stockout day(s) in the last 28 days. "
            "Orders were still recorded, but customers who gave up without ordering cannot be seen."
        )
    return notes


def forecast_view(result: ForecastResult, bundle: DataBundle, product_id: str,
                  warehouse_id: str = ALL, history_days: int = 90) -> dict:
    """
    Build the full response for GET /api/demand/forecast.

    Args:
        product_id:   e.g. "P101".
        warehouse_id: e.g. "WH-WEST", or "ALL" for the product total.
        history_days: how many past days to return for the chart.
    """
    _validate(bundle, product_id, warehouse_id)
    keys = _series_keys(bundle, product_id, warehouse_id)
    is_all = warehouse_id == ALL

    # --- History (summed over warehouses when ALL) ------------------------
    d = bundle.demand
    selected_whs = [k.split(SEP)[1] for k in keys]  # one warehouse, or all three for ALL
    hist = d[(d["Product_ID"] == product_id) & (d["Warehouse_ID"].isin(selected_whs))]
    hist = hist[hist["Date"] > bundle.as_of_date - pd.Timedelta(days=history_days)]
    hist = hist.groupby("Date").agg(
        orders=("demand_qty", "sum"),
        units_sold=("Units_Sold", "sum"),
        # A combined day counts as stockout / estimated if ANY warehouse was.
        is_stockout=("is_stockout", "any"),
        estimated=("demand_source", lambda s: (s != "recorded").any()),
    ).reset_index()

    # --- Future daily forecast -------------------------------------------
    fut = result.daily[result.daily["series"].isin(keys)]
    fut = fut.groupby("date")[["forecast", "planning", "lower", "upper"]].sum().reset_index()

    # --- Backtest overlay for the chart ------------------------------------
    bt = result.backtest_selected[result.backtest_selected["series"].isin(keys)]
    bt = bt.groupby(["date", "fold"])[["actual", "forecast"]].sum().reset_index()

    # --- 7-day summary -----------------------------------------------------
    w = result.weekly[result.weekly["series"].isin(keys)]
    sums = w[["forecast_7d", "planning_7d", "last_7d_actual", "prior_4wk_avg_7d",
              "forecast_7d_lower", "forecast_7d_upper", "planning_7d_upper"]].sum()
    if is_all:
        lo_q, hi_q = result.interval_quantiles["weekly_product"]
        sums["forecast_7d_lower"] = sums["forecast_7d"] * (1 + lo_q)
        sums["forecast_7d_upper"] = sums["forecast_7d"] * (1 + hi_q)
        sums["planning_7d_upper"] = sums["planning_7d"] * (1 + hi_q)
    recent = w["recent_daily_avg"].sum()
    baseline = w["baseline_daily_avg"].sum()
    surge_ratio = float(recent / baseline) if baseline else 1.0
    summary = {
        **{k: round(float(v), 1) for k, v in sums.items()},
        "surge_ratio": round(surge_ratio, 3),
        "is_surging": bool(w["is_surging"].any()),
        "stockout_days_28": int(w["stockout_days_28"].sum()),
        "series_backtest_wape": round(wape(bt["actual"], bt["forecast"]), 4) if len(bt) else None,
    }

    return {
        "product_id": product_id,
        "warehouse_id": warehouse_id,
        "as_of_date": _iso(result.as_of),
        "horizon_days": result.horizon,
        "model": result.selected_model,
        "model_description": MODEL_REGISTRY[result.selected_model][1],
        "summary": summary,
        "history": [
            {"date": _iso(r.Date), "orders": float(r.orders), "units_sold": float(r.units_sold),
             "is_stockout": bool(r.is_stockout), "estimated": bool(r.estimated)}
            for r in hist.itertuples()
        ],
        "forecast": [
            {"date": _iso(r.date), "forecast": round(r.forecast, 1), "lower": round(r.lower, 1),
             "upper": round(r.upper, 1), "planning": round(r.planning, 1)}
            for r in fut.itertuples()
        ],
        "backtest": [
            {"date": _iso(r.date), "actual": float(r.actual), "forecast": round(r.forecast, 1),
             "fold": int(r.fold)}
            for r in bt.itertuples()
        ],
        "methodology": methodology_notes(result),
        "limitations": limitation_notes(summary),
    }


def evaluation_view(result: ForecastResult) -> dict:
    """Build the response for GET /api/demand/evaluation (model comparison)."""
    names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    cmp = result.comparison.sort_values("wape")
    return {
        "selected_model": result.selected_model,
        "selection_reason": result.selection_reason,
        "backtest_origins": result.interval_quantiles["origins"],
        "models": [
            {"model": m, "description": r["description"], "wape": round(r["wape"], 4),
             "mae": round(r["mae"], 2), "rmse": round(r["rmse"], 2), "bias": round(r["bias"], 4),
             "wape_weekly": round(r["wape_weekly"], 4), "selected": bool(r["selected"])}
            for m, r in cmp.iterrows()
        ],
        "folds": [
            {"model": r["model"], "fold": int(r["fold"]), "origin": r["origin"],
             "wape": round(r["wape"], 4), "bias": round(r["bias"], 4)}
            for _, r in result.by_fold.iterrows()
        ],
        "day_of_week_index": {names[k]: round(v, 3) for k, v in result.dow_index.items()},
        "interval_quantiles": {k: [round(x, 4) for x in v]
                               for k, v in result.interval_quantiles.items() if k != "origins"},
    }


def overview_view(result: ForecastResult) -> dict:
    """Build the response for GET /api/demand/overview (all 30 series)."""
    rows = []
    for _, r in result.weekly.sort_values(["Product_ID", "Warehouse_ID"]).iterrows():
        rows.append({
            "product_id": r["Product_ID"], "warehouse_id": r["Warehouse_ID"],
            **{k: round(float(r[k]), 1) for k in ["forecast_7d", "forecast_7d_lower",
                                                    "forecast_7d_upper", "planning_7d",
                                                    "last_7d_actual", "prior_4wk_avg_7d"]},
            "surge_ratio": round(float(r["surge_ratio"]), 3),
            "is_surging": bool(r["is_surging"]),
            "stockout_days_28": int(r["stockout_days_28"]),
        })
    return {"as_of_date": _iso(result.as_of), "horizon_days": result.horizon, "rows": rows}
