# Design decisions and FAQ

Questions a reviewer is likely to ask, with short answers and where to look in the code.

## Problem framing

**Which product is most at risk?**
It depends what "risk" means, so we answer both ways.
- P101 is the most urgent *emerging* risk: a surge, a supplier delay notice, a customer deadline and thin cover.
- P108 has the largest *absolute* shortfall: 861 units, a long-running gap.

Merging them into one score would hide one of the two stories. See `engines/shortage/engine.py::_rankings`.

**Why isn't P101 shown as short if it's the scenario product?**
On current figures its stock covers the next 7 days: WH-WEST ends at 100 units against a 33-unit safety stock. The risk is what happens next. WEST has 9.4 days of cover, the only open supply is under a delay notice, and the priority order quantity is unknown. When a planner enters that quantity, the shortage and the transfer appear.

**Why not invent the priority order quantity?**
DOC-012 gives none, and the brief says to use the supplied data and state assumptions. Commitments default to zero. The demo preset is labelled *hypothetical* everywhere it appears (`core/config.py::DEMO_COMMITMENT_SCENARIOS`).

**The brief says "40% rise". You say 71%.**
We report what the data shows: the last 7 days are +71% on the 4-week average. A calendar week-on-week comparison gives about +37%. We show our definition and note the difference.

## Data

**Why forecast customer orders instead of units sold?**
On 283 stockout days, sales were capped by stock. Forecasting sales would teach the model that demand fell, which causes more under-stocking (DOC-010).

**How did you fill the missing values?**
- **Missing orders on normal days:** use `Units_Sold`. This is exact, because sales equal orders on all 2,385 non-stockout days.
- **Missing orders on stockout days:** use the median of the previous 7 days, labelled as an estimate.
- **Missing receipts:** use the stock balance identity. Two rows reveal unrecorded deliveries, which are listed for reconciliation.

Everything is labelled, nothing is silently changed (DOC-014). See `data/loader.py`.

**Can PO deliveries rebuild past stock?**
No. 0 of 393 inventory receipts match a PO delivery, so the PO sheet is used for supplier performance and future supply only. We state this as a limitation.

## Forecasting

**Why not machine learning?**
We tested it. Gradient boosting reached 11.8% WAPE against 11.6% for a day-of-week moving average. Our rule, set before seeing the results, requires ML to win by at least 1 point. The simpler model is easier to explain and just as accurate here.

**How do you know the backtest isn't cheating?**
Rolling-origin evaluation means each model sees only data before its cut-off. A test changes all data after a cut-off and checks the forecast doesn't move, for all five models (`tests/test_forecasting.py::test_no_lookahead_leakage`).

**Why WAPE?**
It is volume-weighted, readable as "off by X% of demand", and doesn't blow up on small days the way MAPE does. MAE, RMSE and bias are shown too. Bias matters because under-forecasting causes stockouts.

**Where does the 80% band come from?**
From the chosen model's own backtest errors (the 10th to 90th percentile of actual ÷ forecast), not from an assumed distribution.

**What about the surge?**
Every model under-forecast the surge week by about 38%, and no model can see a surge before it starts. For series flagged as surging (+25% or more), the planning figure assumes the last 7 days' level persists. It's shown as a scenario next to the base forecast.

**Why ignore promotions?**
All promotions fall on Sun/Mon/Tue, the low-demand days, so their apparent −5% to −11% "effect" is a weekday artefact. Future promotion dates aren't given either.

## Shortage and transfers

**What are the three scenarios?**
- **Confirmed:** physical stock only.
- **Expected:** + open orders due inside the horizon, timed with the supplier's average delay and scaled by its fill rate, excluding any under a delay notice.
- **Best case:** + overdue, unconfirmed and delay-noticed orders, in full, as early as possible.

Each order sits in exactly one category, which is tested (`engines/shortage/supply.py`).

**Why measure shortfall at the worst point, not the end of the week?**
A delivery on day 6 can't serve customers turned away on day 3.

