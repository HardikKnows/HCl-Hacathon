"""
Tests for the supplier risk engine (Engine 3) and the document text helpers.

  A. KPI formulas checked against hand counts
  B. Document parsing and notice classification (current vs superseded)
  C. Scorecard risk, alerts and contradiction checks on the real workbook
  D. Alternative-supplier comparison and recommendations
"""

import pandas as pd
import pytest

from app.data.loader import load_data_bundle
from app.engines.forecasting.engine import run_forecasting
from app.engines.shortage.engine import run_shortage
from app.engines.supplier_risk.engine import compare_suppliers, run_supplier_risk
from app.engines.supplier_risk.notices import classify_text
from app.engines.supplier_risk.performance import (
    fleet_metrics,
    product_supplier_metrics,
    supplier_scorecard_metrics,
)
from app.utils.text import add_working_days, parse_day_range, parse_working_days


@pytest.fixture(scope="module")
def bundle():
    return load_data_bundle()


@pytest.fixture(scope="module")
def risk(bundle):
    return run_supplier_risk(bundle)


@pytest.fixture(scope="module")
def shortage(bundle):
    return run_shortage(bundle, run_forecasting(bundle))


def _sup(risk, sid):
    return next(s for s in risk["suppliers"] if s["supplier_id"] == sid)


# ---------------------------------------------------------------------------
# A. KPI formulas
# ---------------------------------------------------------------------------

def test_kpis_match_hand_counts(bundle):
    dl = bundle.deliveries
    done = dl[dl["is_delivered"] & (dl["Supplier_ID"] == "S201")]
    m = supplier_scorecard_metrics(dl, bundle.as_of_date).loc["S201"]
    assert m["delivered_pos"] == len(done) == 86
    assert m["on_time_rate"] == pytest.approx((done["delay_days"] <= 0).sum() / 86)   # 40 / 86
    assert m["unit_fill_rate"] == pytest.approx(done["Delivered_Units"].sum() / done["Ordered_Units"].sum())
    assert m["p90_delay_days"] == pytest.approx(7.0)
    fleet = fleet_metrics(dl)
    assert fleet["delivered_pos"] == 511
    assert fleet["on_time_rate"] == pytest.approx(250 / 511)                         # audit: 250 on time


def test_cost_index_reflects_s206_premium(bundle):
    m = supplier_scorecard_metrics(bundle.deliveries, bundle.as_of_date)
    assert m.loc["S206", "cost_index"] == pytest.approx(1.25)
    assert m.loc["S201", "cost_index"] == pytest.approx(1.0)


def test_product_volume_shares_sum_to_one(bundle):
    p = product_supplier_metrics(bundle.deliveries, "P101", bundle.as_of_date)
    assert p["volume_share"].sum() == pytest.approx(1.0)
    assert p.loc["S201", "volume_share"] == pytest.approx(1661 / 7363, abs=1e-3)  # 22.6%, not the brief's 35%


# ---------------------------------------------------------------------------
# B. Document parsing and classification
# ---------------------------------------------------------------------------

def test_day_range_parser_handles_digits_and_words():
    assert parse_day_range("Shipments may be delayed by 8 to 12 days.") == (8, 12)
    assert parse_day_range("lead time may range from four to nine days") == (4, 9)
    assert parse_day_range("Transfers normally require five calendar days.") is None  # not a range
    assert parse_working_days("an updated production schedule in three working days") == 3
    assert add_working_days(pd.Timestamp("2026-09-27"), 3) == pd.Timestamp("2026-09-30")  # Sun -> Wed


@pytest.mark.parametrize("doc_id, expected", [
    ("DOC-004", {"delay"}),
    ("DOC-011", {"no_recovery_date"}),
    ("DOC-015", {"capacity"}),
    ("DOC-016", {"stable", "variability"}),
    ("DOC-006", {"offer", "unconfirmed_terms"}),
    ("DOC-019", {"unconfirmed_terms"}),
])
def test_notice_classification(bundle, doc_id, expected):
    text = bundle.documents.set_index("Document_ID").loc[doc_id, "Document_Text"]
    assert {s["key"] for s in classify_text(text)} == expected


