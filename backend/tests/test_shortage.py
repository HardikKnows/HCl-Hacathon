"""
Tests for the shortage engine (Engine 2).

Grouped by the business rule each test protects:
  A. Projection formula and the three supply scenarios
  B. PO classification: overdue, unconfirmed, notice-affected, no double-counting
  C. Safety stock and source protection
  D. Transfer feasibility
  E. Customer commitments
  F. Edge cases: negative inventory, zero demand
  G. End-to-end checks on the real workbook (the numbers we quote in the demo)
"""

from dataclasses import replace

import pandas as pd
import pytest

from app.data.loader import load_data_bundle
from app.engines.forecasting.engine import run_forecasting
from app.engines.shortage.calculations import (
    classify_risk,
    days_of_cover,
    project_stock,
    safety_stock,
)
from app.engines.shortage.engine import normalize_commitments, run_shortage
from app.engines.shortage.supply import DelayNotice, classify_pending_pos
from app.engines.shortage.transfers import (
    WarehouseState,
    destination_need,
    plan_transfers,
    source_surplus,
)

DATES = [f"2026-09-{d}" for d in (29, 30)] + [f"2026-10-0{d}" for d in range(1, 6)]
AS_OF = pd.Timestamp("2026-09-28")
H_END = pd.Timestamp("2026-10-05")


@pytest.fixture(scope="module")
def bundle():
    return load_data_bundle()


@pytest.fixture(scope="module")
def fc(bundle):
    return run_forecasting(bundle)


@pytest.fixture(scope="module")
def default_run(bundle, fc):
    return run_shortage(bundle, fc)


def _series(run, pid, wid):
    return next(s for s in run["series"] if s["product_id"] == pid and s["warehouse_id"] == wid)


# ---------------------------------------------------------------------------
# A. Projection and scenarios
# ---------------------------------------------------------------------------

def test_projection_hand_calculated():
    # Start 100, demand 30/day, receipt of 50 on day 4, commitment 20 on day 7.
    demand = [30] * 7
    receipts = [0, 0, 0, 50, 0, 0, 0]
    commits = [0, 0, 0, 0, 0, 0, 20]
    p = project_stock(100, DATES, demand, receipts, commits)
    # 100-30=70, 40, 10, 10+50-30=30, 0, -30, -30-30-20=-80
    assert p.available == [70, 40, 10, 30, 0, -30, -80]
    assert p.shortfall == 80 and p.end_stock == -80
    assert p.stockout_date == "2026-10-04"   # first negative day
    assert p.supply_total == 50


def test_shortfall_uses_worst_point_not_end():
    # Stockout on day 2, then a big receipt: end is positive but customers were missed.
    p = project_stock(10, DATES, [20] * 7, [0, 0, 200, 0, 0, 0, 0], [0] * 7)
    assert p.end_stock > 0
    assert p.shortfall == 30          # day 2: 10 - 20 - 20 = -30
    assert p.stockout_date == "2026-09-29"


def test_scenarios_are_nested_on_real_data(default_run):
    # More supply can never make things worse: confirmed <= expected <= best case.
    for s in default_run["series"]:
        sc = s["scenarios"]
        assert sc["confirmed"]["end_stock"] <= sc["expected"]["end_stock"] <= sc["best_case"]["end_stock"]
        assert sc["confirmed"]["supply_total"] == 0  # confirmed never counts unreceived POs


# ---------------------------------------------------------------------------
# B. PO classification
# ---------------------------------------------------------------------------

def _po(po_id, status="Open", promised="2026-10-01", supplier="S900", product="PX", ref=None, units=100):
    return {"PO_ID": po_id, "Supplier_ID": supplier, "Product_ID": product, "Warehouse_ID": "WH-T",
            "Promised_Date": pd.Timestamp(promised), "Delivery_Status": status, "Ordered_Units": units,
            "is_delivered": status.startswith("Delivered"), "Supplier_Notice_Ref": ref}


@pytest.fixture
def reliability():
    # Supplier S900 is on average 1.2 days late (rounded up to 2) and delivers 90% of units.
    return pd.DataFrame({"avg_delay_days": [1.2], "unit_fill_rate": [0.9]}, index=["S900"])


