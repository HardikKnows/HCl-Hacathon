"""
Evidence pack builder (Engine 4, part 2).

WHAT AN EVIDENCE PACK IS
------------------------
A numbered list of short statements (E1, E2, ...) that together contain
EVERYTHING the answer is allowed to say. Each item has:

    id       "E7"
    kind     fact | estimate | assumption | recommendation | gap | superseded | document
    group    demand | inventory | supply | supplier | transfer | ranking | communication | policy | data
    text     one self-contained sentence with all numbers already formatted
    sources  where it came from: DOC IDs, "Engine 1/2/3", or a workbook sheet

Every number is computed by the Python engines BEFORE it enters the pack.
The narrator (deterministic or LLM) only selects, orders and phrases these
items; it cannot compute. The LLM output validator checks that every number,
date and ID it writes appears in this pack.

KIND DEFINITIONS (shown to the planner)
---------------------------------------
fact            recorded in the workbook, or a current document says it
estimate        produced by a model or projection (forecast, stock projection,
                arrival estimate)
assumption      a modelling choice or planner input, not data
recommendation  an action proposed by the engines' rules
gap             missing information or a contradiction
superseded      an outdated document; history only, never a current commitment
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict

import pandas as pd

from app.core import config


@dataclass
class EvidenceItem:
    id: str
    kind: str
    group: str
    text: str
    sources: list[str] = field(default_factory=list)


class EvidencePack:
    """Collects evidence items and hands out sequential IDs."""

    def __init__(self):
        self.items: list[EvidenceItem] = []
        self._seen: set[str] = set()

    def add(self, kind: str, group: str, text: str, sources: list[str]) -> str | None:
        """Add an item (duplicates of the same text are ignored). Returns its ID."""
        if text in self._seen:
            return None
        self._seen.add(text)
        item = EvidenceItem(f"E{len(self.items) + 1}", kind, group, text, sorted(set(sources)))
        self.items.append(item)
        return item.id

    def of(self, *kinds: str, group: str | None = None) -> list[EvidenceItem]:
        return [i for i in self.items if i.kind in kinds and (group is None or i.group == group)]

    def to_list(self) -> list[dict]:
        return [asdict(i) for i in self.items]


def _pct(x: float) -> str:
    return f"{x:+.0%}"


# ---------------------------------------------------------------------------
# Per-topic builders
# ---------------------------------------------------------------------------

def add_demand(pack: EvidencePack, pid: str, fview: dict, overall_wape: float, model: str):
    """Engine 1: recent demand (fact) and the 7-day forecast (estimate)."""
    s = fview["summary"]
    hist = fview["history"]
    start, end = hist[-7]["date"], hist[-1]["date"]
    fc_start, fc_end = fview["forecast"][0]["date"], fview["forecast"][-1]["date"]
    pack.add("fact", "demand",
             f"{pid} customer orders {start} to {end}: {s['last_7d_actual']:.0f} units, vs an average of "
             f"{s['prior_4wk_avg_7d']:.0f} units per week over the 4 weeks before "
             f"({_pct(s['surge_ratio'] - 1)} on a daily-average basis).",
             ["Demand_Inventory", "Engine 1"])
    pack.add("estimate", "demand",
             f"{pid} base demand forecast {fc_start} to {fc_end}: {s['forecast_7d']:.0f} units "
             f"(80% band {s['forecast_7d_lower']:.0f} to {s['forecast_7d_upper']:.0f}), model {model}; "
             f"backtest error (WAPE) {overall_wape:.1%} across all series and "
             f"{s['series_backtest_wape']:.1%} for {pid}.",
             ["Engine 1"])
    if s["is_surging"]:
        pack.add("estimate", "demand",
                 f"{pid} planning demand if the surge persists for the next 7 days: {s['planning_7d']:.0f} units "
                 f"(upper band {s['planning_7d_upper']:.0f}). This is a scenario, not a prediction.",
                 ["Engine 1"])


def add_inventory(pack: EvidencePack, pid: str, series: list[dict], as_of: str):
    """Engine 2: physical stock (fact) and projections per warehouse (estimate)."""
    for s in sorted(series, key=lambda x: x["warehouse_id"]):
        pack.add("fact", "inventory",
                 f"{pid} at {s['warehouse_id']}: {s['on_hand']:.0f} units physically on hand at end of {as_of}.",
                 ["Demand_Inventory"])
        sc = s["scenarios"]
        cover = f"{s['days_of_cover']:.1f} days of cover" if s["days_of_cover"] is not None else "no expected demand"
        short = (f"projected shortfall {s['projected_shortfall']:.0f} units"
                 + (f" from {sc['expected']['stockout_date']}" if sc['expected']['stockout_date'] else "")
                 if s["projected_shortfall"] > 0 else "no projected shortfall")
        pack.add("estimate", "inventory",
                 f"{pid} at {s['warehouse_id']}, next 7 days ({s['demand']['basis']} demand "
                 f"{s['demand']['used_7d']:.0f} units, commitments {s['commitments_7d']:.0f}): end-of-week stock "
                 f"{sc['confirmed']['end_stock']:.0f} (confirmed stock only), {sc['expected']['end_stock']:.0f} "
                 f"(expected supply), {sc['best_case']['end_stock']:.0f} (best case); {short}; safety stock "
                 f"{s['safety_stock']}; {cover}; risk level {s['risk_level']}.",
                 ["Engine 2"])


def add_purchase_orders(pack: EvidencePack, pid: str, series: list[dict]):
    """Pending POs for the product (fact), with how Engine 2 counted them."""
    for s in series:
        for po in s["receipts"]["purchase_orders"]:
            counted = ("counted in EXPECTED supply" if po["in_expected"]
                       else "counted in BEST CASE only" if po["in_best_case"] else "not counted this week")
            pack.add("fact", "supply",
                     f"{po['po_id']} ({po['supplier_id']} to {s['warehouse_id']}): {po['ordered_units']} units of "
                     f"{pid}, status {po['status']}, promised {po['promised_date']}; {counted}. {po['reason']}",
                     ["Supplier_Deliveries"] + ([po["notice_doc"]] if po["notice_doc"] else []))


def add_supplier_options(pack: EvidencePack, pid: str, comparison: dict):
    """Engine 3: price (fact) and whether a NEW order could arrive in time (estimate)."""
    for r in comparison["suppliers"]:
        if r["availability"] in ("disrupted",) or r["availability"].startswith("emergency") or r["can_meet_deadline"] != "no":
            prem = f" (+{r['premium_pct']:.0%} vs standard {r['standard_cost']:.1f})" if r["premium_pct"] else ""
            pack.add("fact", "supplier",
                     f"{r['supplier_id']} unit cost for {pid}: {r['unit_cost']:.1f} INR{prem}; {pid} on-time rate "
                     f"{r['product_on_time_rate']:.0%} over {r['product_delivered_n']} delivered POs"
                     f"{' (small sample)' if r['small_sample'] else ''}; supplier risk {r['supplier_risk_level']}.",
                     ["Supplier_Deliveries", "Engine 3"])
            cost = (f" Cost for {comparison['quantity']:.0f} units: {r['total_cost']:,.0f} INR, of which "
                    f"{r['premium_cost']:,.0f} INR premium." if comparison["quantity"] and r["total_cost"] else "")
            pack.add("estimate", "supplier",
                     f"A new {pid} order with {r['supplier_id']} placed {comparison['order_date']} would arrive "
                     f"{r['earliest_arrival']} at the earliest, {r['typical_arrival']} typically "
                     f"({r['arrival_basis']}); before the {comparison['deadline']} deadline: "
                     f"{r['can_meet_deadline']}.{cost}",
                     ["Engine 3"] + [d for d in ("DOC-019", "DOC-006", "DOC-004") if any(d in n for n in r["notes"])])


def add_recommendations(pack: EvidencePack, recs: list[dict]):
    for r in recs:
        pack.add("recommendation", "supplier",
                 f"{r['title']}: {r['action']}" + (" Requires authorised human approval (DOC-017)."
                                                    if r["requires_approval"] else ""),
                 r["sources"] + ["Engine 3"])


def add_transfers(pack: EvidencePack, pid: str, transfers: list[dict]):
    for t in [t for t in transfers if t["product_id"] == pid]:
        failed = [c["check"] for c in t["checks"] if not c["passed"]]
        pack.add("recommendation", "transfer",
                 f"Transfer option ({t['status']}): {t['summary']}"
                 + (f" Checks not passed: {', '.join(failed)}." if failed else "")
                 + (" " + " ".join(f"{n['doc']}: {n['note']}" for n in t["policy_notes"]) if t["policy_notes"] else ""),
                 ["Engine 2"] + [n["doc"] for n in t["policy_notes"]])


def add_rankings(pack: EvidencePack, shortage: dict):
    """Both rankings from Engine 2 (they need not name the same product)."""
    r = shortage["rankings"]
    if r["absolute_products"]:
        top = r["absolute_products"][:3]
        pack.add("estimate", "ranking",
                 "Largest projected shortfall next 7 days (expected supply): "
                 + "; ".join(f"{p['product_id']} {p['shortfall']:.0f} units at {', '.join(p['locations'])}"
                             for p in top) + ".",
                 ["Engine 2"])
    if r["emerging_products"]:
        top = r["emerging_products"][:3]
        series = {(s["product_id"], s["warehouse_id"]): s for s in shortage["series"]}
        parts = []
        for p in top:
            drv = [d["driver"] for d in series[(p["product_id"], p["top_location"])]["emerging_drivers"]]
            parts.append(f"{p['product_id']} at {p['top_location']} (score {p['emerging_score']}: {', '.join(drv)})")
        pack.add("estimate", "ranking", "Most urgent emerging risk (triage score, not a probability): "
                 + "; ".join(parts) + ".", ["Engine 2"])


def add_documents(pack: EvidencePack, docs: list[dict]):
    """Current documents: supplier messages go to 'communication', the rest to 'policy'."""
    for d in docs:
        group = "communication" if d["type"] in ("Supplier Notice", "Supplier Email") else "policy"
        pack.add("document", group,
                 f"{d['doc_id']} ({d['type']}, effective {d['effective_date']}, CURRENT): {d['text']}",
                 [d["doc_id"]])


def add_superseded(pack: EvidencePack, docs: list[dict]):
    for d in docs:
        pack.add("superseded", "communication" if d["suppliers"] else "policy",
                 f"{d['doc_id']} (effective {d['effective_date']}) is SUPERSEDED and is not a current commitment"
                 + (f"; replaced by {', '.join(d['superseded_by'])}" if d.get("superseded_by") else "")
                 + f". It said: \"{d['text']}\"",
                 [d["doc_id"]] + d.get("superseded_by", []))


def add_gaps(pack: EvidencePack, pids: list[str], bundle, supplier_risk: dict, commitments: list[dict],
             notices_provisional: list[str]):
    """Missing information and contradictions relevant to the focus."""
    memo = bundle.documents[bundle.documents["is_current"]
                            & bundle.documents["Document_Type"].eq("Operations Memo")
                            & bundle.documents["Document_Text"].str.contains("priority customer", case=False)]
    for _, d in memo.iterrows():
        if set(d["products"]) & set(pids):
            entered = [c for c in commitments if c["product_id"] in d["products"]]
            pack.add("gap", "data",
                     f"{d['Document_ID']} says a priority customer order is due within seven days but gives no "
                     "quantity and no warehouse. " + (
                         "The planner entered: " + "; ".join(f"{c['quantity']:.0f} units at {c['warehouse_id']} due "
                                                             f"{c['due_date']}" for c in entered) + "."
                         if entered else "Projections EXCLUDE it until the planner enters a quantity."),
                     [d["Document_ID"]])
    for doc_id in notices_provisional:
        pack.add("gap", "supply", f"{doc_id} is provisional: the supplier has not confirmed revised dates, so "
                 "the delay window may change.", [doc_id])
    for c in supplier_risk["contradictions"]:
        if c["status"] == "contradiction" and (any(p in c["topic"] for p in pids) or not pids):
            pack.add("gap", "data", f"{c['topic']}: {c['detail']}", c["sources"])
    pack.add("gap", "data",
             "Inventory receipts in Demand_Inventory do not match PO deliveries in Supplier_Deliveries, so it "
             "cannot be proven that an open PO was not already received under another record.",
             ["Demand_Inventory", "Supplier_Deliveries"])


def add_assumptions(pack: EvidencePack, commitments: list[dict], basis: str):
    for c in commitments:
        pack.add("assumption", "inventory",
                 f"Planner input (not in the dataset): {c['quantity']:.0f} units of {c['product_id']} committed at "
                 f"{c['warehouse_id']}, due {c['due_date']}, treated as demand on top of the forecast "
                 f"[{c.get('label') or 'planner'}].", ["Planner input"])
    pack.add("assumption", "inventory",
             f"Safety stock = {config.SAFETY_STOCK_Z} x daily demand standard deviation (last 28 days) x "
             f"square root of {config.SAFETY_STOCK_PROTECTION_DAYS} days; the data gives no safety-stock values.",
             ["Engine 2"])
    pack.add("assumption", "inventory",
             f"Stock projections use {basis} demand; expected supply counts open POs due inside the 7 days, "
             "timed with each supplier's average delay and scaled by its fill rate, and excludes POs under a "
             "current delay notice.", ["Engine 2"])
    pack.add("assumption", "transfer",
             f"Transfers and new orders are placed the day after the as-of date; transfers take "
             f"{config.TRANSFER_LEAD_TIME_DAYS} calendar days (DOC-001; the 2-day rule in DOC-013 is superseded).",
             ["DOC-001", "Engine 2"])


def add_supplier_profile(pack: EvidencePack, sid: str, supplier_risk: dict):
    """Engine 3 scorecard for one supplier (supplier-focused questions)."""
    s = next((x for x in supplier_risk["suppliers"] if x["supplier_id"] == sid), None)
    if not s:
        return
    fleet = supplier_risk["fleet"]
    pack.add("fact", "supplier",
             f"{sid} delivery record: {s['on_time_rate']:.0%} of {s['delivered_pos']} delivered POs on time "
             f"(all suppliers {fleet['on_time_rate']:.0%}); average delay {s['avg_delay_days']:.1f} days; "
             f"1 in 10 deliveries {s['p90_delay_days']:.0f}+ days late; fill rate {s['unit_fill_rate']:.1%}; "
             f"median lead time {s['median_lead_days']:.0f} days vs {s['avg_promised_lead_days']:.1f} promised.",
             ["Supplier_Deliveries", "Engine 3"])
    pack.add("fact", "supplier",
             f"{sid} outstanding: {s['open_pos']} open POs ({s['overdue_pos']} past promised date) and "
             f"{s['unconfirmed_pos']} unconfirmed POs.", ["Supplier_Deliveries"])
    pack.add("estimate", "supplier",
             f"{sid} supplier risk: {s['risk_level']} (score {s['risk_points']}): "
             + "; ".join(i["reason"] for i in s["risk_items"]) + (" No risk signals." if not s["risk_items"] else ""),
             ["Engine 3"] + [i["source"] for i in s["risk_items"]])