**Where does safety stock come from?**
⌈1.65 × σ(daily orders, 28 days) × √5⌉. z = 1.65 gives about 95% service; 5 days is the transfer lead time (DOC-001), the fastest compliant fix. For P101 at WEST: σ = 8.715, giving 32.16, rounded up to 33. The data gives no safety-stock values, so this is a stated assumption.

**How do you avoid moving the shortage?**
A source keeps its own stress-case demand (top of the band), its commitments and its safety stock before anything is released (DOC-007). A warehouse that needs stock is never a source. Without a safe source, the result is `no_source`.

**Why only 83 units when NORTH has a 1,606-unit surplus?**
We recommend the minimum that restores WEST's safety stock. Moving more is a planner decision. The surplus is shown, so the option is visible.

**Why does the transfer arrive on 4 Oct?**
Decided on 28 Sep, dispatched 29 Sep, plus 5 calendar days (DOC-001). DOC-013's 2-day rule is superseded and never used. Arrival at WH-SOUTH would be a Sunday, which DOC-008 says needs advance coordination, and we cite that.

## Suppliers

**How is supplier risk scored?**
Document signals plus performance signals, each with its reason.

| Signal | Points |
|---|---|
| Delay notice | +3 |
| No firm recovery date | +1 |
| On-time rate 5+ points below all suppliers | +1 |
| 1 in 10 deliveries 7+ days late | +1 |
| 3+ overdue or unconfirmed POs | +1 |
| On-time rate down 10+ points | +1 |

4 or more is high. S201 scores 5. Thresholds are in `core/config.py`.

**Why keyword rules for notices, not NLP?**
There are 9 short supplier documents. Rules are traceable to the exact phrase and each one is tested. Unrecognised wording returns "not stated" rather than a guess.

**Why not recommend S206 first?**
Options run cheapest and most certain first. Internal stock costs no premium and is certain. S206 costs +25%, and its 4–9 day lead time is unconfirmed: it *might* arrive 3 Oct. Premium purchases also need human approval (DOC-017).

**Can any supplier deliver before 5 Oct?**
Standard suppliers: their fastest 10% of past orders took 6 days, so a 29 Sep order lands on 5 Oct at the earliest and about 8 Oct typically. That's rated "unlikely". S206 is "possible, not confirmed". S201 is "no".

## Documents, Q&A and the LLM

**How are old notices kept out?**
Retrieval returns current and superseded documents separately, and links each superseded one to its replacement: DOC-005 to DOC-004 and DOC-011, DOC-013 to DOC-001. They appear only under "gaps". An LLM reply citing them anywhere else is rejected.

**Why TF-IDF instead of embeddings?**
There are 20 documents with very specific wording. TF-IDF is deterministic, offline and free, and it ranked the right documents in every test. The hard part was current-versus-superseded status, which is metadata, not semantics.

**How do you stop the LLM inventing numbers?**
It never computes. It receives an evidence pack whose numbers were already calculated by Python, under a strict output format. Every number, date and ID in its reply is checked against the pack. Any mismatch, unknown citation or misuse of a superseded document means the reply is discarded and the deterministic answer is shown, with the reason. Six tests feed it fake bad replies.

**What if OpenAI is down?**
Timeouts, HTTP errors, refusals and invalid JSON all fall back to the deterministic narrator. The UI shows which narrator was used and why.

**Is the API key safe?**
- It is read on the server from the git-ignored `backend/.env`.
- The settings object never prints it.
- Error messages are redacted.
- The browser receives only "enabled, model". A test checks the status endpoint never contains `sk-`.

## Engineering

**Why FastAPI + pandas with no database?**
2,700 + 540 + 20 rows fit in memory. The workbook is loaded once and cached, and each engine runs in under a second. A database would add setup without adding value.

**How do you know the numbers are right?**
There are 112 tests:
- hand-calculated formulas and KPI hand counts
- scenario nesting, no double-counting, and every transfer outcome
- dashboard-to-engine consistency
- an API test for every endpoint

`scripts/demo_report.py` regenerates every quoted number from the engines.

**What would you do next?**
- Link receipts to PO IDs.
- Calibrate safety stock and the scoring weights against service targets.
- Add longer history and promotion calendars.
- Use scheduled replenishment as known supply.
- Connect live ERP/WMS feeds.
