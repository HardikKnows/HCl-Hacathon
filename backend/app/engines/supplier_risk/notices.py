"""
Supplier communications: which documents talk about which supplier, and what
kind of signal each one carries.

APPROACH: A TRANSPARENT RULE TABLE
----------------------------------
The workbook has 9 supplier-related documents of one or two sentences each.
For that volume a short keyword rule table is more trustworthy than a model:
every classification can be traced to the exact phrase that triggered it, and
a test pins each one. Each rule is (key, label, regex, risk points, severity).

CURRENT vs SUPERSEDED
---------------------
Only CURRENT documents generate risk signals. Superseded documents (DOC-005:
S201's old "normal delivery within seven days" bulletin) are listed as HISTORY,
so the planner can see what changed, but they never count as a current
commitment.
"""

from __future__ import annotations

import re

import pandas as pd

from app.utils.text import parse_day_range, parse_working_days

# (key, label shown to the planner, pattern, risk points, severity)
NOTICE_RULES = [
    ("delay", "Delay notice", r"\bdelay", 3, "critical"),
    ("no_recovery_date", "No firm recovery date", r"not confirmed a firm recovery date", 1, "warning"),
    ("capacity", "Capacity advisory", r"capacity reduction", 1, "warning"),
    ("variability", "Delivery variability", r"variability", 1, "info"),
    ("unconfirmed_terms", "Terms not yet confirmed",
     r"subject to written confirmation|do not assume delivery", 1, "warning"),
    ("offer", "Alternative supply offer", r"\boffers?\b.*\bsupply\b", 0, "info"),
    ("stable", "Stable operations", r"stable operations", 0, "info"),
]


def classify_text(text: str) -> list[dict]:
    """Return every rule that matches the text, as {key, label, points, severity}."""
    hits = []
    for key, label, pattern, points, severity in NOTICE_RULES:
        if re.search(pattern, text or "", re.IGNORECASE):
            hits.append({"key": key, "label": label, "points": points, "severity": severity})
    return hits


def supplier_documents(documents: pd.DataFrame) -> pd.DataFrame:
    """
    One row per (document, supplier it mentions), with signals and parsed facts.

    Columns: Document_ID, Document_Type, Title, effective_date, Status,
    is_current, supplier, products, signals, day_range, working_days, text.
    day_range is e.g. (8, 12) from "8 to 12 days"; working_days is e.g. 3
    from "in three working days". Both are None when not stated.
    """
    rows = []
    for _, d in documents.iterrows():
        for sup in d["suppliers"]:
            rows.append({
                "Document_ID": d["Document_ID"], "Document_Type": d["Document_Type"],
                "Title": d["Title"], "effective_date": d["effective_date"], "Status": d["Status"],
                "is_current": bool(d["is_current"]), "supplier": sup, "products": d["products"],
                "signals": classify_text(d["Document_Text"]),
                "day_range": parse_day_range(d["Document_Text"]),
                "working_days": parse_working_days(d["Document_Text"]),
                "text": d["Document_Text"],
            })
    return pd.DataFrame(rows)


def doc_brief(row: pd.Series) -> dict:
    """JSON-friendly summary of one supplier document."""
    return {
        "doc_id": row["Document_ID"], "type": row["Document_Type"], "title": row["Title"],
        "effective_date": row["effective_date"].date().isoformat(), "status": row["Status"],
        "products": row["products"], "signals": [s["label"] for s in row["signals"]],
        "text": row["text"],
    }
