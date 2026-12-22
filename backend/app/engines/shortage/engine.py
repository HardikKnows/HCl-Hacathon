"""
Inventory shortage intelligence engine (Engine 2).

WHAT IT ANSWERS
---------------
"Where will supply not cover demand in the next 7 days, how sure are we,
and what can we do about it?"

INPUTS (all already computed elsewhere, nothing re-estimated here)
------------------------------------------------------------------
* Physical stock on hand: Closing_Stock on the as-of date (loader).
* Demand: daily BASE forecast and PLANNING forecast plus 80% bands (Engine 1).
  The planning forecast is the primary stress case: it equals the base
  forecast except for surging series (only P101), where it assumes the
  surge continues. Both are always reported side by side.
* Supply: pending POs classified into categories (supply.py).
* Customer commitments: PLANNER INPUT, default zero. The dataset has no
  order quantity (DOC-012 states none), so we never invent one.

PER PRODUCT x WAREHOUSE OUTPUT
------------------------------
on_hand, base / planning demand, commitments, safety stock, receipts by
category, three scenario projections (confirmed / expected / best case),
days of cover, risk level with reasons, and an emerging-risk triage score
with its drivers.

TWO SEPARATE RANKINGS (they need not name the same product)
-----------------------------------------------------------
1. LARGEST ABSOLUTE SHORTFALL: units short in the EXPECTED scenario. This
   surfaces chronic problems (e.g. P108: zero stock everywhere, no open POs).
2. MOST URGENT EMERGING RISK: a transparent triage score built from CHANGE
   signals (surge, new supplier delay notice, deadline-bound customer order,
   thin cover, stuck supply). This surfaces new problems that need a decision
   now (e.g. P101). It is a ranking aid, not a probability.
"""

from __future__ import annotations

import pandas as pd

from app.core import config
from app.data.loader import DataBundle
from app.engines.forecasting.engine import SEP, ForecastResult
from app.engines.shortage.calculations import (
    RISK_ORDER,
    classify_risk,
    days_of_cover,
    project_stock,
    safety_stock,
    whole,
)
from app.engines.shortage.supply import active_delay_notices, classify_pending_pos
from app.engines.shortage.transfers import WarehouseState, plan_transfers
from app.engines.supplier_risk.performance import supplier_reliability

DEMAND_BASES = ("planning", "base")


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------

def normalize_commitments(raw: list[dict] | None, bundle: DataBundle,
                          horizon_dates: list[str]) -> list[dict]:
    """
    Validate planner-entered customer commitments.

    Each commitment: {product_id, warehouse_id, quantity, due_date (optional),
    label (optional)}. due_date defaults to the last day of the horizon
    ("due within seven days"). Zero quantities are dropped. Invalid input
    raises ValueError, which the API returns as HTTP 400.

    ASSUMPTION shown to the planner: a commitment is treated as demand IN
    ADDITION to the forecast. If the order is already part of the normal daily
    order stream, enter only the extra quantity, otherwise it is counted twice.
    """
    out = []
    for c in raw or []:
        pid = str(c.get("product_id", "")).upper()
        wid = str(c.get("warehouse_id", "")).upper()
        qty = float(c.get("quantity", 0) or 0)
        due = c.get("due_date") or horizon_dates[-1]
        if pid not in bundle.products:
            raise ValueError(f"Commitment has unknown product_id '{pid}'")
        if wid not in bundle.warehouses:
            raise ValueError(f"Commitment has unknown warehouse_id '{wid}'")
        if qty < 0:
            raise ValueError("Commitment quantity cannot be negative")
        if due not in horizon_dates:
            raise ValueError(f"Commitment due_date {due} must fall within the horizon "
                             f"{horizon_dates[0]} to {horizon_dates[-1]}")
        if qty > 0:
            out.append({"product_id": pid, "warehouse_id": wid, "quantity": qty,
                        "due_date": due, "label": c.get("label") or "Planner-entered commitment"})
    return out


def _priority_memo_products(documents: pd.DataFrame) -> dict[str, list[str]]:
    """
    Products with a CURRENT operations memo about a priority customer order.
    For this workbook: {"P101": ["DOC-012"]}. Quantity is NOT stated in the memo.
    """
    current = documents[documents["is_current"] & documents["Document_Type"].eq("Operations Memo")]
    found: dict[str, list[str]] = {}
    for _, d in current.iterrows():
        if "priority customer" in d["Document_Text"].lower():
            for p in d["products"]:
                found.setdefault(p, []).append(d["Document_ID"])
    return found


