"""
Demand forecasting engine (Engine 1): orchestrates models, backtest,
model selection, uncertainty bands and surge detection.

INPUT
-----
``DataBundle.demand`` from the loader. The column used is ``demand_qty``
(customer orders, with gaps filled and labelled by the loader).

OUTPUT
------
A ``ForecastResult`` holding, for every product x warehouse series:
  * a 7-day daily forecast with an 80% uncertainty band,
  * a 7-day total ("how much will be ordered next week"),
  * a PLANNING figure that also covers an ongoing surge,
  * surge diagnostics,
plus the full model-comparison tables from the backtest.

HOW OTHER ENGINES USE IT
------------------------
The shortage engine (Engine 2) reads ``ForecastResult.weekly`` to compare
expected demand with available stock. The API layer reads everything else
for the Demand Forecasting page.

THE FOUR DECISIONS THIS ENGINE MAKES (and why)
----------------------------------------------
1. MODEL SELECTION. Lowest daily WAPE over a 4-week rolling-origin backtest,
   with a parsimony rule: the ML model must beat the best simple baseline by at
   least 1 WAPE point to be chosen, because it is harder to explain and
   maintain. On the supplied data the day-of-week moving average wins outright
   (11.6% vs 11.8% for gradient boosting).

2. UNCERTAINTY BAND. Not a theoretical formula: the band is taken from the
   chosen model's own backtest errors. If in back-testing actual weekly demand
   was between -12% and +9% of the forecast in 80% of cases, the band for next
   week is forecast x (1 - 0.12) to forecast x (1 + 0.09). This is called an
   "empirical prediction interval".

3. SURGE DETECTION. A series is "surging" when its last-7-day mean is at least
   25% above the mean of the 28 days before (config.SURGE_RATIO_THRESHOLD).

4. PLANNING DEMAND. The backtest proved every model under-forecasts the first
   week of a surge (P101: 759 actual vs ~470 forecast). Our 14-day model
   would still half-average the pre-surge level. So for surging series only,
   the planning figure uses the last 7 days' level x the weekday pattern
   ("the surge persists for another week"). It is labelled as a scenario, and
   the base forecast is always shown next to it.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from app.core import config
from app.data.loader import DataBundle
from app.engines.forecasting.backtest import backtest_origins, run_backtest, summarize_backtest
from app.engines.forecasting.models import (
    MODEL_REGISTRY,
    day_of_week_index,
    dow_moving_average,
)

# Models that count as "machine learning" for the parsimony rule.
ML_MODELS = {"gradient_boosting"}
# How much better (in WAPE, absolute) an ML model must be to be preferred.
PARSIMONY_MARGIN = 0.01
# Quantiles for the empirical 80% uncertainty band.
LOWER_Q, UPPER_Q = 0.10, 0.90
# Separator used to build a single series key such as "P101|WH-NORTH".
SEP = "|"


@dataclass
class ForecastResult:
    """Everything the forecasting engine produces (cached by the service layer)."""

    as_of: pd.Timestamp
    horizon: int
    selected_model: str
    selection_reason: str
    comparison: pd.DataFrame        # one row per model: daily + weekly metrics
    by_fold: pd.DataFrame           # one row per model x fold
    backtest_selected: pd.DataFrame # selected model's backtest rows (for charts)
    daily: pd.DataFrame             # future daily forecast per series
    weekly: pd.DataFrame            # 7-day totals, bands, surge flags per series
    dow_index: dict                 # weekday -> factor
    interval_quantiles: dict        # the relative error quantiles behind the bands


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def build_wide(demand: pd.DataFrame) -> pd.DataFrame:
    """
    Reshape the long demand table into a wide matrix for the models.

    rows = dates, columns = "P101|WH-NORTH" etc., values = demand_qty.
    .asfreq("D") guarantees one row per calendar day (gaps would become NaN,
    which the audit showed never happens in the supplied data).
    """
    key = demand["Product_ID"] + SEP + demand["Warehouse_ID"]
    wide = demand.assign(series=key).pivot(index="Date", columns="series", values="demand_qty")
    return wide.asfreq("D")


def split_key(series: pd.Series) -> pd.DataFrame:
    """Split "P101|WH-NORTH" back into Product_ID and Warehouse_ID columns."""
    parts = series.str.split(SEP, expand=True)
    return pd.DataFrame({"Product_ID": parts[0], "Warehouse_ID": parts[1]})


def select_model(comparison: pd.DataFrame) -> tuple[str, str]:
    """
    Pick the model with the lowest daily WAPE, applying the parsimony rule.

    Returns (model_name, human-readable reason).
    """
    ranked = comparison.sort_values("wape")
    best = ranked.index[0]
    baselines = ranked[~ranked.index.isin(ML_MODELS)]
    best_baseline = baselines.index[0]

    if best in ML_MODELS:
        gain = baselines.loc[best_baseline, "wape"] - ranked.loc[best, "wape"]
        if gain < PARSIMONY_MARGIN:
            return best_baseline, (
                f"{best} was only {gain:.1%} more accurate than {best_baseline}, "
                f"below the {PARSIMONY_MARGIN:.0%} margin required to justify an ML model, "
                f"so the simpler model was chosen."
            )
        return best, f"{best} beat the best baseline ({best_baseline}) by {gain:.1%} WAPE."

    ml_rows = ranked[ranked.index.isin(ML_MODELS)]
    ml_note = ""
    if len(ml_rows):
        ml_name = ml_rows.index[0]
        ml_note = (f" The ML model ({ml_name}, WAPE {ml_rows.iloc[0]['wape']:.1%}) did not "
                   f"beat it, so the added complexity is not justified by this data.")
    return best, (f"{best} had the lowest backtest error (WAPE {ranked.iloc[0]['wape']:.1%})." + ml_note)


def relative_error_quantiles(actual: pd.Series, forecast: pd.Series) -> tuple[float, float]:
    """
    10th and 90th percentile of (actual / forecast - 1) from the backtest.

    Example: (-0.12, +0.09) means that in 80% of back-tested cases the actual
    value fell between 12% below and 9% above the forecast.
    """
    ratio = (actual / forecast.replace(0, np.nan)) - 1
    ratio = ratio.replace([np.inf, -np.inf], np.nan).dropna()
    return float(ratio.quantile(LOWER_Q)), float(ratio.quantile(UPPER_Q))


def surge_stats(wide: pd.DataFrame) -> pd.DataFrame:
    """
    Compare the last 7 days with the 28 days before them, per series.

    surge_ratio = mean(last 7 days) / mean(days -35 .. -8)
    A ratio of 1.40 means demand is running 40% above its recent norm.
    """
    recent_n, base_n = config.SURGE_RECENT_WINDOW_DAYS, config.SURGE_BASELINE_WINDOW_DAYS
    recent = wide.iloc[-recent_n:].mean()
    baseline = wide.iloc[-(recent_n + base_n):-recent_n].mean()
    ratio = recent / baseline
    return pd.DataFrame({
        "recent_daily_avg": recent,
        "baseline_daily_avg": baseline,
        "surge_ratio": ratio,
        "is_surging": ratio >= config.SURGE_RATIO_THRESHOLD,
    })


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def run_forecasting(bundle: DataBundle, horizon: int | None = None, n_folds: int = 4) -> ForecastResult:
    """
    Run the full forecasting pipeline on the cleaned data.

    Steps:
      1. Reshape demand to a wide matrix (dates x series).
      2. Backtest every model on ``n_folds`` past weeks.
      3. Select the best model (with the parsimony rule).
      4. Derive empirical 80% bands from the selected model's backtest errors.
      5. Forecast the next ``horizon`` days with the selected model on ALL history.
      6. Detect surges and compute the planning (surge-aware) demand.
    """
    horizon = horizon or config.FORECAST_HORIZON_DAYS
    wide = build_wide(bundle.demand)

    # --- Steps 2-3: backtest and selection --------------------------------
    bt = run_backtest(wide, MODEL_REGISTRY, n_folds=n_folds, horizon=horizon)
    summary = summarize_backtest(bt)
    # Add the weekly-total metrics next to the daily ones as wape_weekly / bias_weekly.
    weekly_cols = summary["weekly"][["wape", "bias"]].add_suffix("_weekly")
    comparison = summary["overall"].join(weekly_cols)
    comparison["description"] = [MODEL_REGISTRY[m][1] for m in comparison.index]
    selected, reason = select_model(comparison)
    comparison["selected"] = comparison.index == selected

    # --- Step 4: empirical bands from the selected model's errors ---------
    sel_bt = bt[bt["model"] == selected].copy()
    daily_q = relative_error_quantiles(sel_bt["actual"], sel_bt["forecast"])
    weekly_tot = sel_bt.groupby(["fold", "series"])[["actual", "forecast"]].sum()
    weekly_q = relative_error_quantiles(weekly_tot["actual"], weekly_tot["forecast"])
    # Product-level band (all warehouses added together) is computed from
    # product-level backtest totals, because errors partly cancel out when
    # warehouses are summed; adding the warehouse bands would overstate it.
    sel_bt["Product_ID"] = sel_bt["series"].str.split(SEP).str[0]
    prod_tot = sel_bt.groupby(["fold", "Product_ID"])[["actual", "forecast"]].sum()
    product_q = relative_error_quantiles(prod_tot["actual"], prod_tot["forecast"])

    # --- Step 5: forecast the real future ---------------------------------
    model_fn = MODEL_REGISTRY[selected][0]
    future = model_fn(wide, horizon)                       # base forecast (dates x series)
    surge_future = dow_moving_average(wide, horizon, window=config.SURGE_RECENT_WINDOW_DAYS)

    # --- Step 6: surge detection and planning demand ----------------------
    surge = surge_stats(wide)
    # Planning demand = base forecast, except surging series use the 7-day level.
    surging_cols = surge.index[surge["is_surging"]]
    planning = future.copy()
    planning[surging_cols] = surge_future[surging_cols]

    daily = pd.DataFrame({
        "forecast": future.stack(),
        "planning": planning.stack(),
    }).reset_index()
    daily.columns = ["date", "series", "forecast", "planning"]
    daily["lower"] = (daily["forecast"] * (1 + daily_q[0])).clip(lower=0)
    daily["upper"] = daily["forecast"] * (1 + daily_q[1])
    daily = pd.concat([daily, split_key(daily["series"])], axis=1)

    # Weekly roll-up per series.
    weekly = pd.DataFrame({
        "forecast_7d": future.sum(),
        "planning_7d": planning.sum(),
        "last_7d_actual": wide.iloc[-7:].sum(),
        "prior_4wk_avg_7d": wide.iloc[-35:-7].sum() / 4,   # average weekly demand of the 4 weeks before last week
    }).join(surge)
    weekly["forecast_7d_lower"] = weekly["forecast_7d"] * (1 + weekly_q[0])
    weekly["forecast_7d_upper"] = weekly["forecast_7d"] * (1 + weekly_q[1])
    weekly["planning_7d_upper"] = weekly["planning_7d"] * (1 + weekly_q[1])
    # Stockout days in the last 28 days: a warning that history understates demand there.
    recent_stockouts = (
        bundle.demand[bundle.demand["Date"] > wide.index[-1] - pd.Timedelta(days=28)]
        .assign(series=lambda d: d["Product_ID"] + SEP + d["Warehouse_ID"])
        .groupby("series")["is_stockout"].sum()
    )
    weekly["stockout_days_28"] = recent_stockouts.reindex(weekly.index).fillna(0).astype(int)
    weekly.index.name = "series"
    weekly = weekly.reset_index()
    weekly = pd.concat([weekly, split_key(weekly["series"])], axis=1)

    return ForecastResult(
        as_of=wide.index[-1],
        horizon=horizon,
        selected_model=selected,
        selection_reason=reason,
        comparison=comparison,
        by_fold=summary["by_fold"],
        backtest_selected=sel_bt,
        daily=daily,
        weekly=weekly,
        dow_index={int(k): float(v) for k, v in day_of_week_index(wide).items()},
        interval_quantiles={"daily": daily_q, "weekly_series": weekly_q, "weekly_product": product_q,
                            "origins": [o.date().isoformat() for o in
                                        backtest_origins(wide.index[-1], n_folds, horizon)]},
    )
