"""
Planner Q&A service (Engine 4, part 4): the end-to-end question flow.

    question
      -> 1. understand: IDs mentioned (P101, S206, WH-WEST) + intent
      -> 2. focus: which product(s) the answer is about; for "which product is
            most at risk" the ENGINES decide (Engine 2's rankings), not the text
      -> 3. retrieve: documents for the question + focus (current vs superseded)
      -> 4. evidence pack: numbers from Engines 1-3 + document passages
      -> 5. narrate: deterministic always; OpenAI if enabled AND its reply passes
            validation, otherwise fall back to deterministic
      -> response: answer + which narrator was used and why + full evidence

INTENTS (kept to the brief's "one or two realistic planning questions")
-----------------------------------------------------------------------
    overview  "Which product is most at risk next week ... options?"
    product   any question naming a product, e.g. "Can S206 deliver P101 in time?"
    supplier  a question naming a supplier but no product, e.g. "Is S201 reliable?"
    policy    rules and guidelines, e.g. "What is our transfer policy?"
    general   anything else: answered only if documents match, otherwise the
              system says the evidence is insufficient
"""

from __future__ import annotations

from typing import Callable

from app.core.llm_config import LLMSettings
from app.data.loader import DataBundle
from app.engines.document_intelligence import evidence as ev
from app.engines.document_intelligence.narrators import DeterministicNarrator, OpenAINarrator
from app.engines.document_intelligence.retriever import DocumentRetriever, extract_entities
from app.engines.forecasting.engine import ForecastResult
from app.engines.forecasting.views import forecast_view
from app.engines.shortage.engine import run_shortage
from app.engines.supplier_risk.engine import compare_suppliers

OVERVIEW_WORDS = ("most at risk", "at risk", "which product", "shortage", "stockout", "next week", "short ")
POLICY_WORDS = ("policy", "policies", "transfer", "approval", "approve", "escalat", "guideline", "receiv",
                "safety stock", "rule", "procedure", "onboard", "reconcil", "priority")
# Extra retrieval terms per intent (deterministic query expansion).
EXPANSION = {
    "overview": "supplier notice delay priority customer order escalation transfer alternative supplier approval",
    "product": "supplier notice delay customer order transfer alternative supplier approval",
    "supplier": "supplier notice delay recovery lead time premium confirmation",
    "policy": "",
    "general": "",
}


def detect_intent(question: str, ents: dict) -> str:
    q = f" {question.lower()} "
    if ents["products"]:
        return "product"
    if ents["suppliers"]:
        return "supplier"
    if any(w in q for w in OVERVIEW_WORDS):
        return "overview"
    if any(w in q for w in POLICY_WORDS):
        return "policy"
    return "general"