def _receipt_series(pos: pd.DataFrame, dates: list[str], flag: str, date_col: str, qty_col: str) -> list[float]:
    """Daily receipts for one series: sum of PO quantities arriving on each date."""
    daily = {d: 0.0 for d in dates}
    for _, po in pos[pos[flag]].iterrows():
        day = pd.Timestamp(po[date_col]).date().isoformat()
        if day in daily:  # only receipts that land inside the horizon
            daily[day] += float(po[qty_col])
    return [daily[d] for d in dates]


# ---------------------------------------------------------------------------
# Emerging-risk triage score
# ---------------------------------------------------------------------------

def emerging_drivers(*, is_surging: bool, surge_ratio: float, notices: list, memo_docs: list[str],
                     planner_commitments: list[dict], cover: float | None,
                     stuck_pos: pd.DataFrame, location: str = "") -> tuple[int, list[dict]]:
    """
    Score CHANGE signals that make a location urgent this week.

    Points (each driver cites its evidence):
        +3  demand surge detected (Engine 1)
        +3  current supplier delay notice for this product
        +2  deadline-bound priority customer order (memo or planner input)
        +3 / +2 / +1  days of cover < 7 / < 12 / < 21
        +1  pending supply for this location is overdue, unconfirmed or under a notice

    Exposure gate: if physical stock covers 21+ days (or there is no demand),
    the score is 0, because the risk will not materialise at this location next week.
    The drivers are still listed so the planner sees them.
    """
    drivers: list[dict] = []
    if is_surging:
        drivers.append({"driver": "Demand surge", "points": 3, "sources": ["Engine 1"],
                        "evidence": f"{location} orders over the last 7 days are {surge_ratio - 1:+.0%} vs the prior "
                                    "28-day average."})
    for n in notices:
        window = (f" by {n.delay_min_days}–{n.delay_max_days} days" if n.delay_min_days is not None else "")
        drivers.append({"driver": "Supplier delay notice", "points": 3, "sources": [n.doc_id] + n.related_docs,
                        "evidence": (f"{n.doc_id}: {', '.join(n.suppliers)} shipments may be delayed{window}"
                                     f"{' (provisional, dates not confirmed)' if n.provisional else ''}.")})
        break  # one notice is enough to score; others are still cited in sources
    if memo_docs or planner_commitments:
        parts = []
        if memo_docs:
            parts.append(f"{', '.join(memo_docs)}: priority customer order due within 7 days (quantity not stated)")
        for c in planner_commitments:
            parts.append(f"planner entered {whole(c['quantity'])} units due {c['due_date']}")
        drivers.append({"driver": "Customer deadline", "points": 2,
                        "sources": memo_docs + (["Planner input"] if planner_commitments else []),
                        "evidence": "; ".join(parts) + "."})
    if cover is not None:
        if cover < config.COVER_CRITICAL_DAYS:
            pts = 3
        elif cover < config.COVER_TIGHT_DAYS:
            pts = 2
        elif cover < config.COVER_WATCH_DAYS:
            pts = 1
        else:
            pts = 0
        if pts:
            drivers.append({"driver": "Thin cover", "points": pts, "sources": ["Engine 2"],
                            "evidence": f"Physical stock at {location} lasts about {cover:.1f} days at the "
                                        "planning demand rate."})
    if len(stuck_pos):
        ids = ", ".join(f"{r.PO_ID} ({r.Ordered_Units} u, {r.category})" for r in stuck_pos.itertuples())
        drivers.append({"driver": "Uncertain inbound supply", "points": 1, "sources": ["Supplier_Deliveries"],
                        "evidence": f"Pending supply is not reliable: {ids}."})

    gated = cover is None or cover >= config.COVER_WATCH_DAYS
    score = 0 if gated else sum(d["points"] for d in drivers)
    return score, drivers


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def run_shortage(bundle: DataBundle, fc: ForecastResult, commitments: list[dict] | None = None,
                 demand_basis: str = "planning") -> dict:
    """
    Run the full shortage analysis.

    Args:
        bundle:       cleaned data (loader).
        fc:           forecasting result (Engine 1).
        commitments:  planner-entered customer commitments (default none).
        demand_basis: "planning" (default, primary stress case) or "base".

    Returns a JSON-ready dict (see schemas/shortage.py for the structure).
    """
    if demand_basis not in DEMAND_BASES:
        raise ValueError(f"demand_basis must be one of {DEMAND_BASES}")

    as_of = bundle.as_of_date
    horizon_end = as_of + pd.Timedelta(days=fc.horizon)
    dates = [(as_of + pd.Timedelta(days=i)).date().isoformat() for i in range(1, fc.horizon + 1)]
    commitments = normalize_commitments(commitments, bundle, dates)

    # --- Shared inputs ----------------------------------------------------
    reliability = supplier_reliability(bundle.deliveries)
    notices = active_delay_notices(bundle.documents)
    pos = classify_pending_pos(bundle.deliveries, notices, reliability, as_of, horizon_end)
    memo_products = _priority_memo_products(bundle.documents)

    demand = bundle.demand
    today = demand[demand["Date"] == as_of].set_index(["Product_ID", "Warehouse_ID"])
    sigma_window = demand[demand["Date"] > as_of - pd.Timedelta(days=config.SAFETY_STOCK_SIGMA_WINDOW_DAYS)]
    sigma = sigma_window.groupby(["Product_ID", "Warehouse_ID"])["demand_qty"].std()

    daily_fc = fc.daily.copy()
    daily_fc["date_iso"] = daily_fc["date"].dt.strftime("%Y-%m-%d")
    weekly = fc.weekly.set_index("series")

    data_warnings: list[str] = []
    series_out: list[dict] = []
    states_by_product: dict[str, list[WarehouseState]] = {}

    for series_key, w in weekly.iterrows():
        pid, wid = series_key.split(SEP)

        # --- Physical stock (CONFIRMED) ------------------------------------
        recorded = float(today.loc[(pid, wid), "Closing_Stock"])
        on_hand = max(recorded, 0.0)  # negative stock is a data error: treat as 0 and warn
        if recorded < 0:
            data_warnings.append(f"{pid} {wid}: recorded stock {whole(recorded)} is negative; treated as 0.")

        # --- Demand (BASE and PLANNING, from Engine 1) ----------------------
        f = daily_fc[daily_fc["series"] == series_key].set_index("date_iso").reindex(dates)
        base_daily = f["forecast"].fillna(0).tolist()
        plan_daily = f["planning"].fillna(0).tolist()
        used_daily = plan_daily if demand_basis == "planning" else base_daily
        used_7d = sum(used_daily)
        used_upper_7d = w["planning_7d_upper"] if demand_basis == "planning" else w["forecast_7d_upper"]
        upper_extra = max(float(used_upper_7d) - used_7d, 0.0)

        # --- Customer commitments (planner input) ---------------------------
        my_commits = [c for c in commitments if c["product_id"] == pid and c["warehouse_id"] == wid]
        commit_daily = [sum(c["quantity"] for c in my_commits if c["due_date"] == d) for d in dates]
        commit_total = sum(commit_daily)

        # --- Supply by scenario ---------------------------------------------
        my_pos = pos[(pos["Product_ID"] == pid) & (pos["Warehouse_ID"] == wid)]
        zero = [0.0] * len(dates)
        exp_receipts = _receipt_series(my_pos, dates, "in_expected", "expected_arrival", "expected_qty")
        best_receipts = _receipt_series(my_pos, dates, "in_best_case", "best_arrival", "best_qty")

        confirmed = project_stock(on_hand, dates, used_daily, zero, commit_daily)
        expected = project_stock(on_hand, dates, used_daily, exp_receipts, commit_daily)
        best = project_stock(on_hand, dates, used_daily, best_receipts, commit_daily)

        # --- Safety stock, cover, risk ----------------------------------------
        sigma_val = float(sigma.get((pid, wid), float("nan")))
        ss = safety_stock(sigma_val)
        avg_daily = used_7d / len(dates) if dates else 0.0
        cover = days_of_cover(on_hand, commit_total, avg_daily)
        level, reasons = classify_risk(confirmed, expected, best, ss, upper_extra)

        stuck = my_pos[my_pos["category"].isin(["overdue", "unconfirmed", "notice_affected"])]
        product_notices = [n for n in notices if pid in n.products]
        score, drivers = emerging_drivers(
            is_surging=bool(w["is_surging"]), surge_ratio=float(w["surge_ratio"]),
            notices=product_notices, memo_docs=memo_products.get(pid, []),
            planner_commitments=my_commits, cover=cover, stuck_pos=stuck, location=f"{pid} {wid}",
        )
        if w["stockout_days_28"] > 0:
            reasons.append(f"{int(w['stockout_days_28'])} stockout day(s) in the last 28 days: "
                           "a recurring supply gap, and history may understate demand.")

        series_out.append({
            "product_id": pid, "warehouse_id": wid,
            "on_hand": round(on_hand, 1),
            "demand": {
                "basis": demand_basis,
                "base_7d": round(float(w["forecast_7d"]), 1),
                "base_7d_lower": round(float(w["forecast_7d_lower"]), 1),
                "base_7d_upper": round(float(w["forecast_7d_upper"]), 1),
                "planning_7d": round(float(w["planning_7d"]), 1),
                "planning_7d_upper": round(float(w["planning_7d_upper"]), 1),
                "used_7d": round(used_7d, 1),
                "used_7d_upper": round(float(used_upper_7d), 1),
                "is_surging": bool(w["is_surging"]),
                "surge_ratio": round(float(w["surge_ratio"]), 3),
            },
            "commitments_7d": round(commit_total, 1),
            "commitments": my_commits,
            "safety_stock": ss,
            "safety_stock_sigma": round(sigma_val, 2) if pd.notna(sigma_val) else None,
            "receipts": {
                "expected_7d": round(sum(exp_receipts), 1),
                "best_case_7d": round(sum(best_receipts), 1),
                "uncertain_7d": round(sum(best_receipts) - sum(exp_receipts), 1),
                "purchase_orders": [_po_dict(r) for _, r in my_pos.iterrows()],
            },
            "scenarios": {
                "confirmed": confirmed.to_dict(),
                "expected": expected.to_dict(),
                "best_case": best.to_dict(),
            },
            "projected_available": round(expected.end_stock, 1),
            "projected_shortfall": round(expected.shortfall, 1),
            "days_of_cover": round(cover, 1) if cover is not None else None,
            "risk_level": level,
            "risk_reasons": reasons,
            "emerging_score": score,
            "emerging_drivers": drivers,
            "stockout_days_28": int(w["stockout_days_28"]),
        })
        states_by_product.setdefault(pid, []).append(WarehouseState(
            warehouse_id=wid, on_hand=on_hand, safety_stock=ss,
            stress_demand_7d=float(w["planning_7d_upper"]),  # always protect sources against the stress case
            commitments_total=commit_total,
            commitment_deadline=min((c["due_date"] for c in my_commits), default=None),
            expected=expected, dates=dates, demand=used_daily,
            expected_receipts=exp_receipts, commitments=commit_daily,
        ))

    # --- Transfers (per product) ------------------------------------------
    transfers: list[dict] = []
    for pid, states in states_by_product.items():
        transfers.extend(plan_transfers(pid, states, bundle.documents, as_of, horizon_end))

    return {
        "as_of_date": as_of.date().isoformat(),
        "horizon_start": dates[0],
        "horizon_end": dates[-1],
        "demand_basis": demand_basis,
        "commitments": commitments,
        "series": series_out,
        "rankings": _rankings(series_out),
        "transfers": transfers,
        "delay_notices": [{"doc_id": n.doc_id, "title": n.title, "effective_date": n.effective_date,
                           "suppliers": n.suppliers, "products": n.products,
                           "delay_min_days": n.delay_min_days, "delay_max_days": n.delay_max_days,
                           "provisional": n.provisional, "related_docs": n.related_docs, "text": n.text}
                          for n in notices],
        "assumptions": assumptions(demand_basis),
        "data_warnings": data_warnings,
    }