def test_po_categories(reliability):
    notice = DelayNotice(doc_id="DOC-X", title="t", effective_date="2026-09-25", suppliers=["S900"],
                         products=["PN"], delay_min_days=8, delay_max_days=12, provisional=True, text="delay")
    pos = pd.DataFrame([
        _po("ON_TIME", promised="2026-10-01"),                           # -> expected (arrives 10-03)
        _po("LATE_EDGE", promised="2026-10-04"),                         # -> beyond (10-06) but best case ok
        _po("OVERDUE", promised="2026-09-20"),                           # promised before as-of
        _po("UNCONF", status="Unconfirmed", promised="2026-08-01"),
        _po("NOTICED", product="PN", promised="2026-10-01"),             # supplier+product under notice
        _po("DONE", status="Delivered on time", promised="2026-09-01"),  # delivered -> excluded entirely
    ])
    out = classify_pending_pos(pos, [notice], reliability, AS_OF, H_END).set_index("PO_ID")
    assert "DONE" not in out.index
    assert out.loc["ON_TIME", "category"] == "expected"
    assert out.loc["ON_TIME", "expected_arrival"] == pd.Timestamp("2026-10-03")
    assert out.loc["ON_TIME", "expected_qty"] == 90          # 100 x 90% fill rate
    assert out.loc["LATE_EDGE", "category"] == "beyond_horizon"
    assert bool(out.loc["LATE_EDGE", "in_best_case"]) is True  # if perfectly on time, it lands 10-04
    assert out.loc["OVERDUE", "category"] == "overdue"
    assert out.loc["UNCONF", "category"] == "unconfirmed"
    assert out.loc["NOTICED", "category"] == "notice_affected"
    # Only the on-time PO enters EXPECTED; uncertain ones only BEST CASE, in full, from tomorrow.
    assert out["in_expected"].sum() == 1
    for po_id in ("OVERDUE", "UNCONF"):
        assert bool(out.loc[po_id, "in_best_case"]) and out.loc[po_id, "best_arrival"] == pd.Timestamp("2026-09-29")
        assert out.loc[po_id, "best_qty"] == 100


def test_notice_ref_column_marks_po_even_without_tag_match(reliability):
    notice = DelayNotice(doc_id="DOC-X", title="t", effective_date="2026-09-25", suppliers=["S1"],
                         products=["P1"], delay_min_days=None, delay_max_days=None, provisional=False, text="delay")
    pos = pd.DataFrame([_po("REF", ref="DOC-X")])
    out = classify_pending_pos(pos, [notice], reliability, AS_OF, H_END)
    assert out.iloc[0]["category"] == "notice_affected"


def test_no_double_counting_on_real_data(bundle, default_run):
    all_pos = [po for s in default_run["series"] for po in s["receipts"]["purchase_orders"]]
    ids = [po["po_id"] for po in all_pos]
    assert len(ids) == len(set(ids)), "a PO appears under more than one series"
    pending_ids = set(bundle.deliveries.loc[~bundle.deliveries["is_delivered"], "PO_ID"])
    assert set(ids) == pending_ids, "only and all pending (undelivered) POs are classified"
    for s in default_run["series"]:
        pos = s["receipts"]["purchase_orders"]
        # Scenario receipts equal the sum of the POs flagged for that scenario, and nothing else.
        exp = sum(p["expected_qty"] for p in pos if p["in_expected"]
                  and p["expected_arrival"] <= default_run["horizon_end"])
        best = sum(p["best_qty"] for p in pos if p["in_best_case"])
        assert s["receipts"]["expected_7d"] == pytest.approx(exp)
        assert s["receipts"]["best_case_7d"] == pytest.approx(best)


def test_real_p101_pos_are_not_expected(default_run):
    west = {p["po_id"]: p for p in _series(default_run, "P101", "WH-WEST")["receipts"]["purchase_orders"]}
    north = {p["po_id"]: p for p in _series(default_run, "P101", "WH-NORTH")["receipts"]["purchase_orders"]}
    # Both open S201 P101 POs fall under DOC-004 and are excluded from EXPECTED.
    assert west["PO10471"]["category"] == "notice_affected" and not west["PO10471"]["in_expected"]
    assert north["PO10271"]["category"] == "notice_affected" and not north["PO10271"]["in_expected"]
    assert west["PO10471"]["notice_doc"] == "DOC-004"


# ---------------------------------------------------------------------------
# C. Safety stock and source protection
# ---------------------------------------------------------------------------

def test_safety_stock_formula():
    # 1.65 x 10 x sqrt(5) = 36.89 -> rounded up to 37
    assert safety_stock(10.0) == 37
    assert safety_stock(0.0) == 0 and safety_stock(float("nan")) == 0


def _state(wid, on_hand, ss=20, stress=100, commits=0.0, demand_day=10.0, receipts=None, deadline=None):
    demand = [demand_day] * 7
    rec = receipts or [0.0] * 7
    com = [0.0] * 6 + [commits]
    return WarehouseState(warehouse_id=wid, on_hand=on_hand, safety_stock=ss, stress_demand_7d=stress,
                          commitments_total=commits, commitment_deadline=deadline,
                          expected=project_stock(on_hand, DATES, demand, rec, com),
                          dates=DATES, demand=demand, expected_receipts=rec, commitments=com)


