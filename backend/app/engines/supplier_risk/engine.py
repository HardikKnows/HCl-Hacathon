"""
Supplier risk intelligence engine (Engine 3).

WHAT IT ANSWERS
---------------
1. How reliable is each supplier?           -> scorecard (run_supplier_risk)
2. What are suppliers telling us right now? -> alerts from current notices
3. Where do the data and documents disagree? -> contradiction checks
4. For one product, who else could supply it, at what price, and could it
   arrive before the customer deadline?      -> compare_suppliers
5. What should the planner do about it?     -> evidence-backed recommendations

SEPARATION OF FACTS, ESTIMATES AND ASSUMPTIONS
----------------------------------------------
Every recommendation lists its evidence, and each evidence item is tagged:
    fact        read directly from the workbook (a PO, a notice, a price)
    estimate    calculated by our engines (an arrival date from lead times)
    assumption  a stated modelling choice (order placed tomorrow, no holidays)
Actions that the documents say need human sign-off are flagged
requires_approval=True (DOC-017: premium purchases and customer-commitment
changes "require authorized human approval").

HOW IT CONNECTS
---------------
Uses the same supplier KPIs as Engine 2 (performance.py), reads documents via
notices.py, and optionally takes the shortage result from Engine 2 so its
recommendations know which warehouses have surplus.
"""

from __future__ import annotations

import math

import pandas as pd

from app.core import config
from app.data.loader import DataBundle
from app.engines.supplier_risk.notices import doc_brief, supplier_documents
from app.engines.supplier_risk.performance import (
    fleet_metrics,
    product_supplier_metrics,
    standard_costs,
    supplier_scorecard_metrics,
)
import re

from app.utils.text import add_working_days

_DOC_ID_RE = re.compile(r"DOC-\d{3}")


def _doc_ids(notes: list[str]) -> set[str]:
    """Document IDs mentioned in a list of note strings (for a recommendation's sources)."""
    return {m for n in notes for m in _DOC_ID_RE.findall(n)}

SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}


def _iso(ts) -> str | None:
    return None if ts is None or pd.isna(ts) else pd.Timestamp(ts).date().isoformat()


def _r(x, nd=3):
    """Round floats for JSON; keep None for missing values."""
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), nd)


# ---------------------------------------------------------------------------
# 1-3. Scorecard, alerts, contradictions
# ---------------------------------------------------------------------------

def _risk_points(m: pd.Series, fleet: dict, current_docs: pd.DataFrame) -> tuple[int, list[dict]]:
    """
    Transparent supplier risk score: document signals + performance signals.
    Each item = {points, reason, source}. See config.py for the thresholds.
    """
    items: list[dict] = []
    seen: set[str] = set()
    for _, d in current_docs.iterrows():
        for s in d["signals"]:
            if s["points"] and s["key"] not in seen:  # count each signal type once per supplier
                seen.add(s["key"])
                items.append({"points": s["points"], "source": d["Document_ID"],
                              "reason": f"{s['label']}: {d['Title']} ({d['Document_ID']})."})
    if m["on_time_rate"] <= fleet["on_time_rate"] - config.SUPPLIER_ON_TIME_GAP:
        items.append({"points": 1, "source": "Supplier_Deliveries", "reason":
                      f"On-time rate {m['on_time_rate']:.0%} vs {fleet['on_time_rate']:.0%} across all suppliers."})
    if m["p90_delay_days"] >= config.SUPPLIER_TAIL_DELAY_DAYS:
        items.append({"points": 1, "source": "Supplier_Deliveries", "reason":
                      f"Tail risk: 1 in 10 deliveries is {m['p90_delay_days']:.0f}+ days late "
                      f"(worst {m['max_delay_days']:.0f} days)."})
    if m["unit_fill_rate"] <= fleet["unit_fill_rate"] - config.SUPPLIER_FILL_GAP:
        items.append({"points": 1, "source": "Supplier_Deliveries", "reason":
                      f"Fill rate {m['unit_fill_rate']:.1%} vs {fleet['unit_fill_rate']:.1%} across all suppliers."})
    if m["overdue_pos"] >= config.SUPPLIER_STUCK_PO_COUNT:
        items.append({"points": 1, "source": "Supplier_Deliveries", "reason":
                      f"{int(m['overdue_pos'])} open POs ({int(m['overdue_units'])} units) are past their promised date."})
    if m["unconfirmed_pos"] >= config.SUPPLIER_STUCK_PO_COUNT:
        items.append({"points": 1, "source": "Supplier_Deliveries", "reason":
                      f"{int(m['unconfirmed_pos'])} POs ({int(m['unconfirmed_units'])} units) are still 'Unconfirmed'."})
    if _trend(m) == "deteriorating":
        items.append({"points": 1, "source": "Supplier_Deliveries", "reason":
                      f"On-time rate fell to {m['recent_on_time_rate']:.0%} in the last "
                      f"{config.SUPPLIER_TREND_WINDOW_DAYS} days from {m['prior_on_time_rate']:.0%} before."})
    return sum(i["points"] for i in items), items


