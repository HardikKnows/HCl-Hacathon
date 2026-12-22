"""
Candidate forecasting models.

THE DATA SHAPE EVERY MODEL WORKS ON
-----------------------------------
All models receive a "wide" DataFrame called ``history``:

    index   = dates (one row per day), only days up to the forecast origin
    columns = one column per (Product_ID, Warehouse_ID) series (30 columns)
    values  = demand_qty (customer orders, cleaned by the loader)

and return a DataFrame of the same columns with one row per future date
(7 rows for a 7-day horizon). Working on all 30 series at once keeps the code
short and fast (vectorised pandas instead of Python loops).

WHY THESE MODELS
----------------
A forecast is only "defensible" (the brief's word) if it beats simple
alternatives. So we compare a ladder of models, from trivial to ML, and let a
backtest decide:

1. seasonal_naive   "Next week = last week, day by day."
                    Captures weekly pattern and recent level; zero smoothing.
2. moving_avg_28    "Every day = average of the last 4 weeks."
                    Very stable, but slow to react to a surge.
3. moving_avg_7     "Every day = average of the last week."
                    Reacts fast, ignores weekday pattern.
4. dow_moving_avg   Recent level (last 14 days) x day-of-week index.
                    Our audit found Fridays/Saturdays ~15-25% above Mondays.
                    This model keeps that weekly shape but smooths noise.
5. gradient_boosting  A machine-learning model (scikit-learn
                    HistGradientBoostingRegressor) trained on all 30 series at
                    once, using recent averages, last week's same weekday,
                    target weekday and horizon as features.

Promotion_Flag is deliberately NOT used: every promotion in the data falls on
a Sun/Mon/Tue, so its apparent effect (-5% to -11%) is a day-of-week artefact,
and future promotion dates are not known anyway.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor


def future_dates(history: pd.DataFrame, horizon: int) -> pd.DatetimeIndex:
    """The ``horizon`` calendar days immediately after the last history date."""
    return pd.date_range(history.index[-1] + pd.Timedelta(days=1), periods=horizon, freq="D")


# ---------------------------------------------------------------------------
# Day-of-week index (shared by dow_moving_avg)
# ---------------------------------------------------------------------------

def day_of_week_index(history: pd.DataFrame) -> pd.Series:
    """
    How busy each weekday is relative to an average day, pooled over all series.

    Steps:
      1. Divide each series by its own mean, so a big product and a small
         product contribute equally (both become "1.0 = average day").
      2. Average those ratios by weekday (0 = Monday ... 6 = Sunday).
      3. Average across all 30 series.

    Pooling across series is a deliberate choice: one series has only ~13
    observations per weekday in 90 days, which is noisy; 30 series together
    give ~390 per weekday.

    Returns a Series indexed 0..6, e.g. Friday ~= 1.13, Monday ~= 0.89.
    """
    ratios = history / history.mean()
    by_weekday = ratios.groupby(ratios.index.day_of_week).mean()  # rows: weekday, cols: series
    idx = by_weekday.mean(axis=1)
    return idx / idx.mean()  # re-normalise so the 7 factors average exactly 1.0


# ---------------------------------------------------------------------------
# Statistical baselines
# ---------------------------------------------------------------------------

def seasonal_naive(history: pd.DataFrame, horizon: int = 7) -> pd.DataFrame:
    """
    Forecast day T+h with the value observed on day T+h-7 (same weekday last week).

    For a 7-day horizon this simply repeats the last 7 observed days.
    """
    dates = future_dates(history, horizon)
    last_week = history.iloc[-7:]
    # Position (h-1) % 7 in last_week is the same weekday as future day h.
    rows = [last_week.iloc[(h - 1) % 7].values for h in range(1, horizon + 1)]
    return pd.DataFrame(rows, index=dates, columns=history.columns)


def moving_average(history: pd.DataFrame, horizon: int = 7, window: int = 28) -> pd.DataFrame:
    """Flat forecast: every future day = mean of the last ``window`` days."""
    dates = future_dates(history, horizon)
    level = history.iloc[-window:].mean()
    return pd.DataFrame([level.values] * horizon, index=dates, columns=history.columns)


def dow_moving_average(history: pd.DataFrame, horizon: int = 7, window: int = 14) -> pd.DataFrame:
    """
    Recent level x weekday factor.

    Formula for future day d:
        forecast(d) = level x DOW_index[weekday(d)]
        level       = mean of the last ``window`` days / mean DOW factor of those days

    Dividing by the mean DOW factor "de-seasonalises" the level. With a
    14-day window (two of every weekday) that factor is ~1.0, so in practice
    level ~= the 14-day mean. 14 days is a compromise: long enough to smooth
    daily noise, short enough to react to a surge within a week.
    """
    dates = future_dates(history, horizon)
    dow = day_of_week_index(history)
    recent = history.iloc[-window:]
    level = recent.mean() / dow.loc[recent.index.day_of_week].mean()
    factors = dow.loc[dates.day_of_week].values  # one factor per future date
    return pd.DataFrame(np.outer(factors, level.values), index=dates, columns=history.columns)


# ---------------------------------------------------------------------------
# Machine-learning model
# ---------------------------------------------------------------------------

# Feature names, in the order the model sees them. Every feature is a RATIO to
# the series' 28-day mean, so one model can learn from a 20-unit/day product
# and a 45-unit/day product at the same time ("scale-free" global model).
ML_FEATURES = [
    "ma7_r",          # last-7-day mean / 28-day mean   -> recent momentum (surge signal)
    "ma14_r",         # last-14-day mean / 28-day mean
    "std7_r",         # last-7-day std / 28-day mean    -> recent volatility
    "last1_r",        # yesterday / 28-day mean
    "same_dow_r",     # value on the same weekday last week / 28-day mean
    "target_dow",     # weekday of the day being forecast (0 = Monday)
    "horizon",        # how many days ahead (1..7)
]


def _ml_feature_frame(wide: pd.DataFrame, horizon: int) -> pd.DataFrame:
    """
    Build one training/prediction row per (origin date, series, horizon h).

    For an origin row t (features use ONLY data up to and including t):
        target = demand on day t + h
    pandas .shift(-h) moves future values up to row t; .shift(7 - h) fetches
    the value on day t + h - 7 (same weekday one week earlier), which is
    always <= t because h <= 7, so there is no look-ahead leakage.
    """
    ma28 = wide.rolling(28).mean()
    base = {
        "ma7_r": wide.rolling(7).mean() / ma28,
        "ma14_r": wide.rolling(14).mean() / ma28,
        "std7_r": wide.rolling(7).std() / ma28,
        "last1_r": wide / ma28,
    }
    frames = []
    for h in range(1, horizon + 1):
        parts = {name: df.stack() for name, df in base.items()}
        parts["same_dow_r"] = (wide.shift(7 - h) / ma28).stack()
        parts["target_r"] = (wide.shift(-h) / ma28).stack()
        parts["ma28"] = ma28.stack()
        frame = pd.DataFrame(parts)
        frame["horizon"] = h
        # Index level 0 is the origin date t; the target date is t + h.
        origin = frame.index.get_level_values(0)
        frame["target_date"] = origin + pd.Timedelta(days=h)
        frame["target_dow"] = frame["target_date"].dt.day_of_week
        frames.append(frame)
    out = pd.concat(frames)
    out.index.names = ["origin", "series"]
    return out


class GradientBoostingForecaster:
    """
    Global gradient-boosted tree model over all series (direct multi-horizon).

    "Direct multi-horizon" means one model predicts any horizon h = 1..7
    directly (h is a feature), instead of feeding its own day-1 prediction
    back in to predict day 2, which would compound errors.

    Why gradient boosting? It handles non-linear interactions (e.g. "surging
    AND Friday") without manual feature engineering and trains in under a
    second on ~12k rows. It is the standard first ML choice for tabular data.
    """

    def __init__(self, horizon: int = 7):
        self.horizon = horizon
        # Small, regularised settings: shallow trees, modest learning rate.
        # early_stopping=False keeps training deterministic (no random split).
        self.model = HistGradientBoostingRegressor(
            max_iter=200, learning_rate=0.05, max_depth=3,
            min_samples_leaf=40, l2_regularization=1.0,
            early_stopping=False, random_state=42,
        )

    def fit_predict(self, history: pd.DataFrame) -> pd.DataFrame:
        """
        Train on every origin inside ``history`` whose target is also inside
        ``history`` (so no future data is used), then forecast the next
        ``horizon`` days after the last history date.
        """
        feats = _ml_feature_frame(history, self.horizon)
        train = feats.dropna(subset=ML_FEATURES + ["target_r"])
        self.model.fit(train[ML_FEATURES], train["target_r"])

        # Prediction rows: origin = last history date, one row per series x h.
        last = history.index[-1]
        pred_rows = feats.xs(last, level="origin")
        ratio = self.model.predict(pred_rows[ML_FEATURES])
        # Convert the predicted ratio back to units and clip at zero.
        units = np.clip(ratio * pred_rows["ma28"].values, 0, None)
        result = pd.DataFrame({
            "series": pred_rows.index, "date": pred_rows["target_date"].values, "value": units,
        })
        wide = result.pivot(index="date", columns="series", values="value")
        return wide[history.columns]  # keep the same column order as the input


def gradient_boosting(history: pd.DataFrame, horizon: int = 7) -> pd.DataFrame:
    """Functional wrapper so the ML model has the same signature as the baselines."""
    return GradientBoostingForecaster(horizon).fit_predict(history)


# ---------------------------------------------------------------------------
# Registry used by the backtest and the engine
# ---------------------------------------------------------------------------

# name -> (function, short human description shown in the UI)
MODEL_REGISTRY = {
    "seasonal_naive": (seasonal_naive, "Repeat last week, day by day"),
    "moving_avg_28": (lambda h, n=7: moving_average(h, n, 28), "Flat 28-day average"),
    "moving_avg_7": (lambda h, n=7: moving_average(h, n, 7), "Flat 7-day average"),
    "dow_moving_avg": (dow_moving_average, "14-day level x day-of-week pattern"),
    "gradient_boosting": (gradient_boosting, "ML: gradient-boosted trees on lag features (all series)"),
}
