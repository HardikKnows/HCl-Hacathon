"""
Future supply: which purchase orders can be counted, in which scenario.

THE THREE SUPPLY SCENARIOS (approved design)
--------------------------------------------
    CONFIRMED  = physical stock on hand only. No unreceived PO is counted.
    EXPECTED   = CONFIRMED + open POs we have good reason to believe will
                 arrive inside the horizon (see the rules below).
    BEST CASE  = EXPECTED + every other pending PO that COULD arrive inside
                 the horizon: overdue, unconfirmed, or covered by a supplier
                 delay notice. Optimistic by design, never "available stock".

The scenarios are NESTED: confirmed is inside expected, which is inside best
case. So "best case short" means "short even if everything goes right".

HOW EACH PENDING PO IS CLASSIFIED (exactly one category per PO)
----------------------------------------------------------------
Rules are checked in this order; the first that matches wins:

  1. unconfirmed     Delivery_Status == "Unconfirmed". The promised date is
                     usually weeks past and we cannot tell if the goods are
                     coming, were cancelled, or arrived unrecorded.
  2. notice_affected The supplier has a CURRENT delay notice for this product
                     (e.g. DOC-004: S201 / P101, "8 to 12 days", provisional),
                     or the PO's Supplier_Notice_Ref points to one.
  3. overdue         Open, and the promised date is already before as-of.
  4. expected        Open, and the EXPECTED arrival is inside the horizon.
  5. beyond_horizon  Open, but expected to arrive after the horizon.

Only category 4 enters the EXPECTED scenario. Categories 1-3 enter BEST CASE
only. Category 5 enters BEST CASE only if its PROMISED date is in the horizon
(i.e. if the supplier is perfectly on time).

EXPECTED ARRIVAL AND QUANTITY (estimates, labelled as such)
-----------------------------------------------------------
    expected_arrival = promised date + ceil(supplier's average delay)
    expected_qty     = ordered units x supplier's historical unit fill rate
Both come from the supplier's own delivery history (supplier_reliability).
We round the delay UP, which is conservative. Best case uses the full ordered
quantity on the promised date (or tomorrow, if the promised date has passed).

WHY THERE IS NO DOUBLE-COUNTING
-------------------------------
* Delivered POs are excluded: their goods are already in on-hand stock.
* Each pending PO is one row with one category, and each scenario adds a PO's
  quantity at most once (a boolean column per scenario).
* Known limitation: the audit showed inventory receipts do not match PO
  deliveries at all, so we cannot prove an "open" PO was not received under a
  different record. This is stated in the assumptions list.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import re

import pandas as pd

from app.utils.text import parse_day_range

# A notice counts as a DELAY notice if its text talks about a delay.
_DELAY_RE = re.compile(r"\bdelay", re.IGNORECASE)


# Columns returned by classify_pending_pos (kept explicit for empty results).
PO_COLUMNS = [
    "PO_ID", "Supplier_ID", "Product_ID", "Warehouse_ID", "Delivery_Status", "Promised_Date",
    "Ordered_Units", "category", "reason", "notice_doc", "in_expected", "expected_arrival",
    "expected_qty", "in_best_case", "best_arrival", "best_qty",
]


@dataclass
class DelayNotice:
    """A current supplier delay notice, parsed from Operational_Documents."""

    doc_id: str
    title: str
    effective_date: str
    suppliers: list[str]
    products: list[str]
    delay_min_days: int | None    # e.g. 8, parsed from "8 to 12 days"; None if not stated
    delay_max_days: int | None
    provisional: bool             # the notice itself says dates are not confirmed
    text: str
    related_docs: list[str] = field(default_factory=list)  # other current docs on the same supplier+product


def active_delay_notices(documents: pd.DataFrame) -> list[DelayNotice]:
    """
    Find CURRENT supplier notices that announce a delay.

    Superseded documents (e.g. DOC-005, the old "normal delivery within seven
    days" bulletin) are excluded by the is_current filter, so an outdated
    promise can never override a newer delay warning.
    """
    current = documents[documents["is_current"]]
    notices = []
    for _, d in current[current["Document_Type"].eq("Supplier Notice")].iterrows():
        text = d["Document_Text"]
        if not _DELAY_RE.search(text):
            continue
        # Day range such as "8 to 12 days" (digits or words), shared parser in utils/text.py.
        rng = parse_day_range(text)
        # Other current documents about the same supplier AND product, e.g. the
        # S201 follow-up email DOC-011 ("no firm recovery date"), are attached
        # as supporting evidence.
        related = current[
            (current["Document_ID"] != d["Document_ID"])
            & current["suppliers"].apply(lambda s: bool(set(s) & set(d["suppliers"])))
            & current["products"].apply(lambda p: bool(set(p) & set(d["products"])))
        ]["Document_ID"].tolist()
        notices.append(DelayNotice(
            doc_id=d["Document_ID"], title=d["Title"],
            effective_date=d["effective_date"].date().isoformat(),
            suppliers=d["suppliers"], products=d["products"],
            delay_min_days=rng[0] if rng else None,
            delay_max_days=rng[1] if rng else None,
            provisional="provisional" in text.lower() or "not yet been confirmed" in text.lower(),
            text=text, related_docs=related,
        ))
    return notices


def _matching_notice(po: pd.Series, notices: list[DelayNotice]) -> DelayNotice | None:
    """Return the delay notice covering this PO, if any."""
    for n in notices:
        if po.get("Supplier_Notice_Ref") == n.doc_id:
            return n
        if po["Supplier_ID"] in n.suppliers and po["Product_ID"] in n.products:
            return n
    return None


def classify_pending_pos(
    deliveries: pd.DataFrame,
    notices: list[DelayNotice],
    reliability: pd.DataFrame,
    as_of: pd.Timestamp,
    horizon_end: pd.Timestamp,
) -> pd.DataFrame:
    """
    Classify every not-yet-delivered PO into one supply category.

    Args:
        deliveries:  cleaned Supplier_Deliveries (loader output).
        notices:     current delay notices (active_delay_notices).
        reliability: per-supplier KPIs (supplier_reliability).
        as_of:       planning "today" (last data date).
        horizon_end: last day of the planning horizon (as_of + 7).

    Returns one row per pending PO with columns:
        PO_ID, Supplier_ID, Product_ID, Warehouse_ID, Delivery_Status,
        Promised_Date, Ordered_Units, category, reason, notice_doc,
        in_expected, expected_arrival, expected_qty,
        in_best_case, best_arrival, best_qty
    """
    pending = deliveries[~deliveries["is_delivered"]].copy()
    first_day = as_of + pd.Timedelta(days=1)
    rows = []
    for _, po in pending.iterrows():
        rel = reliability.loc[po["Supplier_ID"]] if po["Supplier_ID"] in reliability.index else None
        # Expected timing/quantity from the supplier's own track record.
        avg_delay = float(rel["avg_delay_days"]) if rel is not None else 0.0
        fill = float(rel["unit_fill_rate"]) if rel is not None else 1.0
        expected_arrival = po["Promised_Date"] + pd.Timedelta(days=math.ceil(max(avg_delay, 0)))
        expected_qty = round(po["Ordered_Units"] * fill)
        # Best case: arrives in full on the promised date, or tomorrow if that date has passed.
        best_arrival = max(po["Promised_Date"], first_day)

        notice = _matching_notice(po, notices)
        promised = po["Promised_Date"].date().isoformat()
        if po["Delivery_Status"] == "Unconfirmed":
            category = "unconfirmed"
            reason = (f"Status 'Unconfirmed'; promised {promised} "
                      f"({(as_of - po['Promised_Date']).days} days ago), no delivery recorded.")
        elif notice is not None:
            category = "notice_affected"
            window = ""
            if notice.delay_min_days is not None:
                lo = po["Promised_Date"] + pd.Timedelta(days=notice.delay_min_days)
                hi = po["Promised_Date"] + pd.Timedelta(days=notice.delay_max_days)
                window = (f" If the notice applies, arrival moves to {lo.date().isoformat()}–"
                          f"{hi.date().isoformat()} (+{notice.delay_min_days} to "
                          f"+{notice.delay_max_days} days).")
            reason = (f"{notice.doc_id} ({'provisional ' if notice.provisional else ''}delay notice) "
                      f"covers {po['Supplier_ID']} / {po['Product_ID']}; promised {promised}." + window)
        elif po["Promised_Date"] < as_of:
            category = "overdue"
            reason = f"Open but promised {promised}, {(as_of - po['Promised_Date']).days} days ago; no new date."
        elif expected_arrival <= horizon_end:
            category = "expected"
            reason = (f"Open, promised {promised}; expected {expected_arrival.date().isoformat()} after "
                      f"{po['Supplier_ID']}'s average delay of {avg_delay:.1f} days; "
                      f"{fill:.0%} historical fill rate applied.")
        else:
            category = "beyond_horizon"
            reason = (f"Open, promised {promised}; expected {expected_arrival.date().isoformat()}, "
                      f"after the horizon ends on {horizon_end.date().isoformat()}.")

        rows.append({
            "PO_ID": po["PO_ID"], "Supplier_ID": po["Supplier_ID"],
            "Product_ID": po["Product_ID"], "Warehouse_ID": po["Warehouse_ID"],
            "Delivery_Status": po["Delivery_Status"], "Promised_Date": po["Promised_Date"],
            "Ordered_Units": int(po["Ordered_Units"]),
            "category": category, "reason": reason,
            "notice_doc": notice.doc_id if notice else None,
            "in_expected": category == "expected",
            "expected_arrival": expected_arrival if category == "expected" else pd.NaT,
            "expected_qty": expected_qty if category == "expected" else 0,
            # Best case counts anything that could physically arrive inside the horizon.
            "in_best_case": best_arrival <= horizon_end,
            "best_arrival": best_arrival,
            "best_qty": int(po["Ordered_Units"]),
        })
    # Fixed column list so an empty result (no pending POs) still has the right shape.
    return pd.DataFrame(rows, columns=PO_COLUMNS)
