"""
Tests for app.data.loader: ingestion, cleaning and data-quality rules.

These tests run against the real hackathon workbook, so they also guard the
specific facts we quote in the demo (e.g. "2 unrecorded deliveries", "data as
of 2026-09-28"). Run with:  cd backend && .venv/bin/pytest -q
"""

import pandas as pd
import pytest

from app.data.loader import load_data_bundle


@pytest.fixture(scope="module")
def bundle():
    """Load the workbook once and share it across all tests in this file."""
    return load_data_bundle()


def test_shape_and_as_of_date(bundle):
    # 90 days x 10 products x 3 warehouses = 2,700 rows.
    assert len(bundle.demand) == 2700
    assert bundle.as_of_date == pd.Timestamp("2026-09-28")
    assert bundle.warehouses == ["WH-NORTH", "WH-SOUTH", "WH-WEST"]
    assert len(bundle.products) == 10


def test_demand_signal_has_no_gaps(bundle):
    # Every row must have a demand value after cleaning, so forecasting never sees NaN.
    assert bundle.demand["demand_qty"].isna().sum() == 0


def test_missing_orders_on_normal_days_use_units_sold(bundle):
    d = bundle.demand
    proxy = d[d["demand_source"] == "units_sold_proxy"]
    assert len(proxy) == 32
    # The fill must equal Units_Sold exactly; that is the whole justification.
    assert (proxy["demand_qty"] == proxy["Units_Sold"]).all()
    # And it must never be applied on a stockout day (sales are capped there).
    assert not proxy["is_stockout"].any()


def test_stockout_days_never_use_sales_as_demand(bundle):
    d = bundle.demand
    est = d[d["demand_source"] == "rolling_median_estimate"]
    assert len(est) == 5
    assert est["is_stockout"].all()


def test_stock_balance_identity_holds_after_fill(bundle):
    d = bundle.demand
    gap = d["Opening_Stock"] + d["received_clean"] - d["Units_Sold"] - d["Closing_Stock"]
    assert (gap == 0).all()


def test_unrecorded_receipts_are_flagged(bundle):
    d = bundle.demand
    unrecorded = d[(d["received_source"] == "implied_from_balance") & (d["received_clean"] > 0)]
    found = {(r.Date.date().isoformat(), r.Product_ID, r.Warehouse_ID, int(r.received_clean))
             for r in unrecorded.itertuples()}
    assert found == {("2026-08-26", "P101", "WH-WEST", 217),
                     ("2026-09-09", "P101", "WH-NORTH", 240)}


def test_delivery_kpis(bundle):
    po = bundle.deliveries.set_index("PO_ID")
    # PO10002: promised 2026-08-12, delivered 2026-08-14 -> 2 days late; 160/180 delivered.
    assert po.loc["PO10002", "delay_days"] == 2
    assert po.loc["PO10002", "fill_rate"] == pytest.approx(160 / 180)
    # PO10471 (S201 -> P101 WH-WEST): promised 2026-09-21, still open on 2026-09-28.
    assert bool(po.loc["PO10471", "is_overdue"]) is True
    assert po.loc["PO10471", "days_overdue"] == 7


def test_superseded_documents_are_not_current(bundle):
    docs = bundle.documents.set_index("Document_ID")
    assert not docs.loc["DOC-005", "is_current"]   # old S201 "normal delivery" bulletin
    assert not docs.loc["DOC-013", "is_current"]   # old 2-day emergency transfer policy
    assert docs.loc["DOC-004", "is_current"]
    assert docs.loc["DOC-004", "products"] == ["P101"]
    assert docs.loc["DOC-004", "suppliers"] == ["S201"]
