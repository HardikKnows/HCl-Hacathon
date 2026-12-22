"""
Data ingestion, cleaning and validation for the hackathon workbook.

WHAT THIS MODULE DOES
---------------------
1. Reads the three sheets of the Excel workbook into pandas DataFrames.
2. Cleans each sheet (parses dates, derives helper columns).
3. Repairs gaps *only* where the data itself proves the correct value, and
   labels everything else as an estimate.
4. Records every data-quality problem it finds in a list of
   ``DataQualityIssue`` objects, which the API exposes at /api/data/quality.

WHY "FLAG, DON'T SILENTLY FIX"
------------------------------
Operational document DOC-014 says: "Differences or missing receipt records
should be flagged rather than silently corrected." DOC-010 says: "Units sold
during a stockout should not automatically be interpreted as unconstrained
demand." This loader follows both rules: every repair adds a column saying how
the value was obtained, and every anomaly is reported.

HOW OTHER MODULES USE THIS
--------------------------
``load_data_bundle()`` is called once at application start-up by
``app.services.data_service``. The returned ``DataBundle`` is passed to the
forecasting, shortage, supplier-risk and document engines. Engines never read
the Excel file themselves, so every engine sees the same cleaned data.

KEY FACTS VERIFIED DURING THE DATASET AUDIT (not assumed)
---------------------------------------------------------
* On every day WITHOUT a stockout, Units_Sold == Customer_Orders exactly
  (2,385 of 2,385 rows that have both values). So a missing Customer_Orders
  value on a non-stockout day can be recovered exactly from Units_Sold.
* On every stockout day, Units_Sold < Customer_Orders. Sales are capped by
  stock, so sales understate true demand on those days.
* Opening_Stock(t) == Closing_Stock(t-1) for every product/warehouse/day, and
  Opening + Received - Sold == Closing on every row except two, both of which
  have a missing Units_Received value.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from pathlib import Path
import re

import numpy as np
import pandas as pd

from app.core import config


# ---------------------------------------------------------------------------
# Data structures returned by the loader
# ---------------------------------------------------------------------------

@dataclass
class DataQualityIssue:
    """
    One data-quality finding, shown to the planner on the dashboard.

    Attributes:
        sheet:    Which workbook sheet the issue was found in.
        check:    Short machine-friendly name of the check (e.g. "missing_orders").
        severity: "info" (worth knowing), "warning" (affects estimates) or
                  "critical" (affects confirmed figures).
        count:    How many rows are affected.
        detail:   Plain-English description of what was found.
        action:   What the system did about it (so nothing is silently changed).
        examples: A few affected rows, so the finding can be verified by hand.
    """

    sheet: str
    check: str
    severity: str
    count: int
    detail: str
    action: str
    examples: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        """Convert to a plain dict so FastAPI can serialise it as JSON."""
        return asdict(self)


@dataclass
class DataBundle:
    """
    Everything the analytical engines need, loaded and cleaned once.

    Attributes:
        demand:      Cleaned Demand_Inventory sheet (one row per date x product x warehouse).
        deliveries:  Cleaned Supplier_Deliveries sheet (one row per purchase order).
        documents:   Cleaned Operational_Documents sheet (one row per document).
        as_of_date:  The last date in the demand history. We treat this as
                     "today" for planning, because the data stops there.
        quality_issues: Every data-quality finding from cleaning.
        source_path: Which workbook was loaded (shown in the UI for traceability).
    """

    demand: pd.DataFrame
    deliveries: pd.DataFrame
    documents: pd.DataFrame
    as_of_date: pd.Timestamp
    quality_issues: list[DataQualityIssue]
    source_path: str

    @property
    def products(self) -> list[str]:
        """Sorted list of product IDs present in the demand history."""
        return sorted(self.demand["Product_ID"].unique().tolist())

    @property
    def warehouses(self) -> list[str]:
        """Sorted list of warehouse IDs present in the demand history."""
        return sorted(self.demand["Warehouse_ID"].unique().tolist())

    @property
    def suppliers(self) -> list[str]:
        """Sorted list of supplier IDs present in the purchase-order history."""
        return sorted(self.deliveries["Supplier_ID"].unique().tolist())


# ---------------------------------------------------------------------------
# Expected schema: used to fail fast with a clear message if the workbook
# changes (e.g. a column is renamed).
# ---------------------------------------------------------------------------

REQUIRED_COLUMNS = {
    config.SHEET_DEMAND: [
        "Date", "Product_ID", "Warehouse_ID", "Customer_Orders", "Units_Sold",
        "Opening_Stock", "Units_Received", "Closing_Stock", "Unit_Price_INR",
        "Promotion_Flag", "Notes",
    ],
    config.SHEET_DELIVERIES: [
        "PO_ID", "Supplier_ID", "Product_ID", "Warehouse_ID", "Order_Date",
        "Promised_Date", "Actual_Delivery_Date", "Ordered_Units",
        "Delivered_Units", "Unit_Cost_INR", "Delivery_Status",
        "Supplier_Notice_Ref",
    ],
    config.SHEET_DOCUMENTS: [
        "Document_ID", "Document_Type", "Title", "Effective_Date",
        "Product_or_Supplier", "Status", "Document_Text",
    ],
}

# Key that uniquely identifies one time series in the demand sheet.
SERIES_KEY = ["Product_ID", "Warehouse_ID"]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _examples(df: pd.DataFrame, columns: list[str], n: int = 5) -> list[dict]:
    """
    Return up to ``n`` rows of ``df`` as JSON-friendly dicts.

    Dates are converted to ISO strings and NaN to None, because JSON has no
    representation for pandas Timestamps or NaN.
    """
    out = []
    for _, row in df[columns].head(n).iterrows():
        record = {}
        for col in columns:
            value = row[col]
            if isinstance(value, pd.Timestamp):
                value = value.date().isoformat()
            elif isinstance(value, (float, np.floating)) and np.isnan(value):
                value = None
            elif isinstance(value, (np.integer,)):
                value = int(value)
            elif isinstance(value, (np.floating,)):
                value = float(value)
            record[col] = value
        out.append(record)
    return out


def _validate_columns(df: pd.DataFrame, sheet: str) -> None:
    """
    Raise a clear error if any required column is missing from a sheet.

    We fail loudly here because every engine depends on these columns; a
    silent failure would surface later as a confusing KeyError.
    """
    missing = [c for c in REQUIRED_COLUMNS[sheet] if c not in df.columns]
    if missing:
        raise ValueError(f"Sheet '{sheet}' is missing required columns: {missing}")


# ---------------------------------------------------------------------------
# Sheet 1: Demand_Inventory
# ---------------------------------------------------------------------------

def clean_demand(raw: pd.DataFrame) -> tuple[pd.DataFrame, list[DataQualityIssue]]:
    """
    Clean the Demand_Inventory sheet and derive the demand signal.

    Input:  raw DataFrame exactly as read from Excel.
    Output: (cleaned DataFrame, list of data-quality issues).

    New columns added:
        is_stockout      True when sales were capped by stock on that day.
        is_surge_note    True when the source data annotated a demand surge.
        demand_qty       The demand signal used for forecasting (see below).
        demand_source    How demand_qty was obtained: "recorded",
                         "units_sold_proxy" or "rolling_median_estimate".
        received_clean   Units_Received with gaps filled from the stock balance.
        received_source  "recorded" or "implied_from_balance".

    WHY demand_qty IS BASED ON CUSTOMER ORDERS, NOT UNITS SOLD
    ----------------------------------------------------------
    Units_Sold is limited by stock on hand. During a stockout a customer may
    order 40 units but only 0 can be sold. If we forecast from sales, every
    stockout would teach the model that demand fell, which then causes more
    under-stocking. Customer_Orders captures what customers actually asked
    for (DOC-010 makes the same point).
    """
    _validate_columns(raw, config.SHEET_DEMAND)
    issues: list[DataQualityIssue] = []
    df = raw.copy()

    # --- Parse and sort ---------------------------------------------------
    df["Date"] = pd.to_datetime(df["Date"])
    # Sorting by series then date is required for the rolling and shift
    # operations below to look at the *previous* days of the *same* series.
    df = df.sort_values(SERIES_KEY + ["Date"]).reset_index(drop=True)

    # --- Duplicate key check ---------------------------------------------
    dup_mask = df.duplicated(["Date"] + SERIES_KEY, keep=False)
    if dup_mask.any():
        issues.append(DataQualityIssue(
            sheet=config.SHEET_DEMAND, check="duplicate_rows", severity="critical",
            count=int(dup_mask.sum()),
            detail="Multiple rows share the same date, product and warehouse.",
            action="Kept the first occurrence of each duplicate key.",
            examples=_examples(df[dup_mask], ["Date"] + SERIES_KEY),
        ))
        df = df.drop_duplicates(["Date"] + SERIES_KEY, keep="first")

    # --- Stockout and surge flags ----------------------------------------
    notes = df["Notes"].fillna("")
    # A stockout day is one the source data labels as such, OR one where fewer
    # units were sold than ordered (the shortfall can only be due to no stock).
    # During the audit both rules identified the same days; using both makes
    # the flag robust if one of them is missing in another extract.
    df["is_stockout"] = notes.str.startswith("Stockout") | (
        df["Customer_Orders"].notna() & (df["Units_Sold"] < df["Customer_Orders"])
    )
    df["is_surge_note"] = notes.eq("Recent demand surge")

    stockout_rows = df[df["is_stockout"]]
    issues.append(DataQualityIssue(
        sheet=config.SHEET_DEMAND, check="stockout_days", severity="warning",
        count=int(len(stockout_rows)),
        detail=(
            "Days where stock ran out. Units_Sold is below Customer_Orders, so "
            "sales understate true demand (DOC-010)."
        ),
        action="Forecasts use Customer_Orders, not Units_Sold, as the demand signal.",
        examples=_examples(stockout_rows, ["Date", "Product_ID", "Warehouse_ID",
                                           "Customer_Orders", "Units_Sold",
                                           "Opening_Stock"]),
    ))

    # --- Demand signal: fill missing Customer_Orders ----------------------
    orders = df["Customer_Orders"]
    missing_orders = orders.isna()

    # Fallback estimate for stockout days: the median of the previous 7
    # recorded order values of the same series. shift(1) ensures we only use
    # *past* days (no peeking at the value we are estimating), and the median
    # is used instead of the mean so a single spike does not distort it.
    rolling_median = (
        df.groupby(SERIES_KEY, group_keys=False)["Customer_Orders"]
        .apply(lambda s: s.shift(1).rolling(7, min_periods=1).median())
    )

    df["demand_qty"] = orders
    df["demand_source"] = np.where(missing_orders, "", "recorded")

    # Case A: order missing, no stockout -> Units_Sold is an exact substitute,
    # because on non-stockout days sales always equal orders in this data.
    case_a = missing_orders & ~df["is_stockout"]
    df.loc[case_a, "demand_qty"] = df.loc[case_a, "Units_Sold"]
    df.loc[case_a, "demand_source"] = "units_sold_proxy"

    # Case B: order missing on a stockout day -> sales are capped, so we use
    # the rolling-median estimate and label it as an estimate.
    case_b = missing_orders & df["is_stockout"]
    df.loc[case_b, "demand_qty"] = rolling_median[case_b].round()
    df.loc[case_b, "demand_source"] = "rolling_median_estimate"

    issues.append(DataQualityIssue(
        sheet=config.SHEET_DEMAND, check="missing_customer_orders", severity="warning",
        count=int(missing_orders.sum()),
        detail=(
            f"{int(missing_orders.sum())} rows have no Customer_Orders value: "
            f"{int(case_a.sum())} on normal days, {int(case_b.sum())} on stockout days."
        ),
        action=(
            "Normal days: filled with Units_Sold (exact, as sales equal orders on "
            "every non-stockout day). Stockout days: filled with the median of the "
            "previous 7 recorded days and labelled 'rolling_median_estimate'."
        ),
        examples=_examples(df[missing_orders], ["Date", "Product_ID", "Warehouse_ID",
                                                "Units_Sold", "demand_qty",
                                                "demand_source"]),
    ))

    # --- Receipts: fill missing Units_Received from the stock balance ------
    # Stock balance identity: Opening + Received - Sold = Closing
    # Rearranged:              Received = Closing - Opening + Sold
    implied_received = df["Closing_Stock"] - df["Opening_Stock"] + df["Units_Sold"]
    missing_recv = df["Units_Received"].isna()
    df["received_clean"] = df["Units_Received"].where(~missing_recv, implied_received)
    df["received_source"] = np.where(missing_recv, "implied_from_balance", "recorded")

    # A missing receipt that implies a POSITIVE quantity is a real unrecorded
    # delivery: stock went up and nothing explains it. Those are the ones a
    # planner should investigate (DOC-014).
    unrecorded = missing_recv & (implied_received > 0)
    issues.append(DataQualityIssue(
        sheet=config.SHEET_DEMAND, check="missing_units_received", severity="warning",
        count=int(missing_recv.sum()),
        detail=(
            f"{int(missing_recv.sum())} rows have no Units_Received value. "
            f"{int((missing_recv & (implied_received == 0)).sum())} imply zero receipts; "
            f"{int(unrecorded.sum())} imply a delivery that was never recorded."
        ),
        action=(
            "Filled from the balance identity Received = Closing - Opening + Sold "
            "and labelled 'implied_from_balance'. Unrecorded deliveries are listed "
            "for reconciliation (DOC-014)."
        ),
        examples=_examples(df[unrecorded], ["Date", "Product_ID", "Warehouse_ID",
                                            "Opening_Stock", "Units_Sold",
                                            "Closing_Stock", "received_clean"]),
    ))

    # --- Integrity checks (after filling) ---------------------------------
    # 1. Balance identity holds on every row.
    balance_gap = (df["Opening_Stock"] + df["received_clean"] - df["Units_Sold"]
                   - df["Closing_Stock"])
    bad_balance = balance_gap != 0
    if bad_balance.any():
        issues.append(DataQualityIssue(
            sheet=config.SHEET_DEMAND, check="stock_balance_mismatch", severity="critical",
            count=int(bad_balance.sum()),
            detail="Opening + Received - Sold does not equal Closing stock.",
            action="Rows kept as-is; closing stock is treated as the confirmed figure.",
            examples=_examples(df[bad_balance], ["Date", "Product_ID", "Warehouse_ID",
                                                 "Opening_Stock", "received_clean",
                                                 "Units_Sold", "Closing_Stock"]),
        ))

    # 2. Continuity: today's opening stock equals yesterday's closing stock.
    prev_close = df.groupby(SERIES_KEY)["Closing_Stock"].shift(1)
    bad_continuity = prev_close.notna() & (prev_close != df["Opening_Stock"])
    if bad_continuity.any():
        issues.append(DataQualityIssue(
            sheet=config.SHEET_DEMAND, check="stock_continuity_break", severity="critical",
            count=int(bad_continuity.sum()),
            detail="Opening stock does not match the previous day's closing stock.",
            action="Rows kept as-is; latest closing stock used as on-hand inventory.",
            examples=_examples(df[bad_continuity], ["Date", "Product_ID", "Warehouse_ID",
                                                    "Opening_Stock"]),
        ))

    # 3. Missing calendar days inside a series (would distort rolling windows).
    expected_days = (df["Date"].max() - df["Date"].min()).days + 1
    days_per_series = df.groupby(SERIES_KEY)["Date"].nunique()
    incomplete = days_per_series[days_per_series < expected_days]
    if len(incomplete):
        issues.append(DataQualityIssue(
            sheet=config.SHEET_DEMAND, check="missing_dates", severity="warning",
            count=int(len(incomplete)),
            detail="Some product/warehouse series are missing calendar days.",
            action="Rolling windows use the available days only.",
        ))

    return df, issues


# ---------------------------------------------------------------------------
# Sheet 2: Supplier_Deliveries
# ---------------------------------------------------------------------------

def clean_deliveries(raw: pd.DataFrame, as_of: pd.Timestamp) -> tuple[pd.DataFrame, list[DataQualityIssue]]:
    """
    Clean the Supplier_Deliveries sheet and derive supplier KPIs per PO.

    Input:  raw DataFrame, plus ``as_of`` (the planning "today").
    Output: (cleaned DataFrame, list of data-quality issues).

    New columns added (all in calendar days unless stated):
        is_delivered        Actual_Delivery_Date is present.
        delay_days          Actual - Promised. Positive = late, 0 = on time.
        lead_time_days      Actual - Order. How long the supplier really took.
        promised_lead_days  Promised - Order. What the supplier committed to.
        fill_rate           Delivered_Units / Ordered_Units (0-1).
        is_overdue          Not delivered and the promised date is before as_of.
        days_overdue        as_of - Promised for overdue POs, else 0.
    """
    _validate_columns(raw, config.SHEET_DELIVERIES)
    issues: list[DataQualityIssue] = []
    df = raw.copy()

    for col in ["Order_Date", "Promised_Date", "Actual_Delivery_Date"]:
        df[col] = pd.to_datetime(df[col])

    df["is_delivered"] = df["Actual_Delivery_Date"].notna()
    # .dt.days turns a time difference into whole days. Undelivered POs give
    # NaN, which pandas' mean() skips automatically.
    df["delay_days"] = (df["Actual_Delivery_Date"] - df["Promised_Date"]).dt.days
    df["lead_time_days"] = (df["Actual_Delivery_Date"] - df["Order_Date"]).dt.days
    df["promised_lead_days"] = (df["Promised_Date"] - df["Order_Date"]).dt.days
    df["fill_rate"] = df["Delivered_Units"] / df["Ordered_Units"]

    df["is_overdue"] = ~df["is_delivered"] & (df["Promised_Date"] < as_of)
    df["days_overdue"] = np.where(
        df["is_overdue"], (as_of - df["Promised_Date"]).dt.days, 0
    )

    # --- Status consistency: does the text label agree with the dates? ----
    late_label = df["Delivery_Status"].eq("Delivered late")
    ontime_label = df["Delivery_Status"].eq("Delivered on time")
    inconsistent = (late_label & ~(df["delay_days"] > 0)) | (
        ontime_label & ~(df["delay_days"] <= 0)
    )
    if inconsistent.any():
        issues.append(DataQualityIssue(
            sheet=config.SHEET_DELIVERIES, check="status_date_mismatch", severity="warning",
            count=int(inconsistent.sum()),
            detail="Delivery_Status label disagrees with the promised and actual dates.",
            action="KPIs are computed from the dates, not from the label.",
            examples=_examples(df[inconsistent], ["PO_ID", "Delivery_Status",
                                                  "Promised_Date", "Actual_Delivery_Date"]),
        ))

    # --- Pending POs -------------------------------------------------------
    # "Unconfirmed" POs have promised dates that are often weeks in the past
    # with no delivery recorded. We cannot tell whether they were delivered
    # without a record, cancelled, or are still coming. So they count as
    # UNCERTAIN supply and are excluded from the base-case projection.
    unconfirmed = df[df["Delivery_Status"].eq("Unconfirmed")]
    issues.append(DataQualityIssue(
        sheet=config.SHEET_DELIVERIES, check="unconfirmed_pos", severity="warning",
        count=int(len(unconfirmed)),
        detail=(
            "POs with status 'Unconfirmed' and no delivery date. Most promised "
            "dates are well before the as-of date."
        ),
        action="Treated as uncertain supply: excluded from the base case, shown in the best case.",
        examples=_examples(unconfirmed.sort_values("Promised_Date"),
                           ["PO_ID", "Supplier_ID", "Product_ID", "Warehouse_ID",
                            "Promised_Date", "Ordered_Units"]),
    ))

    overdue_open = df[df["Delivery_Status"].eq("Open") & df["is_overdue"]]
    issues.append(DataQualityIssue(
        sheet=config.SHEET_DELIVERIES, check="overdue_open_pos", severity="warning",
        count=int(len(overdue_open)),
        detail="Open POs whose promised date has already passed without delivery.",
        action="Treated as uncertain supply until the supplier confirms a new date.",
        examples=_examples(overdue_open, ["PO_ID", "Supplier_ID", "Product_ID",
                                          "Warehouse_ID", "Promised_Date",
                                          "days_overdue"]),
    ))

    # --- Partial deliveries ------------------------------------------------
    short = df[df["is_delivered"] & (df["Delivered_Units"] < df["Ordered_Units"])]
    issues.append(DataQualityIssue(
        sheet=config.SHEET_DELIVERIES, check="partial_deliveries", severity="info",
        count=int(len(short)),
        detail="Delivered POs where fewer units arrived than were ordered.",
        action="Captured in each supplier's fill rate.",
        examples=_examples(short, ["PO_ID", "Supplier_ID", "Ordered_Units",
                                   "Delivered_Units"]),
    ))

    return df, issues


# ---------------------------------------------------------------------------
# Sheet 3: Operational_Documents
# ---------------------------------------------------------------------------

# Regular expressions that pull entity IDs out of the Product_or_Supplier
# column, e.g. "P101 / S201" -> products ["P101"], suppliers ["S201"].
_PRODUCT_RE = re.compile(r"\bP\d{3}\b")
_SUPPLIER_RE = re.compile(r"\bS\d{3}\b")
_WAREHOUSE_RE = re.compile(r"\bWH-[A-Z]+\b")


def clean_documents(raw: pd.DataFrame) -> tuple[pd.DataFrame, list[DataQualityIssue]]:
    """
    Clean the Operational_Documents sheet and extract entity tags.

    New columns added:
        effective_date  Parsed Effective_Date.
        products        List of product IDs the document is about.
        suppliers       List of supplier IDs the document is about.
        warehouses      List of warehouse IDs the document is about.
        applies_to_all  True for company-wide policies ("ALL").
        is_current      True when Status == "Current". Superseded documents
                        are kept (so we can explain what changed) but are never
                        used as a current fact.

    The tags let the retrieval engine find, for example, every current
    document about P101 or S201 even if the user's question doesn't use the
    same words as the document.
    """
    _validate_columns(raw, config.SHEET_DOCUMENTS)
    issues: list[DataQualityIssue] = []
    df = raw.copy()

    df["effective_date"] = pd.to_datetime(df["Effective_Date"])
    # Search both the tag column and the text, because some documents name
    # entities only in the body (e.g. DOC-001 mentions no product).
    tag_source = df["Product_or_Supplier"].fillna("") + " " + df["Document_Text"].fillna("")
    df["products"] = tag_source.apply(lambda t: sorted(set(_PRODUCT_RE.findall(t))))
    df["suppliers"] = tag_source.apply(lambda t: sorted(set(_SUPPLIER_RE.findall(t))))
    df["warehouses"] = tag_source.apply(lambda t: sorted(set(_WAREHOUSE_RE.findall(t))))
    df["applies_to_all"] = df["Product_or_Supplier"].str.strip().eq("ALL")
    df["is_current"] = df["Status"].eq("Current")

    superseded = df[~df["is_current"]]
    issues.append(DataQualityIssue(
        sheet=config.SHEET_DOCUMENTS, check="superseded_documents", severity="info",
        count=int(len(superseded)),
        detail="Documents marked Superseded. They contain outdated commitments or policies.",
        action="Retrieval shows them only as history, clearly labelled, and never as current facts.",
        examples=_examples(superseded, ["Document_ID", "Title", "Effective_Date"]),
    ))

    return df, issues


# ---------------------------------------------------------------------------
# Cross-sheet check
# ---------------------------------------------------------------------------

def check_receipts_vs_pos(demand: pd.DataFrame, deliveries: pd.DataFrame) -> DataQualityIssue:
    """
    Check whether inventory receipts match supplier PO deliveries.

    If the two sheets described the same events, each receipt in
    Demand_Inventory would match a PO delivery on the same date, product and
    warehouse. During the audit, none of them matched. Inventory receipts
    arrive on a regular 7-day cadence, while PO deliveries fall on other dates
    and in other quantities.

    Consequence for the design: Supplier_Deliveries is used to measure
    supplier PERFORMANCE and to find OPEN purchase orders (future supply).
    It is not used to rebuild historical stock levels.
    """
    receipts = demand[demand["received_clean"] > 0][["Date", "Product_ID", "Warehouse_ID",
                                                      "received_clean"]]
    po = (
        deliveries[deliveries["is_delivered"]]
        .groupby(["Product_ID", "Warehouse_ID", "Actual_Delivery_Date"], as_index=False)
        ["Delivered_Units"].sum()
        .rename(columns={"Actual_Delivery_Date": "Date"})
    )
    merged = receipts.merge(po, on=["Date", "Product_ID", "Warehouse_ID"], how="left")
    exact = int((merged["received_clean"] == merged["Delivered_Units"]).sum())
    return DataQualityIssue(
        sheet="Cross-sheet", check="receipts_vs_po_deliveries", severity="info",
        count=int(len(receipts)),
        detail=(
            f"{len(receipts)} inventory receipts vs {len(po)} PO delivery events: "
            f"{exact} match exactly on date, product, warehouse and quantity. The "
            "two sheets record supply independently."
        ),
        action=(
            "Supplier_Deliveries is used for supplier performance and open POs "
            "(future supply), not to reconstruct past stock levels."
        ),
    )


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def load_data_bundle(path: Path | str | None = None) -> DataBundle:
    """
    Load, clean and validate the whole workbook.

    Args:
        path: Optional workbook path. Defaults to ``config.DATASET_PATH``.

    Returns:
        A ``DataBundle`` with three cleaned DataFrames, the as-of date and all
        data-quality issues.

    Raises:
        FileNotFoundError: The workbook does not exist at the given path.
        ValueError: A required sheet or column is missing.
    """
    path = Path(path or config.DATASET_PATH)
    if not path.exists():
        raise FileNotFoundError(f"Dataset not found at {path}")

    # sheet_name=None reads every sheet into a {name: DataFrame} dict.
    sheets = pd.read_excel(path, sheet_name=None)
    for name in REQUIRED_COLUMNS:
        if name not in sheets:
            raise ValueError(f"Workbook is missing sheet '{name}'. Found: {list(sheets)}")

    demand, demand_issues = clean_demand(sheets[config.SHEET_DEMAND])

    # "Today" for planning = the last day we have data for (2026-09-28 in the
    # supplied workbook). Using the real calendar date would leave a gap of
    # several months with no data.
    as_of = demand["Date"].max()

    deliveries, delivery_issues = clean_deliveries(sheets[config.SHEET_DELIVERIES], as_of)
    documents, document_issues = clean_documents(sheets[config.SHEET_DOCUMENTS])
    cross_issue = check_receipts_vs_pos(demand, deliveries)

    return DataBundle(
        demand=demand,
        deliveries=deliveries,
        documents=documents,
        as_of_date=as_of,
        quality_issues=demand_issues + delivery_issues + document_issues + [cross_issue],
        source_path=str(path),
    )
