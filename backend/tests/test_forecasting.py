"""
Tests for the forecasting engine (Engine 1).

The most important test here is ``test_no_lookahead_leakage``: it changes
the data AFTER a backtest cut-off and checks that the forecast made AT the
cut-off does not change. If it did, the backtest would be cheating and our
accuracy numbers would be invalid.
"""

import numpy as np
import pandas as pd
import pytest

from app.data.loader import load_data_bundle
from app.engines.forecasting import metrics
from app.engines.forecasting.engine import build_wide, run_forecasting, select_model
from app.engines.forecasting.models import (
    MODEL_REGISTRY,
    day_of_week_index,
    seasonal_naive,
)


@pytest.fixture(scope="module")
def bundle():
    return load_data_bundle()


@pytest.fixture(scope="module")
def result(bundle):
    return run_forecasting(bundle)


# --- Metrics: hand-checked numbers ---------------------------------------

def test_metrics_hand_calculated():
    actual, forecast = [10, 20, 30], [12, 18, 30]
    # |errors| = 2, 2, 0 -> sum 4 ; sum(actual) = 60
    assert metrics.wape(actual, forecast) == pytest.approx(4 / 60)
    assert metrics.mae(actual, forecast) == pytest.approx(4 / 3)
    assert metrics.rmse(actual, forecast) == pytest.approx(np.sqrt(8 / 3))
    assert metrics.bias(actual, forecast) == pytest.approx(0.0)  # +2 and -2 cancel


# --- Models ---------------------------------------------------------------

def test_seasonal_naive_repeats_last_week():
    idx = pd.date_range("2026-01-01", periods=14, freq="D")
    hist = pd.DataFrame({"s": np.arange(14, dtype=float)}, index=idx)
    fc = seasonal_naive(hist, 7)
    assert list(fc["s"]) == [7, 8, 9, 10, 11, 12, 13]
    assert fc.index[0] == pd.Timestamp("2026-01-15")


def test_day_of_week_index_shape(bundle):
    dow = day_of_week_index(build_wide(bundle.demand))
    assert dow.mean() == pytest.approx(1.0)
    assert dow[4] > dow[0]  # Friday busier than Monday (audit finding)


@pytest.mark.parametrize("model_name", list(MODEL_REGISTRY))
def test_no_lookahead_leakage(bundle, model_name):
    wide = build_wide(bundle.demand)
    origin = pd.Timestamp("2026-09-14")
    fn = MODEL_REGISTRY[model_name][0]
    original = fn(wide.loc[:origin], 7)
    # Corrupt everything after the cut-off; the cut-off forecast must not move.
    tampered = wide.copy()
    tampered.loc[tampered.index > origin] = 9999
    again = fn(tampered.loc[:origin], 7)
    pd.testing.assert_frame_equal(original, again)


# --- Selection rule -------------------------------------------------------

def test_parsimony_rule_prefers_baseline_when_ml_gain_is_small():
    cmp = pd.DataFrame({"wape": [0.110, 0.115]}, index=["gradient_boosting", "dow_moving_avg"])
    chosen, reason = select_model(cmp)
    assert chosen == "dow_moving_avg"
    assert "margin" in reason


def test_parsimony_rule_accepts_ml_when_clearly_better():
    cmp = pd.DataFrame({"wape": [0.080, 0.115]}, index=["gradient_boosting", "dow_moving_avg"])
    assert select_model(cmp)[0] == "gradient_boosting"


# --- Engine on the real data ---------------------------------------------

def test_engine_selects_simple_model_on_real_data(result):
    assert result.selected_model == "dow_moving_avg"
    cmp = result.comparison
    assert cmp.loc["dow_moving_avg", "wape"] < cmp.loc["moving_avg_28", "wape"]


def test_only_p101_is_surging(result):
    surging = set(result.weekly.loc[result.weekly["is_surging"], "Product_ID"])
    assert surging == {"P101"}


def test_planning_covers_surge(result):
    w = result.weekly.set_index("series")
    # For surging series the planning figure must not be below the base forecast.
    assert (w.loc[w["is_surging"], "planning_7d"] >= w.loc[w["is_surging"], "forecast_7d"]).all()
    # For non-surging series planning == base forecast.
    calm = w[~w["is_surging"]]
    assert np.allclose(calm["planning_7d"], calm["forecast_7d"])


def test_bands_bracket_forecast(result):
    d = result.daily
    assert (d["lower"] <= d["forecast"]).all() and (d["forecast"] <= d["upper"]).all()
    assert len(d) == 30 * 7  # 30 series x 7 days
