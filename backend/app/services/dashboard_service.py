"""
Executive dashboard roll-up (GET /api/dashboard/summary).

WHAT THIS IS (AND IS NOT)
-------------------------
An AGGREGATOR. It reads the cached results of Engines 1-3 and the data-quality
report and reshapes them for one screen. It performs no new forecasting,
projection or scoring, so every number on the dashboard matches the detail
pages exactly.

OVERALL STATUS RULE (shown with its explanation, never as a bare colour)
------------------------------------------------------------------------
    critical  at least one location is short even in the BEST-CASE supply scenario
    at risk   a location is short in the EXPECTED scenario, or an emerging risk
              scores 8+ (several change signals at once)
    watch     only medium risks (thin margins)
    stable    everything covered by physical stock
"""

from __future__ import annotations

import pandas as pd

from app.data.loader import DataBundle
from app.engines.forecasting.engine import ForecastResult
from app.engines.shortage.calculations import RISK_ORDER
from app.engines.supplier_risk.engine import compare_suppliers

EMERGING_ALERT_SCORE = 8


def _overall_status(counts: dict, top_emerging: int) -> tuple[str, str]:
    if counts.get("critical"):
        return "critical", (f"{counts['critical']} product-warehouse locations are projected short even if every "
                            "pending PO arrives (best case).")
    if counts.get("high") or top_emerging >= EMERGING_ALERT_SCORE:
        return "at risk", "Some locations depend on uncertain supply, or an emerging risk needs a decision."
    if counts.get("medium"):
        return "watch", "No projected shortfall, but some locations have thin margins."
    return "stable", "Physical stock covers forecast demand everywhere."