def _headline(intent: str, focus: list[str], shortage: dict, supplier_risk: dict, docs: dict,
              suppliers: list[str], comparisons: dict, unknown: list[str]) -> str:
    """One or two sentences that answer the question directly (numbers come from the engines)."""
    series = shortage["series"]
    if unknown and not focus and not suppliers:
        return (f"{', '.join(unknown)} is not in the dataset, so it cannot be assessed. "
                "Products P101-P110 and suppliers S201-S206 are covered.")
    if intent == "overview" and shortage["rankings"]["emerging_products"]:
        e = shortage["rankings"]["emerging_products"][0]
        loc = next(s for s in series if s["product_id"] == e["product_id"] and s["warehouse_id"] == e["top_location"])
        drivers = ", ".join(d["driver"].lower() for d in loc["emerging_drivers"])
        short = sum(s["projected_shortfall"] for s in series if s["product_id"] == e["product_id"])
        status = (f"it is not projected to run short this week ({loc['warehouse_id']} has "
                  f"{loc['days_of_cover']:.1f} days of cover), but that depends on uncertain supply"
                  if short == 0 else f"it is projected to be {short:.0f} units short this week")
        text = (f"{e['product_id']} is the most urgent emerging risk, centred on {loc['warehouse_id']} "
                f"({drivers}); {status}.")
        a = shortage["rankings"]["absolute_products"]
        if a and a[0]["product_id"] != e["product_id"]:
            text += (f" By units, {a[0]['product_id']} has the largest projected shortfall "
                     f"({a[0]['shortfall']:.0f} units), a recurring gap rather than a new one.")
        return text
    if intent == "product" and focus:
        parts = []
        for pid in focus:
            # Supplier named in the question: answer about that supplier first.
            for sid in suppliers:
                row = next((r for r in comparisons.get(pid, {}).get("suppliers", []) if r["supplier_id"] == sid), None)
                if row:
                    prem = f" (+{row['premium_pct']:.0%})" if row["premium_pct"] else ""
                    cost = (f"; {comparisons[pid]['quantity']:.0f} units would cost {row['total_cost']:,.0f} INR"
                            if row["total_cost"] else "; total cost depends on the quantity, which is not given")
                    parts.append(f"A new {pid} order with {sid} would arrive {row['earliest_arrival']} at the earliest "
                                 f"and {row['typical_arrival']} typically, so before the "
                                 f"{comparisons[pid]['deadline']} deadline it is '{row['can_meet_deadline']}'; "
                                 f"unit cost {row['unit_cost']:.1f} INR{prem}{cost}.")
            mine = [s for s in series if s["product_id"] == pid]
            short = sum(s["projected_shortfall"] for s in mine)
            order = {"critical": 3, "high": 2, "medium": 1, "low": 0}
            worst = max(mine, key=lambda s: (order[s["risk_level"]], -(s["days_of_cover"] or 1e9)))
            cover = f", {worst['days_of_cover']:.1f} days of cover" if worst["days_of_cover"] is not None else ""
            parts.append(f"{pid}: {'projected ' + format(short, '.0f') + ' units short' if short else 'no projected shortfall'} "
                         f"in the next 7 days; most exposed location {worst['warehouse_id']} "
                         f"(risk {worst['risk_level']}{cover}).")
        return " ".join(parts)
    if intent == "supplier" and suppliers:
        s = next((x for x in supplier_risk["suppliers"] if x["supplier_id"] == suppliers[0]), None)
        if s:
            return (f"{s['supplier_id']} is rated {s['risk_level']} supplier risk: {s['on_time_rate']:.0%} of "
                    f"deliveries on time, and {len(s['current_documents'])} current communication(s) on file.")
    if docs["current"]:
        top = docs["current"][0]
        text = f"Most relevant current guidance: {top['doc_id']} ({top['title']}): {top['best_passage']['text']}"
        if docs["superseded"]:
            old = docs["superseded"][0]
            text += f" Note: {old['doc_id']} is superseded" + (
                f" by {', '.join(old['superseded_by'])}." if old.get("superseded_by") else ".")
        return text
    return "The supplied data and documents do not contain enough information to answer this question."


