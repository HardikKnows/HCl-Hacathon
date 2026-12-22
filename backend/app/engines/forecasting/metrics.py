"""
Forecast accuracy metrics.

WHICH METRIC AND WHY
--------------------
* WAPE (Weighted Absolute Percentage Error) = sum(|actual - forecast|) / sum(actual)
  Our PRIMARY metric. It reads as "on average we are off by X% of demand".
  Unlike MAPE it does not explode when a single day's demand is small, and
  because it is volume-weighted, high-volume products count more, which
  matches their business impact.

* MAE (Mean Absolute Error) = mean(|actual - forecast|)
  The same error in units per day. Easy to explain: "off by ~6 units a day".

* RMSE (Root Mean Squared Error) = sqrt(mean((actual - forecast)^2))
  Squares errors before averaging, so it punishes occasional large misses
  more than MAE. If RMSE is much larger than MAE, the model has a few big
  misses, which matters for shortages.

* Bias = sum(forecast - actual) / sum(actual)
  Signed: negative = the model UNDER-forecasts (dangerous: leads to
  stockouts); positive = over-forecasts (leads to excess stock).

All functions take array-likes of equal length and ignore pairs where either
value is NaN.
"""

import numpy as np


def _clean(actual, forecast):
    """Convert inputs to float arrays and drop positions where either is NaN."""
    a = np.asarray(actual, dtype=float)
    f = np.asarray(forecast, dtype=float)
    mask = ~(np.isnan(a) | np.isnan(f))
    return a[mask], f[mask]


def wape(actual, forecast) -> float:
    """Weighted absolute percentage error, as a fraction (0.12 = 12%)."""
    a, f = _clean(actual, forecast)
    denom = np.abs(a).sum()
    return float(np.abs(a - f).sum() / denom) if denom > 0 else float("nan")


def mae(actual, forecast) -> float:
    """Mean absolute error, in units."""
    a, f = _clean(actual, forecast)
    return float(np.abs(a - f).mean()) if len(a) else float("nan")


def rmse(actual, forecast) -> float:
    """Root mean squared error, in units."""
    a, f = _clean(actual, forecast)
    return float(np.sqrt(((a - f) ** 2).mean())) if len(a) else float("nan")


def bias(actual, forecast) -> float:
    """Signed bias as a fraction of actual demand (negative = under-forecast)."""
    a, f = _clean(actual, forecast)
    denom = np.abs(a).sum()
    return float((f - a).sum() / denom) if denom > 0 else float("nan")


def all_metrics(actual, forecast) -> dict:
    """Return all four metrics in one dict (used by the backtest tables)."""
    return {
        "wape": wape(actual, forecast),
        "mae": mae(actual, forecast),
        "rmse": rmse(actual, forecast),
        "bias": bias(actual, forecast),
        "n_points": int(len(_clean(actual, forecast)[0])),
    }
