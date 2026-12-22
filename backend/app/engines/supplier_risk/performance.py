"""
Supplier delivery performance (shared by Engine 2 and Engine 3).

The shortage engine (Engine 2) needs two facts about each supplier to turn an
open purchase order into an EXPECTED receipt:
  * how late the supplier usually is   -> shifts the expected arrival date
  * what share of units usually arrives -> scales the expected quantity

The supplier-risk engine (Engine 3) uses the same numbers, and more, for its
scorecard, so they are computed in ONE place to guarantee both pages agree.

KPI DEFINITIONS (all in calendar days / fractions)
--------------------------------------------------
    on_time_rate      delivered POs with actual <= promised / delivered POs
    avg_delay_days    mean(actual - promised) over delivered POs (on-time = 0)
    p90_delay_days    90th percentile of the delay: "1 in 10 orders is at least
                      this late". It captures tail risk that the average hides.
    unit_fill_rate    sum(delivered units) / sum(ordered units), delivered POs
    full_fill_share   share of delivered POs that arrived complete
    lead times        actual - order date; p10 / median / p90 describe the spread
    cost_index        unit cost / standard cost of the same product, where the
                      standard cost is the median across suppliers (1.25 = +25%)

Performance KPIs use DELIVERED POs only: open and unconfirmed POs have no
outcome yet, so they are reported separately as "outstanding".
"""

import pandas as pd


def supplier_reliability(deliveries: pd.DataFrame) -> pd.DataFrame:
    """
    Core per-supplier KPIs (used by the shortage engine for expected receipts).

    Returns a DataFrame indexed by Supplier_ID with delivered_pos, on_time_rate,
    avg_delay_days, max_delay_days, unit_fill_rate and avg_lead_days.
    """
    done = deliveries[deliveries["is_delivered"]]
    grouped = done.groupby("Supplier_ID")
    return pd.DataFrame({
        "delivered_pos": grouped.size(),
        "on_time_rate": grouped["delay_days"].apply(lambda s: (s <= 0).mean()),
        "avg_delay_days": grouped["delay_days"].mean(),
        "max_delay_days": grouped["delay_days"].max(),
        "unit_fill_rate": grouped["Delivered_Units"].sum() / grouped["Ordered_Units"].sum(),
        "avg_lead_days": grouped["lead_time_days"].mean(),
    })


def standard_costs(deliveries: pd.DataFrame) -> pd.Series:
    """
    Standard unit cost per product = median unit cost across suppliers.

    In this dataset five suppliers charge the same price per product and S206
    charges exactly 25% more, so the median is the normal price (P101: 430 INR).
    """
    per_supplier = deliveries.groupby(["Product_ID", "Supplier_ID"])["Unit_Cost_INR"].median()
    return per_supplier.groupby("Product_ID").median()