def ask(question: str, *, bundle: DataBundle, fc: ForecastResult, default_shortage: dict,
        supplier_risk: dict, retriever: DocumentRetriever, settings: LLMSettings,
        commitments: list[dict] | None = None, use_llm: bool = True, post: Callable | None = None) -> dict:
    """Answer a planner question. See the module docstring for the flow."""
    q = (question or "").strip()
    if len(q) < 3:
        raise ValueError("Please enter a question of at least 3 characters.")

    # 1. Understand the question.
    ents = extract_entities(q)
    unknown = [p for p in ents["products"] if p not in bundle.products] + \
              [s for s in ents["suppliers"] if s not in bundle.suppliers]
    intent = detect_intent(q, ents)

    # Commitments are planner inputs: re-run Engine 2 with them, otherwise use the cached default.
    shortage = run_shortage(bundle, fc, commitments=commitments) if commitments else default_shortage
    commitments = shortage["commitments"]

    # 2. Focus.
    if intent == "overview":
        focus = [p["product_id"] for p in shortage["rankings"]["emerging_products"][:1]]
    elif intent == "product":
        focus = [p for p in ents["products"] if p in bundle.products][:2]
    elif intent == "supplier":
        focus = sorted({p for s in supplier_risk["suppliers"] if s["supplier_id"] in ents["suppliers"]
                        for d in s["current_documents"] if "delay" in " ".join(d["signals"]).lower()
                        for p in d["products"]})[:1]
    else:
        focus = []
    # Suppliers in scope: named in the question, holding pending POs for the focus product,
    # or (added after retrieval below) named in a current document about the focus product.
    focus_suppliers = sorted(set(ents["suppliers"]) | {
        po["supplier_id"] for s in shortage["series"] if s["product_id"] in focus
        for po in s["receipts"]["purchase_orders"]})

    # 3. Retrieve documents.
    search_ents = {"products": sorted(set(ents["products"]) | set(focus)),
                   "suppliers": focus_suppliers, "warehouses": ents["warehouses"]}
    docs = retriever.search(f"{q} {EXPANSION[intent]}", entities=search_ents, top_k=6)
    if focus or ents["suppliers"]:
        # Make sure EVERY current communication about the focus is included, newest first.
        about = retriever.documents_about(products=focus, suppliers=ents["suppliers"])
        have = {d["doc_id"] for d in docs["current"]}
        docs["current"] += [d for d in about if d["doc_id"] not in have]
        focus_suppliers = sorted(set(focus_suppliers) | {sup for d in about for sup in d["suppliers"]})
        for d in retriever.documents_about(products=focus, suppliers=ents["suppliers"], include_superseded=True):
            if d["status"] != "Current" and d["doc_id"] not in {x["doc_id"] for x in docs["superseded"]}:
                d["superseded_by"] = retriever.replacement_for(d["doc_id"])
                docs["superseded"].append(d)

    # 4. Evidence pack.
    pack = ev.EvidencePack()
    if intent == "overview":
        ev.add_rankings(pack, shortage)
    for sid in [s for s in ents["suppliers"] if s in bundle.suppliers]:
        ev.add_supplier_profile(pack, sid, supplier_risk)
    provisional = []
    comparisons: dict[str, dict] = {}
    overall_wape = float(fc.comparison.loc[fc.selected_model, "wape"])
    for pid in focus:
        mine = [s for s in shortage["series"] if s["product_id"] == pid]
        ev.add_demand(pack, pid, forecast_view(fc, bundle, pid, "ALL"), overall_wape, fc.selected_model)
        ev.add_inventory(pack, pid, mine, bundle.as_of_date.date().isoformat())
        ev.add_purchase_orders(pack, pid, mine)
        qty = sum(c["quantity"] for c in commitments if c["product_id"] == pid) or None
        cmp = compare_suppliers(bundle, pid, quantity=qty, shortage=shortage)
        comparisons[pid] = cmp
        ev.add_supplier_options(pack, pid, cmp)
        ev.add_transfers(pack, pid, shortage["transfers"])
        ev.add_recommendations(pack, cmp["recommendations"])
        provisional += [n["doc_id"] for n in shortage["delay_notices"] if pid in n["products"] and n["provisional"]]
    ev.add_documents(pack, docs["current"])
    ev.add_superseded(pack, docs["superseded"])
    if focus or intent in ("overview", "supplier"):
        ev.add_gaps(pack, focus, bundle, supplier_risk, commitments, sorted(set(provisional)))
        ev.add_assumptions(pack, commitments, shortage["demand_basis"])
    for u in unknown:
        pack.add("gap", "data", f"{u} is not in the dataset, so nothing can be said about it.", ["Data check"])

    valid_suppliers = [x for x in ents["suppliers"] if x in bundle.suppliers]
    insufficient = (not focus and not valid_suppliers) and (not docs["current"] or bool(unknown))
    headline = _headline(intent, focus, shortage, supplier_risk, docs, valid_suppliers, comparisons, unknown)

    # 5. Narrate.
    as_of = bundle.as_of_date.date().isoformat()
    answer = DeterministicNarrator().compose(q, headline, pack, insufficient)
    narrator = {"used": "deterministic", "llm_available": settings.enabled, "model": settings.model or None,
                "status": "not_requested", "detail": None, "latency_ms": None, "validation_errors": [], "usage": None}
    if not settings.enabled:
        narrator["status"] = "llm_disabled"
        narrator["detail"] = settings.public_status()["reason_disabled"]
    elif insufficient:
        narrator["status"] = "skipped_insufficient_evidence"
    elif use_llm:
        llm_answer, meta = OpenAINarrator(settings, post).compose(q, as_of, pack)
        narrator.update(meta)
        if llm_answer:
            answer, narrator["used"] = llm_answer, "openai"
        else:
            narrator["detail"] = (narrator["detail"] or "") + " Fell back to the deterministic narrator."

    return {
        "question": q, "intent": intent, "as_of_date": as_of,
        "focus": {"products": focus, "suppliers": focus_suppliers, "warehouses": ents["warehouses"]},
        "answer": answer, "narrator": narrator,
        "evidence": pack.to_list(),
        "documents": docs,
        "commitments": commitments,
    }