def test_source_surplus_protects_stress_demand_commitments_and_safety_stock():
    s = _state("WH-NORTH", on_hand=500, ss=30, stress=200, commits=50)
    assert source_surplus(s) == 500 - 200 - 50 - 30
    assert source_surplus(_state("WH-NORTH", on_hand=100, ss=30, stress=200)) == 0  # never negative


def test_transfer_never_takes_source_below_safety_stock():
    src = _state("WH-NORTH", on_hand=300, ss=30, stress=150)        # surplus 120
    dst = _state("WH-WEST", on_hand=20, ss=25, demand_day=30)        # ends at -190 -> needs 215
    recs = plan_transfers("PX", [src, dst], _docs(), AS_OF, H_END)
    moved = sum(r["quantity"] for r in recs if r["from_warehouse"] == "WH-NORTH")
    assert moved == 120                                              # capped at surplus
    assert recs[0]["source_end_after_stress"] >= 30
    assert recs[0]["status"] == "partial"                            # need not fully covered


# ---------------------------------------------------------------------------
# D. Transfer feasibility
# ---------------------------------------------------------------------------

def _docs():
    return pd.DataFrame({"Document_ID": ["DOC-001", "DOC-007", "DOC-008", "DOC-020"],
                         "is_current": [True, True, True, True]})


def test_recommended_transfer_restores_safety_stock():
    src = _state("WH-NORTH", on_hand=1000, ss=30, stress=200)
    dst = _state("WH-WEST", on_hand=80, ss=25, demand_day=10)        # ends at 10 -> needs 15
    [rec] = plan_transfers("PX", [src, dst], _docs(), AS_OF, H_END)
    assert rec["status"] == "recommended" and rec["quantity"] == destination_need(dst) == 15
    assert rec["destination_end_after"] == pytest.approx(25)          # back to safety stock
    assert rec["arrival_date"] == "2026-10-04"                        # 29 Sep dispatch + 5 days
    assert all(c["passed"] for c in rec["checks"])
    assert {n["doc"] for n in rec["policy_notes"]} >= {"DOC-001", "DOC-007"}


def test_transfer_arriving_after_stockout_is_partial():
    src = _state("WH-NORTH", on_hand=1000)
    dst = _state("WH-WEST", on_hand=15, ss=10, demand_day=10)       # runs out on day 2
    [rec] = plan_transfers("PX", [src, dst], _docs(), AS_OF, H_END)
    assert rec["status"] == "partial"
    assert rec["unmet_before_arrival"] > 0
    assert not next(c for c in rec["checks"] if c["check"] == "Arrives before stockout")["passed"]


def test_transfer_after_customer_deadline_is_not_feasible():
    src = _state("WH-NORTH", on_hand=1000)
    dst = _state("WH-WEST", on_hand=100, ss=10, commits=60, deadline="2026-10-02")  # due before 10-04 arrival
    [rec] = plan_transfers("PX", [src, dst], _docs(), AS_OF, H_END)
    assert rec["status"] == "not_feasible"


def test_no_transfer_when_it_would_only_move_the_shortage():
    a = _state("WH-NORTH", on_hand=120, ss=20, stress=110)           # surplus 0
    b = _state("WH-WEST", on_hand=10, ss=20, demand_day=10)          # needs stock
    [rec] = plan_transfers("PX", [a, b], _docs(), AS_OF, H_END)
    assert rec["status"] == "no_source" and rec["quantity"] == 0


def test_weekend_arrival_at_south_cites_doc_008():
    src = _state("WH-NORTH", on_hand=1000)
    dst = _state("WH-SOUTH", on_hand=80, ss=25)
    [rec] = plan_transfers("PX", [src, dst], _docs(), AS_OF, H_END)
    note = next(n for n in rec["policy_notes"] if n["doc"] == "DOC-008")
    assert "Sunday" in note["note"] and "advance coordination" in note["note"]


def test_superseded_policy_is_not_cited():
    docs = _docs()
    docs.loc[docs["Document_ID"] == "DOC-007", "is_current"] = False
    [rec] = plan_transfers("PX", [_state("WH-NORTH", 1000), _state("WH-WEST", 80, ss=25)], docs, AS_OF, H_END)
    assert "DOC-007" not in {n["doc"] for n in rec["policy_notes"]}


# ---------------------------------------------------------------------------
# E. Customer commitments
# ---------------------------------------------------------------------------

def test_commitments_default_to_zero(default_run):
    assert default_run["commitments"] == []
    assert all(s["commitments_7d"] == 0 for s in default_run["series"])