def supplier_scorecard_metrics(deliveries: pd.DataFrame, as_of: pd.Timestamp,
                               recent_days: int = 30) -> pd.DataFrame:
    """
    Full supplier scorecard, one row per supplier.

    Adds to supplier_reliability: delay percentiles, lead-time spread, full-fill
    share, cost index, outstanding (open/overdue/unconfirmed) POs and a
    recent-vs-prior on-time comparison.

    TREND: on-time rate for POs PROMISED in the last ``recent_days`` days vs
    all earlier delivered POs. With ~30 POs per window this is a weak signal,
    so it only raises a flag when the change is at least 10 percentage points.
    """
    done = deliveries[deliveries["is_delivered"]].copy()
    std = standard_costs(deliveries)
    deliveries = deliveries.assign(cost_index=deliveries["Unit_Cost_INR"] / deliveries["Product_ID"].map(std))
    g = done.groupby("Supplier_ID")
    pending = deliveries[~deliveries["is_delivered"]]
    open_pending = pending[pending["Delivery_Status"] == "Open"]
    overdue = open_pending[open_pending["is_overdue"]]
    unconfirmed = pending[pending["Delivery_Status"] == "Unconfirmed"]

    recent_cut = as_of - pd.Timedelta(days=recent_days)
    recent = done[done["Promised_Date"] > recent_cut]
    prior = done[done["Promised_Date"] <= recent_cut]

    out = supplier_reliability(deliveries).join(pd.DataFrame({
        "pos_total": deliveries.groupby("Supplier_ID").size(),
        "late_pos": g["delay_days"].apply(lambda s: int((s > 0).sum())),
        "avg_delay_when_late": g["delay_days"].apply(lambda s: s[s > 0].mean()),
        "p90_delay_days": g["delay_days"].quantile(0.9),
        "full_fill_share": g.apply(lambda x: (x["Delivered_Units"] == x["Ordered_Units"]).mean(),
                                   include_groups=False),
        "p10_lead_days": g["lead_time_days"].quantile(0.1),
        "median_lead_days": g["lead_time_days"].median(),
        "p90_lead_days": g["lead_time_days"].quantile(0.9),
        "avg_promised_lead_days": g["promised_lead_days"].mean(),
        "cost_index": deliveries.groupby("Supplier_ID")["cost_index"].mean(),
        "open_pos": open_pending.groupby("Supplier_ID").size(),
        "open_units": open_pending.groupby("Supplier_ID")["Ordered_Units"].sum(),
        "overdue_pos": overdue.groupby("Supplier_ID").size(),
        "overdue_units": overdue.groupby("Supplier_ID")["Ordered_Units"].sum(),
        "unconfirmed_pos": unconfirmed.groupby("Supplier_ID").size(),
        "unconfirmed_units": unconfirmed.groupby("Supplier_ID")["Ordered_Units"].sum(),
        "recent_on_time_rate": recent.groupby("Supplier_ID")["delay_days"].apply(lambda s: (s <= 0).mean()),
        "recent_n": recent.groupby("Supplier_ID").size(),
        "prior_on_time_rate": prior.groupby("Supplier_ID")["delay_days"].apply(lambda s: (s <= 0).mean()),
        "prior_n": prior.groupby("Supplier_ID").size(),
    }))
    count_cols = ["open_pos", "open_units", "overdue_pos", "overdue_units", "unconfirmed_pos",
                  "unconfirmed_units", "recent_n", "prior_n"]
    out[count_cols] = out[count_cols].fillna(0).astype(int)
    # How much longer orders really take than the supplier promises.
    out["lead_overrun_days"] = out["avg_lead_days"] - out["avg_promised_lead_days"]
    return out


def fleet_metrics(deliveries: pd.DataFrame) -> dict:
    """KPIs over ALL suppliers pooled together: the benchmark each supplier is compared with."""
    done = deliveries[deliveries["is_delivered"]]
    return {
        "delivered_pos": int(len(done)),
        "on_time_rate": float((done["delay_days"] <= 0).mean()),
        "avg_delay_days": float(done["delay_days"].mean()),
        "p90_delay_days": float(done["delay_days"].quantile(0.9)),
        "unit_fill_rate": float(done["Delivered_Units"].sum() / done["Ordered_Units"].sum()),
        "median_lead_days": float(done["lead_time_days"].median()),
        "avg_promised_lead_days": float(done["promised_lead_days"].mean()),
    }


def product_supplier_metrics(deliveries: pd.DataFrame, product_id: str, as_of: pd.Timestamp,
                             recent_days: int = 30) -> pd.DataFrame:
    """
    How each supplier has performed on ONE product, and its share of that product.

    Product-level samples are small (6-12 delivered POs per supplier for P101),
    so the comparison page shows them next to the larger supplier-level figures
    and flags n < 10 as a small sample.
    """
    p = deliveries[deliveries["Product_ID"] == product_id]
    done = p[p["is_delivered"]]
    g = done.groupby("Supplier_ID")
    recent = p[p["Order_Date"] > as_of - pd.Timedelta(days=recent_days)]
    out = pd.DataFrame({
        "delivered_n": g.size(),
        "on_time_rate": g["delay_days"].apply(lambda s: (s <= 0).mean()),
        "avg_delay_days": g["delay_days"].mean(),
        "unit_fill_rate": g["Delivered_Units"].sum() / g["Ordered_Units"].sum(),
        "avg_lead_days": g["lead_time_days"].mean(),
        "unit_cost": p.groupby("Supplier_ID")["Unit_Cost_INR"].median(),
        "ordered_units": p.groupby("Supplier_ID")["Ordered_Units"].sum(),
        "recent_ordered_units": recent.groupby("Supplier_ID")["Ordered_Units"].sum(),
    })
    out[["ordered_units", "recent_ordered_units"]] = out[["ordered_units", "recent_ordered_units"]].fillna(0)
    out["volume_share"] = out["ordered_units"] / out["ordered_units"].sum()
    recent_total = out["recent_ordered_units"].sum()
    out["recent_volume_share"] = out["recent_ordered_units"] / recent_total if recent_total else 0.0
    return out
