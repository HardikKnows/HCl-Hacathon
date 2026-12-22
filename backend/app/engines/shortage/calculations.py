"""
Core shortage formulas, written as small pure functions.

"Pure" means: numbers in, numbers out, no data loading, no side effects. That
makes every formula easy to unit-test with hand-calculated examples (see
tests/test_shortage.py) and easy to explain line by line.

THE PROJECTION FORMULA (used for every scenario)
------------------------------------------------
For each day t of the 7-day horizon:

    available(t) = available(t-1) + receipts(t) - demand(t) - commitments(t)
    available(0) = physical stock on hand at the end of the as-of date

`available` is allowed to go NEGATIVE. A negative value is the cumulative
demand that could not be served (the shortage). We do not clip at zero,
because clipping would hide how big the shortage is.

    shortfall      = max(0, -min_t available(t))   (worst point in the week)
    stockout_date  = first day with available(t) < 0
    end_stock      = available(7)

We take the WORST point rather than the end because a receipt on day 6
cannot serve customers who were turned away on day 3.
"""

from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np

from app.core import config


def whole(x: float) -> int:
    """
    Round to whole units, halves AWAY from zero (118.5 -> 119, -118.5 -> -119).
    Python's default rounding sends halves to the nearest EVEN number, which
    made the same quantity display as 118 in one place and 119 in another.
    The frontend uses the same rule (utils/format.js).
    """
    return int(math.copysign(math.floor(abs(x) + 0.5), x))


# ---------------------------------------------------------------------------
# Safety stock
# ---------------------------------------------------------------------------

def safety_stock(sigma_daily: float | None,
                 z: float = config.SAFETY_STOCK_Z,
                 protection_days: int = config.SAFETY_STOCK_PROTECTION_DAYS) -> int:
    """
    Classic safety-stock formula:  SS = z x sigma_daily x sqrt(L)

        z            = 1.65 -> ~95% chance demand during L days does not exceed
                       expectation + SS (assumes roughly normal daily demand)
        sigma_daily  = standard deviation of daily orders (last 28 days)
        L            = protection period = 5 days, the inter-warehouse transfer
                       time (DOC-001): the fastest compliant way to refill.

    sqrt(L) appears because variability over L independent days grows with the
    square root of L, not linearly (variances add, standard deviations don't).
    The result is rounded UP to whole units. The workbook gives no safety-stock
    values, so this is our stated assumption.

    Example (P101 WH-WEST, last 28 days): sigma = 8.715
            -> 1.65 x 8.715 x sqrt(5) = 32.16 -> rounded up to 33 units.
    """
    if sigma_daily is None or not np.isfinite(sigma_daily) or sigma_daily <= 0:
        return 0
    return int(math.ceil(z * sigma_daily * math.sqrt(protection_days)))


# ---------------------------------------------------------------------------
# Day-by-day projection
# ---------------------------------------------------------------------------

@dataclass
class Projection:
    """Result of projecting stock through the horizon under one scenario."""

    dates: list[str]
    receipts: list[float]
    demand: list[float]
    commitments: list[float]
    available: list[float]     # end-of-day projected stock (may be negative)
    supply_total: float        # total receipts counted in this scenario
    end_stock: float           # available on the last day
    min_stock: float           # lowest available value in the horizon
    shortfall: float           # max(0, -min_stock)
    stockout_date: str | None  # first day available < 0, else None

    def to_dict(self) -> dict:
        """JSON-friendly form, with a per-day table for charts."""
        return {
            "supply_total": round(self.supply_total, 1),
            "end_stock": round(self.end_stock, 1),
            "min_stock": round(self.min_stock, 1),
            "shortfall": round(self.shortfall, 1),
            "stockout_date": self.stockout_date,
            "daily": [
                {"date": d, "receipts": round(r, 1), "demand": round(q, 1),
                 "commitments": round(c, 1), "available": round(a, 1)}
                for d, r, q, c, a in zip(self.dates, self.receipts, self.demand,
                                         self.commitments, self.available)
            ],
        }