def _trend(m: pd.Series) -> str:
    """'improving' / 'deteriorating' / 'stable' from recent vs prior on-time rate."""
    if pd.isna(m["recent_on_time_rate"]) or pd.isna(m["prior_on_time_rate"]):
        return "insufficient data"
    delta = m["recent_on_time_rate"] - m["prior_on_time_rate"]
    if delta <= -config.SUPPLIER_TREND_MIN_CHANGE:
        return "deteriorating"
    if delta >= config.SUPPLIER_TREND_MIN_CHANGE:
        return "improving"
    return "stable"


def _level(points: int) -> str:
    if points >= config.SUPPLIER_RISK_HIGH:
        return "high"
    return "medium" if points >= config.SUPPLIER_RISK_MEDIUM else "low"


def run_supplier_risk(bundle: DataBundle) -> dict:
    """Build the supplier scorecard, alerts and contradiction checks."""
    as_of = bundle.as_of_date
    dl = bundle.deliveries
    metrics = supplier_scorecard_metrics(dl, as_of, config.SUPPLIER_TREND_WINDOW_DAYS)
    fleet = fleet_metrics(dl)
    docs = supplier_documents(bundle.documents)

    suppliers, alerts = [], []
    for sid, m in metrics.iterrows():
        mine = docs[docs["supplier"] == sid] if len(docs) else docs
        current = mine[mine["is_current"]] if len(mine) else mine
        history = mine[~mine["is_current"]] if len(mine) else mine
        points, items = _risk_points(m, fleet, current)
        suppliers.append({
            "supplier_id": sid,
            "pos_total": int(m["pos_total"]), "delivered_pos": int(m["delivered_pos"]),
            "late_pos": int(m["late_pos"]),
            "on_time_rate": _r(m["on_time_rate"]), "avg_delay_days": _r(m["avg_delay_days"], 2),
            "avg_delay_when_late": _r(m["avg_delay_when_late"], 2),
            "p90_delay_days": _r(m["p90_delay_days"], 1), "max_delay_days": _r(m["max_delay_days"], 1),
            "unit_fill_rate": _r(m["unit_fill_rate"]), "full_fill_share": _r(m["full_fill_share"]),
            "avg_lead_days": _r(m["avg_lead_days"], 2), "median_lead_days": _r(m["median_lead_days"], 1),
            "p10_lead_days": _r(m["p10_lead_days"], 1), "p90_lead_days": _r(m["p90_lead_days"], 1),
            "avg_promised_lead_days": _r(m["avg_promised_lead_days"], 2),
            "lead_overrun_days": _r(m["lead_overrun_days"], 2),
            "cost_index": _r(m["cost_index"]),
            "open_pos": int(m["open_pos"]), "open_units": int(m["open_units"]),
            "overdue_pos": int(m["overdue_pos"]), "overdue_units": int(m["overdue_units"]),
            "unconfirmed_pos": int(m["unconfirmed_pos"]), "unconfirmed_units": int(m["unconfirmed_units"]),
            "recent_on_time_rate": _r(m["recent_on_time_rate"]), "recent_n": int(m["recent_n"]),
            "prior_on_time_rate": _r(m["prior_on_time_rate"]), "prior_n": int(m["prior_n"]),
            "trend": _trend(m),
            "risk_points": points, "risk_level": _level(points), "risk_items": items,
            "current_documents": [doc_brief(r) for _, r in current.iterrows()],
            "superseded_documents": [doc_brief(r) for _, r in history.iterrows()],
        })
        alerts.extend(_supplier_alerts(sid, m, current, dl, as_of))

    alerts.sort(key=lambda a: (SEVERITY_ORDER[a["severity"]], a["supplier_id"]))
    return {
        "as_of_date": as_of.date().isoformat(),
        "fleet": {k: _r(v) for k, v in fleet.items()},
        "suppliers": sorted(suppliers, key=lambda s: (-s["risk_points"], s["supplier_id"])),
        "alerts": alerts,
        "contradictions": contradiction_checks(bundle),
        "assumptions": supplier_assumptions(),
    }


