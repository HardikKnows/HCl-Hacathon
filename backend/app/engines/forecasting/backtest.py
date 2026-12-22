"""
Rolling-origin backtest: how we prove a forecast is "defensible".

THE IDEA IN ONE SENTENCE
------------------------
Pretend it is an earlier date, give each model only the data available on
that date, ask it to forecast the next 7 days, then compare with what really
happened. Repeat for several earlier dates ("folds").

    history ........................|  test (7 days)
    fold 1:  2026-07-01 .. 08-31    |  09-01 .. 09-07
    fold 2:  2026-07-01 .. 09-07    |  09-08 .. 09-14
    fold 3:  2026-07-01 .. 09-14    |  09-15 .. 09-21
    fold 4:  2026-07-01 .. 09-21    |  09-22 .. 09-28   <- includes the P101 surge

WHY NOT A RANDOM TRAIN/TEST SPLIT?
A random split would let the model "see" days after the ones it predicts
(e.g. train on 09-25 to predict 09-20). That leaks the future and makes the
accuracy look better than it will be in real use. Rolling origin never lets a
model see beyond its cut-off date. This matches how the tool is used.

WHY 4 FOLDS?
Each fold is a full week (all weekdays). 4 weeks x 30 series x 7 days = 840
scored points per model: enough to compare models, while leaving at least 62
days of history before the first cut-off for the 28-day features.
"""

from __future__ import annotations

import pandas as pd

from app.engines.forecasting.metrics import all_metrics


def backtest_origins(last_date: pd.Timestamp, n_folds: int, horizon: int) -> list[pd.Timestamp]:
    """
    Cut-off dates for each fold, oldest first.

    The last fold's test window ends exactly on ``last_date`` (the as-of
    date), so the most recent week, including the P101 surge, is tested.
    """
    return [last_date - pd.Timedelta(days=horizon * k) for k in range(n_folds, 0, -1)]


def run_backtest(wide: pd.DataFrame, models: dict, n_folds: int = 4, horizon: int = 7) -> pd.DataFrame:
    """
    Run every model on every fold.

    Args:
        wide:    demand history, index = dates, columns = series keys ("P101|WH-NORTH").
        models:  {name: (function, description)}, see models.MODEL_REGISTRY.
        n_folds: number of weekly cut-off dates.
        horizon: days forecast after each cut-off.

    Returns a long DataFrame with one row per (model, fold, date, series):
        model, fold, origin, date, series, actual, forecast
    """
    rows = []
    for fold, origin in enumerate(backtest_origins(wide.index[-1], n_folds, horizon), start=1):
        history = wide.loc[:origin]                      # only data up to the cut-off
        test_end = origin + pd.Timedelta(days=horizon)
        actual = wide.loc[origin + pd.Timedelta(days=1): test_end]
        for name, (fn, _) in models.items():
            forecast = fn(history, horizon)
            # Align forecast and actual on the same dates and series, then
            # reshape both to long format (one row per date x series).
            joined = pd.DataFrame({
                "actual": actual.stack(),
                "forecast": forecast.reindex(index=actual.index, columns=actual.columns).stack(),
            }).reset_index()
            joined.columns = ["date", "series", "actual", "forecast"]
            joined["model"] = name
            joined["fold"] = fold
            joined["origin"] = origin
            rows.append(joined)
    return pd.concat(rows, ignore_index=True)


def summarize_backtest(bt: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """
    Turn raw backtest rows into the comparison tables shown in the UI.

    Returns:
        overall:  one row per model, daily-level metrics over all folds.
        by_fold:  one row per (model, fold): shows WHEN a model fails.
        weekly:   one row per model: error of the 7-day TOTAL per series and
                  fold. This is the number that matters for shortage planning
                  (stock must cover the week, not each day exactly).
    """
    overall = pd.DataFrame(
        {m: all_metrics(g["actual"], g["forecast"]) for m, g in bt.groupby("model")}
    ).T

    by_fold = pd.DataFrame([
        {"model": m, "fold": f, "origin": g["origin"].iloc[0].date().isoformat(),
         **all_metrics(g["actual"], g["forecast"])}
        for (m, f), g in bt.groupby(["model", "fold"])
    ])

    week_totals = bt.groupby(["model", "fold", "series"])[["actual", "forecast"]].sum().reset_index()
    weekly = pd.DataFrame(
        {m: all_metrics(g["actual"], g["forecast"]) for m, g in week_totals.groupby("model")}
    ).T

    return {"overall": overall, "by_fold": by_fold, "weekly": weekly}
