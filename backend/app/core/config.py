"""
Central configuration for the Supply Chain Intelligence backend.

WHY THIS MODULE EXISTS
----------------------
Every number that is an *assumption* (rather than something read from the
dataset) lives here, in one place, with a comment saying where it came from.
When a judge asks "why 7 days?" or "why z = 1.65?", the answer is in this file.

Values come from three sources, and each constant is labelled with one:
  [BRIEF]    - stated in the official challenge PDF
  [DOC-xxx]  - stated in an operational document in the Excel workbook
  [ASSUMPTION] - our own modelling choice, which we must disclose in the demo

Any value can be overridden with an environment variable, so we never have to
edit code to point at a different workbook.
"""

from pathlib import Path
import os

# ---------------------------------------------------------------------------
# File locations
# ---------------------------------------------------------------------------

# BACKEND_DIR = .../backend ; REPO_ROOT = the folder that contains backend/,
# frontend/ and Usecase/. We compute it from this file's location so the app
# works no matter which directory uvicorn is started from.
BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_DIR.parent

# The workbook supplied by the hackathon organisers. It has three sheets:
# Demand_Inventory, Supplier_Deliveries and Operational_Documents.
DATASET_PATH = Path(
    os.getenv(
        "SCI_DATASET_PATH",
        REPO_ROOT / "Usecase" / "IIT_Supply_Chain_Hackathon_Dataset 1.xlsx",
    )
)

# Sheet names exactly as they appear in the workbook. Kept as constants so a
# typo produces one clear error at load time instead of a KeyError deep inside
# an engine.
SHEET_DEMAND = "Demand_Inventory"
SHEET_DELIVERIES = "Supplier_Deliveries"
SHEET_DOCUMENTS = "Operational_Documents"

# ---------------------------------------------------------------------------
# Planning horizon
# ---------------------------------------------------------------------------

# [BRIEF] "An important customer order is due within seven days" and the
# business question asks about "next week". So every forecast and every
# shortage projection looks 7 days past the last date in the data.
FORECAST_HORIZON_DAYS = int(os.getenv("SCI_HORIZON_DAYS", 7))

# ---------------------------------------------------------------------------
# Inventory policy assumptions
# ---------------------------------------------------------------------------

# [DOC-001] "Inter-warehouse transfers normally require five calendar days."
# DOC-013 (an older policy that claimed two-day emergency transfers) is marked
# Superseded, so we deliberately do NOT use 2 days anywhere.
TRANSFER_LEAD_TIME_DAYS = 5

# [ASSUMPTION] Safety stock service level. z = 1.65 corresponds to a ~95%
# probability of not running out during the protection period, assuming
# daily demand is roughly normally distributed. The workbook gives no numeric
# safety-stock values (DOC-001 and DOC-007 mention a buffer but no quantity),
# so we have to derive one and must say so.
SAFETY_STOCK_Z = 1.65

# [ASSUMPTION] Protection period for safety stock, in days. We use the
# transfer lead time (5 days): if a warehouse starts running low, the fastest
# compliant fix is an inter-warehouse transfer, which takes 5 days (DOC-001).
SAFETY_STOCK_PROTECTION_DAYS = TRANSFER_LEAD_TIME_DAYS

# [ASSUMPTION] A transfer approved on the as-of date is dispatched the next
# day. With the 5-day transit time from DOC-001, stock approved on Mon 28 Sep
# leaves on 29 Sep and arrives on Sun 4 Oct, inside the 7-day horizon.
TRANSFER_DISPATCH_DELAY_DAYS = 1

# ---------------------------------------------------------------------------
# Shortage-engine assumptions
# ---------------------------------------------------------------------------

# [ASSUMPTION] Look-back window for the daily demand variability (sigma) used
# in the safety-stock formula. 28 days = 4 full weeks, so every weekday is
# represented equally.
SAFETY_STOCK_SIGMA_WINDOW_DAYS = 28