def test_commitment_reduces_available_stock_one_for_one(bundle, fc, default_run):
    run = run_shortage(bundle, fc, commitments=[{"product_id": "P101", "warehouse_id": "WH-WEST", "quantity": 150}])
    before, after = _series(default_run, "P101", "WH-WEST"), _series(run, "P101", "WH-WEST")
    assert after["projected_available"] == pytest.approx(before["projected_available"] - 150)
    assert after["risk_level"] == "high" and after["projected_shortfall"] == pytest.approx(50)
    # ...and triggers a NORTH -> WEST transfer that keeps NORTH protected.
    [t] = [t for t in run["transfers"] if t["product_id"] == "P101"]
    assert (t["from_warehouse"], t["to_warehouse"], t["status"]) == ("WH-NORTH", "WH-WEST", "recommended")
    assert t["quantity"] == 83 and t["destination_end_after"] >= t["destination_safety_stock"]


def test_commitment_validation(bundle):
    with pytest.raises(ValueError):
        normalize_commitments([{"product_id": "P999", "warehouse_id": "WH-WEST", "quantity": 1}], bundle, DATES)
    with pytest.raises(ValueError):
        normalize_commitments([{"product_id": "P101", "warehouse_id": "WH-WEST", "quantity": 1,
                                "due_date": "2026-12-01"}], bundle, DATES)
    with pytest.raises(ValueError):
        normalize_commitments([{"product_id": "P101", "warehouse_id": "WH-WEST", "quantity": -1}], bundle, DATES)
    ok = normalize_commitments([{"product_id": "p101", "warehouse_id": "wh-west", "quantity": 10},
                                {"product_id": "P101", "warehouse_id": "WH-WEST", "quantity": 0}], bundle, DATES)
    assert len(ok) == 1 and ok[0]["due_date"] == DATES[-1]   # zero dropped; default due date = horizon end


# ---------------------------------------------------------------------------
# F. Edge cases
# ---------------------------------------------------------------------------

def test_negative_recorded_stock_is_clipped_and_reported(bundle, fc):
    d = bundle.demand.copy()
    mask = (d["Date"] == bundle.as_of_date) & (d["Product_ID"] == "P102") & (d["Warehouse_ID"] == "WH-WEST")
    d.loc[mask, "Closing_Stock"] = -40
    run = run_shortage(replace(bundle, demand=d), fc)
    assert _series(run, "P102", "WH-WEST")["on_hand"] == 0
    assert any("negative" in w for w in run["data_warnings"])


def test_zero_demand_edge_case():
    assert days_of_cover(100, 0, 0) is None                  # unlimited cover, not a division error
    zero = project_stock(0, DATES, [0] * 7, [0] * 7, [0] * 7)
    assert zero.shortfall == 0 and zero.stockout_date is None
    level, _ = classify_risk(zero, zero, zero, safety_stock_units=0, upper_band_extra=0)
    assert level == "low"


def test_risk_ladder():
    short = project_stock(10, DATES, [10] * 7, [0] * 7, [0] * 7)       # short by 60
    fine = project_stock(500, DATES, [10] * 7, [0] * 7, [0] * 7)
    assert classify_risk(short, short, short, 20, 0)[0] == "critical"
    assert classify_risk(short, short, fine, 20, 0)[0] == "high"
    assert classify_risk(short, fine, fine, 20, 0)[0] == "medium"
    assert classify_risk(fine, fine, fine, 20, 0)[0] == "low"


# ---------------------------------------------------------------------------
# G. Real-data rankings (demo facts)
# ---------------------------------------------------------------------------

def test_two_rankings_identify_different_products(default_run):
    r = default_run["rankings"]
    assert r["absolute_products"][0]["product_id"] == "P108"     # chronic: zero stock, no open POs
    assert r["emerging_products"][0]["product_id"] == "P101"     # surge + delay notice + deadline
    assert r["emerging_products"][0]["top_location"] == "WH-WEST"


def test_p101_uses_phase3_demand(default_run):
    totals = {k: sum(_series(default_run, "P101", w)["demand"][k] for w in ("WH-NORTH", "WH-SOUTH", "WH-WEST"))
              for k in ("base_7d", "planning_7d")}
    assert totals["base_7d"] == pytest.approx(623, abs=1)
    assert totals["planning_7d"] == pytest.approx(759, abs=1)


def test_whole_unit_rounding_is_symmetric():
    # Same quantity must display identically as a shortfall (+) and as negative stock (-).
    from app.engines.shortage.calculations import whole
    assert whole(118.5) == 119 and whole(-118.5) == -119
    assert whole(118.4) == 118 and whole(0.5) == 1 and whole(0) == 0