def _supplier_alerts(sid: str, m: pd.Series, current: pd.DataFrame, dl: pd.DataFrame,
                     as_of: pd.Timestamp) -> list[dict]:
    """Delayed-supplier alerts: current notices first, then stuck POs and trends."""
    out = []
    for _, d in current.iterrows():
        keys = {s["key"] for s in d["signals"]}
        sev = next((s["severity"] for s in d["signals"] if s["severity"] == "critical"), None) or \
            next((s["severity"] for s in d["signals"] if s["points"]), "info")
        if not (keys - {"stable", "offer"}):
            continue  # purely positive/neutral notice: no alert
        affected = dl[(dl["Supplier_ID"] == sid) & (~dl["is_delivered"]) & (dl["Product_ID"].isin(d["products"]))]
        detail = d["text"]
        if "delay" in keys and d["day_range"]:
            detail += f" [Parsed: +{d['day_range'][0]} to +{d['day_range'][1]} days.]"
        if pd.notna(d["working_days"]):  # NaN (not stated) must not count as a value
            due = add_working_days(d["effective_date"], int(d["working_days"]))
            detail += f" [Update expected by about {due.date().isoformat()} ({int(d['working_days'])} working days after {d['effective_date'].date().isoformat()}).]"
        out.append({
            "supplier_id": sid, "severity": sev, "kind": "notice", "doc_id": d["Document_ID"],
            "title": f"{sid}: {d['Title']}", "detail": detail,
            "affected_pos": [{"po_id": r.PO_ID, "product_id": r.Product_ID, "warehouse_id": r.Warehouse_ID,
                              "units": int(r.Ordered_Units), "promised_date": _iso(r.Promised_Date),
                              "status": r.Delivery_Status} for r in affected.itertuples()],
        })
    if m["overdue_pos"] or m["unconfirmed_pos"]:
        out.append({
            "supplier_id": sid, "severity": "warning" if m["overdue_pos"] + m["unconfirmed_pos"] >= 3 else "info",
            "kind": "outstanding_pos", "doc_id": None,
            "title": f"{sid}: {int(m['overdue_pos'])} overdue + {int(m['unconfirmed_pos'])} unconfirmed POs",
            "detail": (f"{int(m['overdue_units'] + m['unconfirmed_units'])} units promised but not received as of "
                       f"{as_of.date().isoformat()}. Treated as uncertain supply (best case only)."),
            "affected_pos": [],
        })
    if _trend(m) == "deteriorating":
        out.append({
            "supplier_id": sid, "severity": "warning", "kind": "trend", "doc_id": None,
            "title": f"{sid}: on-time performance deteriorating",
            "detail": (f"{m['recent_on_time_rate']:.0%} on time for POs due in the last "
                       f"{config.SUPPLIER_TREND_WINDOW_DAYS} days (n={int(m['recent_n'])}) vs "
                       f"{m['prior_on_time_rate']:.0%} before (n={int(m['prior_n'])})."),
            "affected_pos": [],
        })
    return out