# [ASSUMPTION] Days-of-cover bands used by the emerging-risk triage score.
# < 7 days: stock runs out inside the planning week.
# < 12 days: stock runs out before a transfer started after next week could
#            arrive (7-day horizon + 5-day transfer, DOC-001).
# < 21 days: three weeks; worth watching if supply is disrupted.
# A location with 21+ days of cover is not where next week's risk will
# materialise, so its emerging-risk score is set to zero (drivers still listed).
COVER_CRITICAL_DAYS = 7
COVER_TIGHT_DAYS = FORECAST_HORIZON_DAYS + TRANSFER_LEAD_TIME_DAYS  # 12
COVER_WATCH_DAYS = 21

# [DEMO ONLY - NOT DATA] DOC-012 says a priority P101 customer order is due
# within seven days but gives NO quantity and NO warehouse. Customer
# commitments therefore default to ZERO. This preset exists only so the demo
# can show how a commitment changes the picture; the UI labels it as
# hypothetical. Change or remove it freely.
DEMO_COMMITMENT_SCENARIOS = [
    {
        "id": "demo_p101_west_150",
        "label": "Hypothetical: 150-unit priority P101 order at WH-WEST, due in 7 days",
        "note": ("Illustrative value chosen for the demo. The real order quantity and "
                 "location are not in the dataset (DOC-012 gives neither)."),
        "commitments": [{"product_id": "P101", "warehouse_id": "WH-WEST", "quantity": 150}],
    },
]

# ---------------------------------------------------------------------------
# Supplier-risk assumptions (Engine 3)
# ---------------------------------------------------------------------------

# [ASSUMPTION] A new purchase order decided on the as-of date is placed the
# next day (same convention as transfers), i.e. Tue 29 Sep 2026.
PO_PLACEMENT_DELAY_DAYS = 1

# [ASSUMPTION] Window for the "recent vs earlier" on-time trend, and the
# minimum change (percentage points) before we call it a trend. ~30 POs per
# window per supplier, so smaller changes are treated as noise.
SUPPLIER_TREND_WINDOW_DAYS = 30
SUPPLIER_TREND_MIN_CHANGE = 0.10

# [ASSUMPTION] Supplier risk points from PERFORMANCE (document signals have
# their own points in engines/supplier_risk/notices.py):
#   on-time rate at least 5 points below the fleet       +1
#   1 in 10 orders 7+ days late (p90 delay >= 7)         +1
#   unit fill rate at least 1 point below the fleet      +1
#   3+ open POs already overdue                          +1
#   3+ POs stuck in "Unconfirmed"                        +1
#   on-time trend down by 10+ points                     +1
# Levels: 4+ = high, 2-3 = medium, 0-1 = low.
SUPPLIER_ON_TIME_GAP = 0.05
SUPPLIER_TAIL_DELAY_DAYS = 7
SUPPLIER_FILL_GAP = 0.01
SUPPLIER_STUCK_PO_COUNT = 3
SUPPLIER_RISK_HIGH = 4
SUPPLIER_RISK_MEDIUM = 2

# The brief states the primary supplier "normally provides 35% of required
# components". Kept here so the contradiction check can quote it exactly.
BRIEF_PRIMARY_SUPPLIER_SHARE = 0.35

# ---------------------------------------------------------------------------
# Demand-signal assumptions
# ---------------------------------------------------------------------------

# [ASSUMPTION] A product/warehouse is flagged as "surging" when its average
# daily orders over the last 7 days are at least 25% above the average of the
# 28 days before that. The brief describes a 40% rise; 25% is a lower trip
# wire so the planner is warned before a surge reaches that size.
SURGE_RATIO_THRESHOLD = 1.25
SURGE_RECENT_WINDOW_DAYS = 7
SURGE_BASELINE_WINDOW_DAYS = 28

# ---------------------------------------------------------------------------
# API / CORS
# ---------------------------------------------------------------------------

# The React dev server (Vite) runs on port 5173 by default. The browser blocks
# cross-origin calls unless the backend explicitly allows that origin.
CORS_ORIGINS = os.getenv(
    "SCI_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
).split(",")