def project_stock(on_hand: float, dates: list[str], demand: list[float],
                  receipts: list[float], commitments: list[float]) -> Projection:
    """
    Run the day-by-day projection described in the module docstring.

    All lists must have one value per date. on_hand must already be >= 0
    (the engine clips negative recorded stock and raises a data warning).
    """
    if not (len(dates) == len(demand) == len(receipts) == len(commitments)):
        raise ValueError("dates, demand, receipts and commitments must have equal length")
    available, level = [], float(on_hand)
    for r, q, c in zip(receipts, demand, commitments):
        level = level + r - q - c
        available.append(level)
    min_stock = min(available) if available else float(on_hand)
    stockout = next((d for d, a in zip(dates, available) if a < 0), None)
    return Projection(
        dates=list(dates), receipts=[float(x) for x in receipts],
        demand=[float(x) for x in demand], commitments=[float(x) for x in commitments],
        available=available, supply_total=float(sum(receipts)),
        end_stock=available[-1] if available else float(on_hand),
        min_stock=min_stock, shortfall=max(0.0, -min_stock), stockout_date=stockout,
    )


# ---------------------------------------------------------------------------
# Days of cover
# ---------------------------------------------------------------------------

def days_of_cover(on_hand: float, commitments_total: float, avg_daily_demand: float) -> float | None:
    """
    How many days the PHYSICAL stock lasts at the expected daily demand rate.

        days_of_cover = max(on_hand - commitments, 0) / average daily demand

    Commitments are subtracted first because stock reserved for a customer
    order is not available for everyday demand. Returns None when expected
    demand is zero (cover is unlimited, not "infinity days" in a table).
    Receipts are not counted: cover answers "how long can we last if nothing
    arrives?", the planner's key question when a supplier is delayed.
    """
    if avg_daily_demand is None or avg_daily_demand <= 0:
        return None
    return max(on_hand - commitments_total, 0.0) / avg_daily_demand


# ---------------------------------------------------------------------------
# Risk classification
# ---------------------------------------------------------------------------

RISK_ORDER = {"critical": 3, "high": 2, "medium": 1, "low": 0}


def classify_risk(confirmed: Projection, expected: Projection, best: Projection,
                  safety_stock_units: float, upper_band_extra: float) -> tuple[str, list[str]]:
    """
    Classify shortage risk by asking WHICH supply scenario is needed to cope.

        CRITICAL  short even in the BEST CASE: even if every pending PO
                  arrives on time and in full, demand is not covered.
        HIGH      short in the EXPECTED scenario: covered only if overdue,
                  unconfirmed or delay-noticed supply turns up.
        MEDIUM    no expected shortfall, but a thin margin: ending below safety
                  stock, OR relying on POs not yet received (confirmed stock
                  alone is short), OR short if demand hits the top of the 80%
                  forecast band.
        LOW       confirmed physical stock alone covers demand, commitments
                  and safety stock.

    upper_band_extra = (upper edge of the 7-day band) - (7-day demand used).

    Returns (level, list of plain-English reasons).
    """
    reasons: list[str] = []
    if best.shortfall > 0:
        reasons.append(f"Short by {whole(best.shortfall)} units even if every pending PO arrives "
                       f"on time and in full (best case).")
        return "critical", reasons
    if expected.shortfall > 0:
        reasons.append(f"Short by {whole(expected.shortfall)} units with expected supply; covered "
                       f"only if uncertain supply arrives (best case).")
        return "high", reasons

    if expected.end_stock < safety_stock_units:
        reasons.append(f"Ends the week at {whole(expected.end_stock)} units, below the "
                       f"{whole(safety_stock_units)}-unit safety stock.")
    elif confirmed.end_stock < safety_stock_units:
        # Expected supply keeps it above safety stock, but physical stock alone does not.
        if confirmed.shortfall > 0:
            reasons.append(f"Physical stock alone is short by {whole(confirmed.shortfall)} units; "
                           f"relies on open POs arriving as expected.")
        else:
            reasons.append(f"Physical stock alone ends at {whole(confirmed.end_stock)} units, below "
                           f"the {whole(safety_stock_units)}-unit safety stock; relies on open POs.")
    if expected.min_stock - upper_band_extra < 0:
        reasons.append(f"Would run short if demand reaches the top of the 80% forecast band "
                       f"(+{whole(upper_band_extra)} units).")
    if reasons:
        return "medium", reasons

    reasons.append(f"Physical stock covers forecast demand, commitments and safety stock "
                   f"(ends at {whole(confirmed.end_stock)} units with no receipts).")
    return "low", reasons