def contradiction_checks(bundle: DataBundle) -> list[dict]:
    """
    Where the brief, the documents and the data agree or disagree.
    The brief asks us to "acknowledge gaps or contradictions"; consistent
    facts are listed too, so the planner knows they were checked.
    """
    dl = bundle.deliveries
    out = []
    docs = supplier_documents(bundle.documents)
    # The "primary supplier" of the brief = the supplier under a CURRENT delay
    # notice for a product (in this workbook: S201 / P101 via DOC-004). Derived
    # from the documents rather than hard-coded.
    delay_docs = docs[docs["is_current"] & docs["signals"].apply(lambda s: any(x["key"] == "delay" for x in s))] \
        if len(docs) else docs
    for _, notice in delay_docs.iterrows():
        sup = notice["supplier"]
        for pid in notice["products"]:
            # 1. Share of the product's supply (brief says 35%).
            pm = product_supplier_metrics(dl, pid, bundle.as_of_date, config.SUPPLIER_TREND_WINDOW_DAYS)
            if sup in pm.index:
                top = pm["volume_share"].idxmax()
                out.append({"status": "contradiction", "topic": f"{sup} share of {pid} supply",
                            "sources": ["Brief", notice["Document_ID"], "Supplier_Deliveries"],
                            "detail": (f"The brief says the primary supplier normally provides "
                                       f"{config.BRIEF_PRIMARY_SUPPLIER_SHARE:.0%} of components. In the PO data "
                                       f"{sup} supplies {pm.loc[sup, 'volume_share']:.1%} of {pid} ordered units "
                                       f"({pm.loc[sup, 'recent_volume_share']:.1%} of orders placed in the last 30 "
                                       f"days); the largest supplier, {top}, has {pm.loc[top, 'volume_share']:.1%}.")})
            # 2. Superseded "normal delivery" bulletins for the same supplier+product vs actual history
            #    BEFORE the current notice took effect.
            old = docs[(~docs["is_current"]) & (docs["supplier"] == sup)
                       & docs["products"].apply(lambda ps: pid in ps)]
            pre = dl[(dl["Supplier_ID"] == sup) & (dl["Product_ID"] == pid) & dl["is_delivered"]
                     & (dl["Order_Date"] < notice["effective_date"])]
            for _, o in old.iterrows():
                # The promised window: "within seven days" -> 7, or the top of a stated range.
                claimed = o["day_range"]
                within = 7 if "seven days" in o["text"].lower() else (claimed[1] if claimed else None)
                if within and len(pre):
                    share_ok = (pre["lead_time_days"] <= within).mean()
                    out.append({"status": "contradiction", "topic": f"{sup} '{within}-day' bulletin vs history",
                                "sources": [f"{o['Document_ID']} (superseded)", "Supplier_Deliveries"],
                                "detail": (f"{o['Document_ID']} (now superseded) said {sup} normally delivers {pid} "
                                           f"within {within} days. Even before {notice['Document_ID']} took effect, "
                                           f"{sup}'s {pid} orders took {pre['lead_time_days'].mean():.1f} days on "
                                           f"average; only {share_ok:.0%} arrived within {within} days.")})
    # 3. Alternative supplier premium (brief + DOC-006 say 25%).
    std = standard_costs(dl)
    s206 = dl[dl["Supplier_ID"] == "S206"]
    ratio = (s206["Unit_Cost_INR"] / s206["Product_ID"].map(std))
    out.append({"status": "consistent" if abs(ratio.mean() - 1.25) < 0.005 else "contradiction",
                "topic": "S206 price premium", "sources": ["Brief", "DOC-006", "Supplier_Deliveries"],
                "detail": ("The brief and DOC-006 state a 25% premium. In the PO data S206's unit cost is "
                           + (f"exactly {ratio.min():.2f}x the standard price on every product."
                              if abs(ratio.max() - ratio.min()) < 0.005 else
                              f"{ratio.min():.2f}x to {ratio.max():.2f}x the standard price across products."))})
    return out


# ---------------------------------------------------------------------------
# 4-5. Alternative supplier comparison and recommendations for one product
# ---------------------------------------------------------------------------