def _po_dict(r: pd.Series) -> dict:
    """JSON-friendly view of one classified PO."""
    def iso(x):
        return None if pd.isna(x) else pd.Timestamp(x).date().isoformat()
    return {
        "po_id": r["PO_ID"], "supplier_id": r["Supplier_ID"], "status": r["Delivery_Status"],
        "promised_date": iso(r["Promised_Date"]), "ordered_units": int(r["Ordered_Units"]),
        # pandas stores a missing notice as NaN; JSON needs null.
        "category": r["category"], "reason": r["reason"],
        "notice_doc": None if pd.isna(r["notice_doc"]) else r["notice_doc"],
        "in_expected": bool(r["in_expected"]), "expected_arrival": iso(r["expected_arrival"]),
        "expected_qty": int(r["expected_qty"]), "in_best_case": bool(r["in_best_case"]),
        "best_arrival": iso(r["best_arrival"]), "best_qty": int(r["best_qty"]),
    }


def _rankings(series: list[dict]) -> dict:
    """Build the two separate rankings, at location and product level."""
    short = [s for s in series if s["projected_shortfall"] > 0]
    absolute_series = sorted(short, key=lambda s: (-s["projected_shortfall"],
                                                   -s["scenarios"]["best_case"]["shortfall"]))
    by_product: dict[str, dict] = {}
    for s in series:
        p = by_product.setdefault(s["product_id"], {"product_id": s["product_id"], "shortfall": 0.0,
                                                    "best_case_shortfall": 0.0, "locations": [],
                                                    "emerging_score": 0, "top_location": None,
                                                    "min_cover": None, "worst_risk": "low"})
        p["shortfall"] += s["projected_shortfall"]
        p["best_case_shortfall"] += s["scenarios"]["best_case"]["shortfall"]
        if s["projected_shortfall"] > 0:
            p["locations"].append(s["warehouse_id"])
        if s["emerging_score"] > p["emerging_score"]:
            p["emerging_score"], p["top_location"] = s["emerging_score"], s["warehouse_id"]
        if s["days_of_cover"] is not None and (p["min_cover"] is None or s["days_of_cover"] < p["min_cover"]):
            p["min_cover"] = s["days_of_cover"]
        if RISK_ORDER[s["risk_level"]] > RISK_ORDER[p["worst_risk"]]:
            p["worst_risk"] = s["risk_level"]

    def row(s):
        return {"product_id": s["product_id"], "warehouse_id": s["warehouse_id"],
                "shortfall": s["projected_shortfall"],
                "best_case_shortfall": s["scenarios"]["best_case"]["shortfall"],
                "risk_level": s["risk_level"], "days_of_cover": s["days_of_cover"],
                "emerging_score": s["emerging_score"],
                "drivers": [d["driver"] for d in s["emerging_drivers"]]}

    emerging_series = sorted([s for s in series if s["emerging_score"] > 0],
                             key=lambda s: (-s["emerging_score"], s["days_of_cover"] or 0))
    products = list(by_product.values())
    for p in products:
        p["shortfall"] = round(p["shortfall"], 1)
        p["best_case_shortfall"] = round(p["best_case_shortfall"], 1)
    return {
        "absolute_series": [row(s) for s in absolute_series],
        "absolute_products": sorted([p for p in products if p["shortfall"] > 0], key=lambda p: -p["shortfall"]),
        "emerging_series": [row(s) for s in emerging_series],
        "emerging_products": sorted([p for p in products if p["emerging_score"] > 0],
                                    key=lambda p: (-p["emerging_score"], p["min_cover"] or 0)),
    }