def test_superseded_bulletin_is_history_not_risk(risk):
    s201 = _sup(risk, "S201")
    assert "DOC-005" in [d["doc_id"] for d in s201["superseded_documents"]]
    assert "DOC-005" not in [i["source"] for i in s201["risk_items"]]
    assert "DOC-005" not in [d["doc_id"] for d in s201["current_documents"]]


# ---------------------------------------------------------------------------
# C. Scorecard, alerts, contradictions
# ---------------------------------------------------------------------------

def test_s201_is_highest_risk(risk):
    s201 = _sup(risk, "S201")
    assert risk["suppliers"][0]["supplier_id"] == "S201"
    assert s201["risk_level"] == "high"
    assert {"DOC-004", "DOC-011"} <= {i["source"] for i in s201["risk_items"]}


def test_s205_trend_is_deteriorating(risk):
    s205 = _sup(risk, "S205")
    assert s205["trend"] == "deteriorating"
    assert s205["recent_on_time_rate"] < s205["prior_on_time_rate"] - 0.10


def test_critical_alert_lists_affected_pos(risk):
    top = risk["alerts"][0]
    assert top["severity"] == "critical" and top["doc_id"] == "DOC-004"
    assert {p["po_id"] for p in top["affected_pos"]} == {"PO10271", "PO10471"}


def test_contradictions(risk):
    by_topic = {c["topic"]: c for c in risk["contradictions"]}
    assert by_topic["S201 share of P101 supply"]["status"] == "contradiction"
    assert "22.6%" in by_topic["S201 share of P101 supply"]["detail"]
    assert by_topic["S206 price premium"]["status"] == "consistent"
    assert any("DOC-005" in c["sources"][0] for c in risk["contradictions"])


# ---------------------------------------------------------------------------
# D. Comparison and recommendations
# ---------------------------------------------------------------------------

def test_p101_comparison(bundle, shortage):
    c = compare_suppliers(bundle, "P101", quantity=50, shortage=shortage)
    rows = {r["supplier_id"]: r for r in c["suppliers"]}
    assert c["order_date"] == "2026-09-29" and c["deadline"] == "2026-10-05"
    # S206: +25%, premium for 50 units = 50 x (537.5 - 430) = 5,375 INR; may arrive 3 Oct at best.
    assert rows["S206"]["premium_pct"] == pytest.approx(0.25)
    assert rows["S206"]["premium_cost"] == pytest.approx(5375)
    assert rows["S206"]["earliest_arrival"] == "2026-10-03"
    assert rows["S206"]["can_meet_deadline"] == "possible, not confirmed"
    # S201 is disrupted; no regular supplier is LIKELY to arrive by the deadline (median lead 9 days).
    assert rows["S201"]["availability"] == "disrupted" and rows["S201"]["can_meet_deadline"] == "no"
    assert not any(r["can_meet_deadline"] == "likely" for r in c["suppliers"])


def test_p101_recommendations_put_transfer_before_premium_and_flag_approval(bundle, shortage):
    recs = compare_suppliers(bundle, "P101", quantity=50, shortage=shortage)["recommendations"]
    titles = [r["title"] for r in recs]
    i_transfer = next(i for i, t in enumerate(titles) if "internal stock" in t)
    i_premium = next(i for i, t in enumerate(titles) if "S206" in t)
    assert i_transfer < i_premium
    assert recs[i_premium]["requires_approval"] is True
    # Internal surplus (WH-NORTH) covers 50 units, so no escalation is raised.
    assert not any(t.startswith("Escalate") for t in titles)
    # Every evidence item is labelled fact / estimate / assumption.
    assert {e["kind"] for r in recs for e in r["evidence"]} <= {"fact", "estimate", "assumption"}


def test_p108_escalates_when_nothing_can_cover(bundle, shortage):
    recs = compare_suppliers(bundle, "P108", shortage=shortage)["recommendations"]
    esc = next(r for r in recs if r["title"].startswith("Escalate"))
    assert esc["requires_approval"] and "DOC-009" in esc["sources"]
    assert any(r["title"].startswith("Chase") for r in recs)   # S204's unconfirmed P108 POs


def test_comparison_validation(bundle):
    with pytest.raises(ValueError):
        compare_suppliers(bundle, "P999")
    with pytest.raises(ValueError):
        compare_suppliers(bundle, "P101", quantity=-1)