def compare_suppliers(bundle: DataBundle, product_id: str, quantity: float | None = None,
                      shortage: dict | None = None) -> dict:
    """
    Compare every supplier for ONE product: price, lead time, reliability,
    availability (from current notices) and whether a NEW order could arrive
    before the customer deadline.

    Args:
        product_id: e.g. "P101".
        quantity:   optional units to source; if given, total and premium costs
                    are calculated (in Python, never by a language model).
        shortage:   optional Engine 2 result, used to find internal surplus.
    """
    if product_id not in bundle.products:
        raise ValueError(f"Unknown product_id '{product_id}'. Valid: {bundle.products}")
    if quantity is not None and quantity < 0:
        raise ValueError("quantity cannot be negative")

    as_of = bundle.as_of_date
    dl = bundle.deliveries
    order_date = as_of + pd.Timedelta(days=config.PO_PLACEMENT_DELAY_DAYS)
    deadline = as_of + pd.Timedelta(days=config.FORECAST_HORIZON_DAYS)
    scorecard = supplier_scorecard_metrics(dl, as_of, config.SUPPLIER_TREND_WINDOW_DAYS)
    prod = product_supplier_metrics(dl, product_id, as_of, config.SUPPLIER_TREND_WINDOW_DAYS)
    std_cost = float(standard_costs(dl)[product_id])
    docs = supplier_documents(bundle.documents)
    cur = docs[docs["is_current"]] if len(docs) else docs
    risk = {s["supplier_id"]: s for s in run_supplier_risk(bundle)["suppliers"]}

    rows = []
    for sid in sorted(set(scorecard.index) | set(prod.index)):
        m, p = scorecard.loc[sid], (prod.loc[sid] if sid in prod.index else None)
        about_product = cur[(cur["supplier"] == sid) & cur["products"].apply(lambda ps: product_id in ps)]
        keys = {s["key"] for sigs in about_product["signals"] for s in sigs}
        unit_cost = float(p["unit_cost"]) if p is not None and pd.notna(p["unit_cost"]) else None
        notes, arrival_basis = [], "estimate"

        # --- Availability and lead time for a NEW order ---------------------
        if "delay" in keys:
            d = about_product[about_product["signals"].apply(lambda s: any(x["key"] == "delay" for x in s))].iloc[0]
            lo, hi = d["day_range"] or (0, 0)
            availability = "disrupted"
            earliest = order_date + pd.Timedelta(days=float(m["p10_lead_days"]) + lo)
            typical = order_date + pd.Timedelta(days=float(m["median_lead_days"]) + hi)
            notes.append(f"{d['Document_ID']}: shipments may be delayed by {lo}-{hi} days"
                         f"{' (provisional)' if 'provisional' in d['text'].lower() else ''}.")
            if "no_recovery_date" in keys:
                notes.append("No firm recovery date confirmed (DOC-011).")
            can_meet = "no"
        elif "offer" in keys:
            ranged = about_product[about_product["day_range"].notna()]
            lo, hi = ranged.iloc[0]["day_range"] if len(ranged) else (m["p10_lead_days"], m["median_lead_days"])
            availability = "emergency offer (unconfirmed)"
            earliest = order_date + pd.Timedelta(days=float(lo))
            typical = order_date + pd.Timedelta(days=float(hi))
            arrival_basis = "stated range"
            for _, d in about_product.iterrows():
                notes.append(f"{d['Document_ID']}: {d['text']}")
            can_meet = "possible, not confirmed" if earliest <= deadline else "no"
        else:
            availability = "normal" if not keys - {"stable"} else "advisory"
            earliest = order_date + pd.Timedelta(days=float(m["p10_lead_days"]))
            typical = order_date + pd.Timedelta(days=float(m["median_lead_days"]))
            for _, d in cur[cur["supplier"] == sid].iterrows():
                labels = [s["label"] for s in d["signals"]]
                notes.append(f"{d['Document_ID']} ({', '.join(labels) or 'notice'}): {d['Title']}.")
            if typical <= deadline:
                can_meet = "likely"
            elif earliest <= deadline:
                can_meet = "unlikely"
            else:
                can_meet = "no"

        pending = dl[(dl["Supplier_ID"] == sid) & (dl["Product_ID"] == product_id) & (~dl["is_delivered"])]
        rows.append({
            "supplier_id": sid,
            "unit_cost": _r(unit_cost, 2), "standard_cost": _r(std_cost, 2),
            "premium_pct": _r(unit_cost / std_cost - 1, 4) if unit_cost else None,
            "total_cost": _r(unit_cost * quantity, 0) if unit_cost and quantity else None,
            "premium_cost": _r((unit_cost - std_cost) * quantity, 0) if unit_cost and quantity else None,
            "product_delivered_n": int(p["delivered_n"]) if p is not None and pd.notna(p["delivered_n"]) else 0,
            "product_on_time_rate": _r(p["on_time_rate"]) if p is not None else None,
            "product_avg_delay_days": _r(p["avg_delay_days"], 2) if p is not None else None,
            "product_fill_rate": _r(p["unit_fill_rate"]) if p is not None else None,
            "small_sample": (int(p["delivered_n"]) if p is not None and pd.notna(p["delivered_n"]) else 0) < 10,
            "supplier_on_time_rate": _r(m["on_time_rate"]),
            "supplier_median_lead_days": _r(m["median_lead_days"], 1),
            "supplier_p10_lead_days": _r(m["p10_lead_days"], 1),
            "volume_share": _r(p["volume_share"]) if p is not None else 0.0,
            "recent_volume_share": _r(p["recent_volume_share"]) if p is not None else 0.0,
            "pending_units": int(pending["Ordered_Units"].sum()),
            "pending_pos": pending["PO_ID"].tolist(),
            "availability": availability,
            "earliest_arrival": _iso(earliest), "typical_arrival": _iso(typical),
            "arrival_basis": arrival_basis,
            "can_meet_deadline": can_meet,
            "supplier_risk_level": risk[sid]["risk_level"] if sid in risk else None,
            "notes": notes,
        })

    recs = sourcing_recommendations(product_id, rows, bundle, shortage, quantity, order_date, deadline)
    return {
        "product_id": product_id, "as_of_date": as_of.date().isoformat(),
        "order_date": order_date.date().isoformat(), "deadline": deadline.date().isoformat(),
        "quantity": quantity, "standard_cost": _r(std_cost, 2),
        "suppliers": rows, "recommendations": recs,
        "assumptions": supplier_assumptions(),
    }