def assumptions(demand_basis: str) -> list[str]:
    """Every assumption behind the numbers, shown on the Inventory page."""
    return [
        f"As-of date is the last day in the data; the horizon is the next {config.FORECAST_HORIZON_DAYS} days.",
        ("Demand = PLANNING forecast (base forecast, but surging series assume the last 7 days' level "
         "persists)." if demand_basis == "planning" else "Demand = BASE forecast from the selected model."),
        "Forecasts are estimates with an 80% band, not guaranteed demand.",
        (f"Safety stock = {config.SAFETY_STOCK_Z} x daily demand std (last "
         f"{config.SAFETY_STOCK_SIGMA_WINDOW_DAYS} days) x sqrt({config.SAFETY_STOCK_PROTECTION_DAYS}); "
         "no safety-stock values are given in the data."),
        "CONFIRMED = physical stock only. EXPECTED adds open POs expected inside the horizon, timed with "
        "the supplier's average delay and scaled by its fill rate. BEST CASE adds overdue, unconfirmed "
        "and delay-noticed POs, in full, as early as possible.",
        "POs covered by a current supplier delay notice (e.g. DOC-004) are excluded from EXPECTED.",
        "Delivered POs are not counted again (their goods are already in stock). The workbook's inventory "
        "receipts do not match PO deliveries, so this cannot be cross-checked.",
        "Customer commitments default to zero: the priority order quantity is not in the data (DOC-012). "
        "Commitments are treated as additional to forecast demand.",
        (f"Transfers: dispatched {config.TRANSFER_DISPATCH_DELAY_DAYS} day after approval, "
         f"{config.TRANSFER_LEAD_TIME_DAYS} calendar days in transit (DOC-001; DOC-013's 2-day rule is "
         "superseded). Sources keep their stress demand, commitments and safety stock (DOC-007)."),
        "Inventory history shows a weekly replenishment pattern that is not linked to any PO; it is not "
        "counted as future supply because nothing in the data confirms it.",
    ]
