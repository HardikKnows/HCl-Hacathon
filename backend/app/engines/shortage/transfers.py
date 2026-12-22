"""
Inter-warehouse transfer recommendations.

THE QUESTION
------------
"One warehouse has spare inventory, while another may be short" (brief).
Can we move stock from the spare one to the short one, safely and in time?

THE RULES (every recommendation shows each check and whether it passed)
------------------------------------------------------------------------
1. DESTINATION NEED. A warehouse needs stock if its EXPECTED-scenario stock
   at the end of the horizon is below its safety stock:
       need = ceil(max(0, safety_stock - expected_end_stock))
2. SOURCE SURPLUS. A warehouse can give only what it does not need itself.
   Protection uses the STRESS case on purpose (DOC-007: "Transfer requests
   must not assume all on-hand stock is available"):
       protected = upper edge of its planning demand band (7 days)
                   + its own customer commitments + its safety stock
       surplus   = floor(max(0, physical on_hand - protected))
   Only physical stock counts. We never give away stock that has not arrived.
   A warehouse that itself has a need is never used as a source.
3. QUANTITY = min(destination need, source surplus). If the surplus is too
   small the recommendation is marked "partial".
4. TIMING. Dispatch the day after approval; arrival = dispatch + 5 calendar
   days (DOC-001; the 2-day rule in DOC-013 is superseded and not used).
   The transfer must arrive by the customer deadline (earliest commitment due
   date, or the end of the horizon). If the destination runs out BEFORE the
   transfer arrives, the units short before arrival cannot be fixed by it,
   and we say so.
5. NO SHORTAGE MOVED. After the transfer the source must still end the week at
   or above its safety stock under stress demand. This holds by construction
   (rule 2) and is re-checked explicitly.

Policy documents are cited only if they are still CURRENT in the workbook.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math

import pandas as pd

from app.core import config
from app.engines.shortage.calculations import Projection, project_stock, whole


@dataclass
class WarehouseState:
    """Everything the planner needs to know about one product at one warehouse."""

    warehouse_id: str
    on_hand: float
    safety_stock: float
    stress_demand_7d: float          # upper edge of the planning demand band
    commitments_total: float
    commitment_deadline: str | None  # earliest commitment due date, if any
    expected: Projection             # EXPECTED-scenario projection
    dates: list[str]
    demand: list[float]              # daily demand used in the projection
    expected_receipts: list[float]   # daily expected receipts
    commitments: list[float] = field(default_factory=list)


def destination_need(s: WarehouseState) -> int:
    """Units required to bring expected end-of-week stock back up to safety stock."""
    return int(math.ceil(max(0.0, s.safety_stock - s.expected.end_stock)))


def source_surplus(s: WarehouseState) -> int:
    """Physical units a warehouse can release after protecting its own stress needs."""
    protected = s.stress_demand_7d + s.commitments_total + s.safety_stock
    return int(math.floor(max(0.0, s.on_hand - protected)))


def _current_docs(documents: pd.DataFrame) -> set[str]:
    return set(documents.loc[documents["is_current"], "Document_ID"])


def _policy_notes(src: str, dst: str, arrival: pd.Timestamp, urgent: bool, current: set[str]) -> list[dict]:
    """Collect the warehouse/transfer policies that apply, each with its source document."""
    notes = []
    if "DOC-001" in current:
        notes.append({"doc": "DOC-001", "note": (
            f"Transfers take {config.TRANSFER_LEAD_TIME_DAYS} calendar days; availability must be "
            "checked against origin safety stock." + (
                " This request is URGENT (destination is projected to run short this week): "
                "logistics manager approval required." if urgent else ""))})
    if src == "WH-NORTH" and "DOC-007" in current:
        notes.append({"doc": "DOC-007", "note": (
            "WH-NORTH must keep a buffer for confirmed local orders: its stress demand, commitments "
            "and safety stock are protected before any stock is released.")})
    if src == "WH-WEST" and "DOC-020" in current:
        notes.append({"doc": "DOC-020", "note": (
            "WH-WEST stock is allocated to regional commitments first: validate availability "
            "with local planning before releasing.")})
    if dst == "WH-SOUTH" and "DOC-008" in current:
        weekend = arrival.day_of_week >= 5
        notes.append({"doc": "DOC-008", "note": (
            f"WH-SOUTH receives routine transfers on weekdays. Planned arrival "
            f"{arrival.date().isoformat()} is a {arrival.day_name()}"
            + (": weekend arrival requires advance coordination." if weekend else ".")
            + " Receiving capacity is limited during planned maintenance.")})
    return notes


def plan_transfers(product_id: str, states: list[WarehouseState], documents: pd.DataFrame,
                   as_of: pd.Timestamp, horizon_end: pd.Timestamp) -> list[dict]:
    """
    Recommend transfers for ONE product across its warehouses.

    Greedy allocation: destinations with the largest need are served first,
    each from the source with the largest remaining surplus. With three
    warehouses this is optimal in practice and easy to explain.

    Returns a list of dicts. Each has a ``status``:
        "recommended"  all checks pass
        "partial"      helps, but cannot fully cover the need or arrives after
                       the projected stockout
        "not_feasible" cannot arrive before the customer deadline
        "no_source"    the destination needs stock but no warehouse has surplus
                       (a transfer would only move the shortage)
    """
    current = _current_docs(documents)
    dispatch = as_of + pd.Timedelta(days=config.TRANSFER_DISPATCH_DELAY_DAYS)
    arrival = dispatch + pd.Timedelta(days=config.TRANSFER_LEAD_TIME_DAYS)
    arrival_iso = arrival.date().isoformat()

    needs = {s.warehouse_id: destination_need(s) for s in states}
    # Only warehouses without a need of their own can act as sources.
    surplus = {s.warehouse_id: (source_surplus(s) if needs[s.warehouse_id] == 0 else 0) for s in states}
    by_wh = {s.warehouse_id: s for s in states}
    out: list[dict] = []

    for dst in sorted((w for w, n in needs.items() if n > 0), key=lambda w: -needs[w]):
        d = by_wh[dst]
        remaining = needs[dst]
        deadline = min(d.commitment_deadline or horizon_end.date().isoformat(),
                       horizon_end.date().isoformat())
        sources = sorted((w for w in surplus if w != dst and surplus[w] > 0), key=lambda w: -surplus[w])

        if not sources:
            out.append({
                "product_id": product_id, "from_warehouse": None, "to_warehouse": dst,
                "quantity": 0, "status": "no_source", "need": needs[dst],
                "summary": (f"{dst} needs {needs[dst]} units but no other warehouse has {product_id} "
                            "stock above its own protected level. A transfer would only move the "
                            "shortage; consider expediting or alternative supply instead."),
                "checks": [], "policy_notes": [],
            })
            continue

        for src in sources:
            if remaining <= 0:
                break
            s = by_wh[src]
            qty = min(remaining, surplus[src])
            surplus_before = surplus[src]
            surplus[src] -= qty
            remaining -= qty

            # Destination after transfer: re-run the projection with the
            # transferred units added on the arrival day (if inside the horizon).
            extra = [qty if day == arrival_iso else 0.0 for day in d.dates]
            after = project_stock(d.on_hand, d.dates, d.demand,
                                  [r + e for r, e in zip(d.expected_receipts, extra)], d.commitments)
            # Shortage that happens BEFORE the transfer lands cannot be fixed by it.
            before_arrival = [a for day, a in zip(d.dates, d.expected.available) if day < arrival_iso]
            unmet_before_arrival = max(0.0, -min(before_arrival)) if before_arrival else 0.0
            source_end_after = s.on_hand - qty - s.stress_demand_7d - s.commitments_total

            arrives_by_deadline = arrival_iso <= deadline
            arrives_before_stockout = d.expected.stockout_date is None or arrival_iso <= d.expected.stockout_date
            checks = [
                {"check": "Source surplus", "passed": surplus_before > 0, "detail": (
                    f"{src} holds {whole(s.on_hand)} units; protected {whole(s.stress_demand_7d)} (stress demand) "
                    f"+ {whole(s.commitments_total)} (commitments) + {whole(s.safety_stock)} (safety stock); "
                    f"surplus {surplus_before} units.")},
                {"check": "Destination shortage", "passed": True, "detail": (
                    f"{dst} is projected to end the week at {whole(d.expected.end_stock)} units vs "
                    f"{whole(d.safety_stock)} safety stock: needs {needs[dst]} units.")},
                {"check": "Arrives before deadline", "passed": arrives_by_deadline, "detail": (
                    f"Dispatch {dispatch.date().isoformat()}, arrive {arrival_iso} "
                    f"({config.TRANSFER_LEAD_TIME_DAYS} days, DOC-001); deadline {deadline}.")},
                {"check": "Arrives before stockout", "passed": arrives_before_stockout, "detail": (
                    "No stockout projected before arrival." if arrives_before_stockout else
                    f"{dst} is projected to run out on {d.expected.stockout_date}, before the transfer "
                    f"arrives: {whole(unmet_before_arrival)} units of demand before arrival cannot be "
                    "served by this transfer.")},
                {"check": "No shortage moved to source", "passed": source_end_after >= s.safety_stock,
                 "detail": (f"{src} still ends the week at {whole(source_end_after)} units under stress "
                            f"demand, vs {whole(s.safety_stock)} safety stock.")},
            ]
            if not arrives_by_deadline:
                status = "not_feasible"
            elif not arrives_before_stockout or remaining > 0:
                status = "partial"
            else:
                status = "recommended"

            out.append({
                "product_id": product_id, "from_warehouse": src, "to_warehouse": dst,
                "quantity": int(qty), "status": status, "need": needs[dst],
                "dispatch_date": dispatch.date().isoformat(), "arrival_date": arrival_iso,
                "source_on_hand": round(s.on_hand, 1), "source_remaining_on_hand": round(s.on_hand - qty, 1),
                "source_end_after_stress": round(source_end_after, 1),
                "source_safety_stock": round(s.safety_stock, 1),
                "destination_end_before": round(d.expected.end_stock, 1),
                "destination_end_after": round(after.end_stock, 1),
                "destination_safety_stock": round(d.safety_stock, 1),
                "unmet_before_arrival": round(unmet_before_arrival, 1),
                "summary": (f"Move {qty} units of {product_id} from {src} to {dst}, arriving {arrival_iso}. "
                            f"{dst} would end the week at {whole(after.end_stock)} units (was "
                            f"{whole(d.expected.end_stock)}); {src} keeps {whole(s.on_hand - qty)} units on hand."),
                "checks": checks,
                "policy_notes": _policy_notes(src, dst, arrival, d.expected.stockout_date is not None, current),
            })

        if remaining > 0 and out and out[-1]["to_warehouse"] == dst and out[-1]["status"] != "no_source":
            out[-1]["summary"] += (f" Available surplus covers only part of the need: "
                                   f"{remaining} units still uncovered.")
    return out