def _internal_surplus(shortage: dict | None, product_id: str) -> list[dict]:
    """Warehouses of this product with stock above their stress needs (from Engine 2)."""
    if not shortage:
        return []
    out = []
    for s in shortage["series"]:
        if s["product_id"] != product_id:
            continue
        # A warehouse that is itself exposed (any risk, or an emerging-risk score) is not a source.
        if s["risk_level"] != "low" or s["emerging_score"] > 0:
            continue
        surplus = s["on_hand"] - s["demand"]["planning_7d_upper"] - s["commitments_7d"] - s["safety_stock"]
        if surplus > 0:
            out.append({"warehouse_id": s["warehouse_id"], "surplus": math.floor(surplus),
                        "days_of_cover": s["days_of_cover"]})
    return sorted(out, key=lambda x: -x["surplus"])


def sourcing_recommendations(product_id: str, rows: list[dict], bundle: DataBundle, shortage: dict | None,
                             quantity: float | None, order_date: pd.Timestamp, deadline: pd.Timestamp) -> list[dict]:
    """
    Deterministic, evidence-backed sourcing options for one product.

    Order of preference (cheapest and most certain first):
      1. Don't rely on disrupted supply; chase the supplier for a firm date.
      2. Use internal surplus (transfer, no premium, 5 days).
      3. Emergency supplier as a CONTINGENCY (premium, unconfirmed, needs approval).
      4. Regular replenishment with the most reliable standard-price suppliers.
      5. If nothing can arrive in time: escalate (DOC-009) and review the commitment.
    """
    recs: list[dict] = []
    deadline_iso = deadline.date().isoformat()
    series = [s for s in (shortage or {}).get("series", []) if s["product_id"] == product_id]
    shortfall = sum(s["projected_shortfall"] for s in series)
    exposed = [s for s in series if s["risk_level"] != "low" or s["emerging_score"] > 0]

    # 1. Disrupted suppliers
    for r in [r for r in rows if r["availability"] == "disrupted"]:
        evidence = [{"kind": "fact", "text": n} for n in r["notes"]]
        if r["pending_pos"]:
            evidence.append({"kind": "fact", "text": f"Open {r['supplier_id']} POs for {product_id}: "
                             f"{', '.join(r['pending_pos'])} ({r['pending_units']} units)."})
        evidence.append({"kind": "fact", "text": f"{r['supplier_id']} {product_id} history: "
                         f"{r['product_on_time_rate']:.0%} on time over {r['product_delivered_n']} delivered POs."})
        due = _schedule_update_date(bundle, r["supplier_id"], product_id)
        if due:
            evidence.append({"kind": "estimate", "text": f"Updated production schedule expected around {due} "
                             "(three working days after DOC-011; public holidays not considered)."})
        recs.append({
            "priority": 1, "title": f"Do not count on {r['supplier_id']}'s open {product_id} POs before {deadline_iso}",
            "action": (f"Treat {r['supplier_id']} supply as uncertain this week and chase a firm recovery date"
                       f"{' by ' + due if due else ''}; re-run the analysis when it arrives."),
            "evidence": evidence, "sources": sorted(_doc_ids(r["notes"]) | {"Supplier_Deliveries"}),
            "requires_approval": False,
        })

    # 1b. Outstanding POs from suppliers that are NOT under a delay notice: worth chasing,
    #     because a confirmed date would move them from best case into expected supply.
    dl = bundle.deliveries
    stuck = dl[(dl["Product_ID"] == product_id) & (~dl["is_delivered"])
               & ((dl["Delivery_Status"] == "Unconfirmed") | dl["is_overdue"])
               & (~dl["Supplier_ID"].isin([r["supplier_id"] for r in rows if r["availability"] == "disrupted"]))]
    if len(stuck):
        recs.append({
            "priority": 1, "title": f"Chase {len(stuck)} overdue or unconfirmed {product_id} PO(s)",
            "action": ("Ask each supplier for a confirmed delivery date. A confirmed date moves the PO from "
                       "best-case into expected supply and reduces the projected shortfall."),
            "evidence": [{"kind": "fact", "text": f"{r.PO_ID} ({r.Supplier_ID} -> {r.Warehouse_ID}): {int(r.Ordered_Units)} "
                          f"units, status {r.Delivery_Status}, promised {_iso(r.Promised_Date)}."}
                         for r in stuck.itertuples()],
            "sources": ["Supplier_Deliveries"], "requires_approval": False,
        })

    # 2. Internal surplus
    surplus = _internal_surplus(shortage, product_id)
    if surplus and (exposed or shortfall > 0 or quantity):
        top = surplus[0]
        recs.append({
            "priority": 2, "title": f"Use internal stock first: {top['warehouse_id']} has surplus {product_id}",
            "action": (f"Plan transfers from {top['warehouse_id']} to exposed warehouses before buying at a premium. "
                       f"Transfers take {config.TRANSFER_LEAD_TIME_DAYS} calendar days (DOC-001); arrival "
                       f"{(order_date + pd.Timedelta(days=config.TRANSFER_LEAD_TIME_DAYS)).date().isoformat()} if "
                       "dispatched tomorrow. See Inventory Intelligence for the checked quantities."),
            "evidence": [{"kind": "estimate", "text": f"{w['warehouse_id']}: {w['surplus']} units above its protected "
                          f"level (stress demand + commitments + safety stock); {w['days_of_cover']} days of cover."}
                         for w in surplus]
            + [{"kind": "estimate", "text": f"{s['warehouse_id']}: {s['risk_level']} risk, "
                f"{s['days_of_cover']} days of cover, emerging-risk score {s['emerging_score']}."} for s in exposed],
            "sources": ["Engine 2", "DOC-001", "DOC-007"], "requires_approval": False,
        })

    # 3. Emergency offer
    for r in [r for r in rows if r["availability"].startswith("emergency")]:
        cost_txt = (f" For {quantity:.0f} units: {r['total_cost']:,.0f} INR, of which {r['premium_cost']:,.0f} INR "
                    "is premium." if quantity else "")
        recs.append({
            "priority": 3, "title": f"Keep {r['supplier_id']} emergency supply as a contingency, not a plan",
            "action": (f"If a shortfall remains after transfers, request written confirmation of quantity and date "
                       f"from {r['supplier_id']} and seek approval for the premium purchase.{cost_txt}"),
            "evidence": [
                {"kind": "fact", "text": f"Unit cost {r['unit_cost']:.1f} INR vs standard {r['standard_cost']:.1f} INR "
                 f"(+{r['premium_pct']:.0%})."},
                {"kind": "estimate", "text": f"If ordered {order_date.date().isoformat()}, arrival between "
                 f"{r['earliest_arrival']} and {r['typical_arrival']} (stated range); deadline {deadline_iso}: "
                 f"{r['can_meet_deadline']}."},
            ] + [{"kind": "fact", "text": n} for n in r["notes"]],
            "sources": sorted(_doc_ids(r["notes"]) | {"DOC-003", "DOC-017"}),
            "requires_approval": True,
        })

    # 4. Regular replenishment
    regular = [r for r in rows if r["availability"] in ("normal", "advisory") and (r["premium_pct"] or 0) < 0.01]
    regular.sort(key=lambda r: ({"low": 0, "medium": 1, "high": 2}.get(r["supplier_risk_level"], 3),
                                -(r["supplier_on_time_rate"] or 0)))
    if regular:
        best = regular[:2]
        recs.append({
            "priority": 4, "title": "Place next replenishment with the most reliable standard-price suppliers",
            "action": (f"Order replenishment from {' and '.join(r['supplier_id'] for r in best)}. At typical lead "
                       f"times it arrives around {best[0]['typical_arrival']}, after {deadline_iso}: this protects "
                       "the following week, not the current deadline."),
            "evidence": [{"kind": "fact", "text": f"{r['supplier_id']}: {r['supplier_on_time_rate']:.0%} on time "
                          f"overall, median lead {r['supplier_median_lead_days']:.0f} days, supplier risk "
                          f"{r['supplier_risk_level']}; {product_id}-specific on-time "
                          f"{(r['product_on_time_rate'] or 0):.0%} (n={r['product_delivered_n']}"
                          f"{', small sample' if r['small_sample'] else ''})."} for r in best]
            + [{"kind": "assumption", "text": f"Order placed {order_date.date().isoformat()}; lead times as in history."}],
            "sources": ["Supplier_Deliveries"], "requires_approval": False,
        })

    # 5. Escalate only if the need cannot be met internally AND no supplier is likely to arrive in time.
    #    Internal transfers dispatched tomorrow arrive in 5 days, inside the 7-day horizon.
    in_time = [r for r in rows if r["can_meet_deadline"] in ("likely", "possible, not confirmed")]
    need = max(shortfall, quantity or 0)
    uncovered = max(0.0, need - sum(w["surplus"] for w in surplus))
    if uncovered > 0 and not any(r["can_meet_deadline"] == "likely" for r in rows):
        recs.append({
            "priority": 5, "title": "Escalate: no confirmed supply can arrive before the deadline",
            "action": (f"Escalate the {product_id} shortage risk with product, location, estimated quantity and "
                       "confidence caveats (DOC-009). Any change to the customer delivery commitment needs "
                       "authorised human approval (DOC-017)."),
            "evidence": [{"kind": "estimate", "text": f"Need {need:.0f} units (projected shortfall {shortfall:.0f}"
                          + (f", quantity to source {quantity:.0f}" if quantity else "")
                          + f"); internal surplus covers {need - uncovered:.0f}; {uncovered:.0f} uncovered."},
                         {"kind": "estimate", "text": "Suppliers that might arrive in time: "
                          + (", ".join(f"{r['supplier_id']} ({r['can_meet_deadline']})" for r in in_time) or "none")}],
            "sources": ["DOC-002", "DOC-009", "DOC-017"], "requires_approval": True,
        })
    return sorted(recs, key=lambda r: r["priority"])