def build_dashboard(bundle: DataBundle, fc: ForecastResult, shortage: dict, supplier_risk: dict) -> dict:
    """Assemble the dashboard payload from cached engine results."""
    series = shortage["series"]
    counts = {lvl: sum(1 for s in series if s["risk_level"] == lvl) for lvl in RISK_ORDER}
    rankings = shortage["rankings"]
    top_e = rankings["emerging_products"][0] if rankings["emerging_products"] else None
    top_a = rankings["absolute_products"][0] if rankings["absolute_products"] else None
    status, status_reason = _overall_status(counts, top_e["emerging_score"] if top_e else 0)

    # --- Product x warehouse risk matrix --------------------------------------
    products = []
    for pid in bundle.products:
        mine = sorted((s for s in series if s["product_id"] == pid), key=lambda s: s["warehouse_id"])
        worst = max(mine, key=lambda s: RISK_ORDER[s["risk_level"]])["risk_level"]
        products.append({
            "product_id": pid, "worst_risk": worst,
            "shortfall": round(sum(s["projected_shortfall"] for s in mine), 1),
            "emerging_score": max(s["emerging_score"] for s in mine),
            "is_surging": any(s["demand"]["is_surging"] for s in mine),
            "cells": [{"warehouse_id": s["warehouse_id"], "risk_level": s["risk_level"],
                       "shortfall": s["projected_shortfall"], "days_of_cover": s["days_of_cover"],
                       "on_hand": s["on_hand"], "emerging_score": s["emerging_score"]} for s in mine],
        })
    at_risk = [p for p in products if RISK_ORDER[p["worst_risk"]] >= RISK_ORDER["high"]]

    # --- Decision needed: the most urgent emerging risk -----------------------
    decision = None
    if top_e:
        loc = next(s for s in series if s["product_id"] == top_e["product_id"]
                   and s["warehouse_id"] == top_e["top_location"])
        cmp = compare_suppliers(bundle, top_e["product_id"], shortage=shortage)
        decision = {
            "product_id": top_e["product_id"], "warehouse_id": top_e["top_location"],
            "score": top_e["emerging_score"], "days_of_cover": loc["days_of_cover"],
            "shortfall": round(sum(s["projected_shortfall"] for s in series if s["product_id"] == top_e["product_id"]), 1),
            "deadline": shortage["horizon_end"],
            "drivers": [{"driver": d["driver"], "evidence": d["evidence"], "sources": d["sources"]}
                        for d in loc["emerging_drivers"]],
            "options": [{"title": r["title"], "requires_approval": r["requires_approval"], "sources": r["sources"]}
                        for r in cmp["recommendations"]],
        }

    # --- Network demand: last 8 weeks + next week -----------------------------
    d = bundle.demand
    weeks = []
    for k in range(8, 0, -1):
        end = bundle.as_of_date - pd.Timedelta(days=7 * (k - 1))
        start = end - pd.Timedelta(days=6)
        total = d[(d["Date"] >= start) & (d["Date"] <= end)]["demand_qty"].sum()
        weeks.append({"week_ending": end.date().isoformat(), "orders": round(float(total), 0), "kind": "actual"})
    weeks.append({"week_ending": shortage["horizon_end"], "kind": "forecast",
                  "orders": round(float(fc.weekly["forecast_7d"].sum()), 0),
                  "planning": round(float(fc.weekly["planning_7d"].sum()), 0)})

    # --- Supplier summary -------------------------------------------------------
    sup = supplier_risk["suppliers"]
    supplier_summary = {
        "by_level": {lvl: [s["supplier_id"] for s in sup if s["risk_level"] == lvl] for lvl in ("high", "medium", "low")},
        "on_time_rate": supplier_risk["fleet"]["on_time_rate"],
        "critical_alerts": sum(1 for a in supplier_risk["alerts"] if a["severity"] == "critical"),
        "deteriorating": [s["supplier_id"] for s in sup if s["trend"] == "deteriorating"],
    }

    # --- Alerts (most important first, each links to its detail page) --------
    alerts = []
    if decision:
        alerts.append({"severity": "critical", "page": "inventory",
                       "title": f"{decision['product_id']}: decision needed before {decision['deadline']}",
                       "detail": f"Emerging risk at {decision['warehouse_id']} (score {decision['score']}): "
                                 + ", ".join(x["driver"].lower() for x in decision["drivers"]) + "."})
    if top_a:
        alerts.append({"severity": "critical", "page": "inventory",
                       "title": f"{top_a['product_id']}: {top_a['shortfall']:.0f} units projected short",
                       "detail": f"Largest shortfall next 7 days, at {', '.join(top_a['locations'])}; "
                                 f"{top_a['best_case_shortfall']:.0f} units short even in the best case."})
    for a in supplier_risk["alerts"]:
        if a["severity"] == "critical":
            alerts.append({"severity": "critical", "page": "suppliers", "title": a["title"], "detail": a["detail"]})
    for p in products:
        if p["is_surging"]:
            w = fc.weekly[fc.weekly["Product_ID"] == p["product_id"]]
            ratio = w["recent_daily_avg"].sum() / w["baseline_daily_avg"].sum()
            alerts.append({"severity": "warning", "page": "forecast",
                           "title": f"{p['product_id']} (all warehouses): demand surge {ratio - 1:+.0%}",
                           "detail": "Orders over the last 7 days vs the prior 28-day average; planning demand "
                                     "assumes the surge continues."})
    for sid in supplier_summary["deteriorating"]:
        alerts.append({"severity": "warning", "page": "suppliers", "title": f"{sid}: on-time performance deteriorating",
                       "detail": "On-time rate for POs due in the last 30 days fell by 10+ points."})
    partial = [t for t in shortage["transfers"] if t["status"] in ("recommended", "partial")]
    if partial:
        alerts.append({"severity": "info", "page": "inventory", "title": f"{len(partial)} transfer option(s) available",
                       "detail": "; ".join(f"{t['product_id']} {t['from_warehouse']} to {t['to_warehouse']} "
                                           f"{t['quantity']} units ({t['status']})" for t in partial) + "."})
    dq = {sev: sum(1 for i in bundle.quality_issues if i.severity == sev) for sev in ("critical", "warning", "info")}
    alerts.append({"severity": "info", "page": "quality", "title": f"{dq['warning']} data-quality warnings handled",
                   "detail": "Missing orders and receipts, stockout days, unconfirmed and overdue POs are flagged "
                             "and labelled, not silently corrected (DOC-014)."})

    return {
        "as_of_date": bundle.as_of_date.date().isoformat(),
        "horizon_start": shortage["horizon_start"], "horizon_end": shortage["horizon_end"],
        "counts": {"products": len(bundle.products), "warehouses": len(bundle.warehouses),
                   "suppliers": len(bundle.suppliers), "locations": len(series),
                   "products_at_risk": len(at_risk), "risk_levels": counts},
        "status": status, "status_reason": status_reason,
        "forecast": {"model": fc.selected_model, "wape": float(fc.comparison.loc[fc.selected_model, "wape"]),
                     "wape_weekly": float(fc.comparison.loc[fc.selected_model, "wape_weekly"]),
                     "surging_products": [p["product_id"] for p in products if p["is_surging"]]},
        "products": products,
        "decision": decision,
        "largest_shortfall": top_a,
        "supplier_summary": supplier_summary,
        "weekly_demand": weeks,
        "alerts": alerts,
        "data_quality": dq,
    }