def _schedule_update_date(bundle: DataBundle, supplier_id: str, product_id: str) -> str | None:
    """Date a supplier said it would send an update ("in three working days"), if stated."""
    docs = supplier_documents(bundle.documents)
    if not len(docs):
        return None
    rel = docs[(docs["supplier"] == supplier_id) & docs["is_current"]
               & docs["products"].apply(lambda ps: product_id in ps) & docs["working_days"].notna()]
    if not len(rel):
        return None
    d = rel.iloc[0]
    return add_working_days(d["effective_date"], int(d["working_days"])).date().isoformat()


def supplier_assumptions() -> list[str]:
    """Assumptions shown on the Supplier page."""
    return [
        "Performance KPIs use delivered POs only; open and unconfirmed POs are reported as outstanding.",
        "Standard cost = median unit cost across suppliers for the product; premium is relative to it.",
        f"A new PO is placed {config.PO_PLACEMENT_DELAY_DAYS} day after the as-of date. Arrival = order date + "
        "the supplier's historical lead time (10th percentile = earliest, median = typical), unless a current "
        "notice states a range.",
        "For a supplier under a delay notice, the notice's delay range is added on top of its normal lead time.",
        f"Trend compares on-time rate for POs due in the last {config.SUPPLIER_TREND_WINDOW_DAYS} days with "
        f"earlier POs; changes under {config.SUPPLIER_TREND_MIN_CHANGE:.0%} are treated as noise.",
        "Document signals come from a keyword rule table (engines/supplier_risk/notices.py); superseded "
        "documents are shown as history only.",
        "Working-day calculations ignore public holidays (none are given in the data).",
    ]
