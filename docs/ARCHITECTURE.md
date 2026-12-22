# Architecture

## Design principles

1. **Python computes every number.** Forecasts, stock projections, costs, dates and supplier metrics are calculated by the engines. A language model, if enabled, only phrases them.
2. **Flag, don't silently fix** (DOC-014). Each repaired value carries a label saying how it was obtained, and each anomaly is reported.
3. **Separate certainty levels.**
   - Confirmed stock, expected supply and uncertain supply are kept apart.
   - Facts, estimates, assumptions, recommendations and gaps are kept apart.
   - Current documents are kept apart from superseded ones.
4. **Prefer simple and explainable.** A more complex method is used only when the data shows it is better (the ML parsimony rule).
5. **Fail safe.** Bad input returns a clear 400/422 error. If the LLM fails, the deterministic answer is used. If the workbook is missing, the server refuses to start.

## Request flow

```
Browser (React, :5173)
  └─ src/services/api.js   (the only file that builds URLs)
       └─ Vite dev proxy /api → FastAPI (:8000)
            └─ app/api/*.py routers         (thin: validate input, call a service)
                 └─ app/services/*           (lru_cache: each engine runs once per data load)
                      └─ app/engines/*       (pure calculations, unit-tested)
                           └─ app/data/loader.py → DataBundle (cleaned DataFrames + quality findings)
```

**Start-up.** `main.py` loads the workbook and warms the forecasting cache before accepting requests. `POST /api/analysis/run` clears every cache and recomputes. Typical timings:

| Step | Time |
|---|---|
| Forecasting with backtest | about 0.7 s, once |
| Shortage analysis | about 0.1 s |
| Supplier risk | about 0.03 s |
| Answering a question | about 0.1 s without the LLM |

## Data layer: `app/data/loader.py`

| Issue found | Rows | Handling |
|---|---|---|
| Stockout days (sales < orders) | 283 | Demand signal = `Customer_Orders`, never `Units_Sold` (DOC-010) |
| Missing `Customer_Orders` | 37 | 32 normal days → `Units_Sold`, which is exact because sales equal orders on all 2,385 non-stockout days. 5 stockout days → previous-7-day median, labelled as an estimate |
| Missing `Units_Received` | 22 | Received = Closing − Opening + Sold. Two rows reveal unrecorded deliveries (217 and 240 units), listed for reconciliation |
| Unconfirmed / overdue open POs | 11 / 8 | Uncertain supply: best case only |
| Inventory receipts vs PO deliveries | 0 of 393 match | The PO sheet is used for supplier performance and future supply only |
| Superseded documents | 2 | Kept as history, never treated as current |

Integrity checks run on every load: duplicate keys, the stock balance identity, opening stock = previous closing stock, and missing dates.

## Engine 1: demand forecasting (`engines/forecasting/`)

**Models** (`models.py`). All of them work on a dates × 30-series matrix.

| Model | What it does |
|---|---|
| `seasonal_naive` | Repeats last week, day by day |
| `moving_avg_28` | Flat 28-day average |
| `moving_avg_7` | Flat 7-day average |
| `dow_moving_avg` | Recent 14-day level × a day-of-week index pooled across all series (Friday 1.13, Monday 0.88) |
| `gradient_boosting` | One model for all 30 series, predicting each horizon directly. Features are expressed relative to the 28-day mean. |

**Backtest** (`backtest.py`). Each model is replayed from 4 weekly cut-off dates, and at each cut-off it sees only the data before it. That gives 840 scored points per model. A test proves there is no look-ahead: tampering with data after a cut-off does not change that cut-off's forecast.

**Metrics** (`metrics.py`):

| Metric | Role |
|---|---|
| WAPE | Primary |
| MAE | |
| RMSE | |
| Signed bias | |

Each is reported on daily values and on 7-day totals.

**Selection.** The lowest daily WAPE wins, but an ML model must beat the best baseline by at least 1 point. Result: `dow_moving_avg` at 11.6%, against 11.8% for gradient boosting.

**Uncertainty band.** The empirical 10th–90th percentiles of the selected model's backtest errors, as a ratio of actual to forecast. They are computed separately for daily values, 7-day totals per series, and 7-day totals per product.

**Surge flag.** The last-7-day mean is at least 1.25 × the mean of the 28 days before it. **Planning demand** equals the base forecast, except for surging series, where it uses the last 7 days' level × the weekday factor.

## Engine 2: shortage intelligence (`engines/shortage/`)

**Supply classification** (`supply.py`). Each pending PO gets exactly one category, which rules out double-counting:

| Category | Counted in |
|---|---|
| `unconfirmed` | Best case only |
| `notice_affected` (current delay notice, or `Supplier_Notice_Ref`) | Best case only |
| `overdue` | Best case only |
| `expected` | Expected and best case |
| `beyond_horizon` | Best case only, and only if its promised date falls inside the horizon |

- **Expected arrival** = promised date + ⌈supplier's average delay⌉. **Expected quantity** = ordered × supplier fill rate.
- **Best case** = every eligible PO arrives in full, as early as possible.

**Projection** (`calculations.py`):

```
available(t) = available(t-1) + receipts(t) - demand(t) - commitments(t)
```

- `available` may go negative, meaning unmet demand.
- `shortfall = max(0, -min_t available(t))`, the worst point in the week rather than the end of it.

**Other formulas**

| Measure | Formula |
|---|---|
| Safety stock | ⌈1.65 × σ(daily orders, 28 d) × √5⌉ |
| Days of cover | (on hand − commitments) ÷ average daily demand. `None` when there is no demand. |

**Risk ladder**

| Level | Condition |
|---|---|
| critical | Short even in the best case |
| high | Short in the expected scenario |
| medium | Below safety stock, reliant on POs not yet received, or short at the top of the forecast band |
| low | Covered by physical stock |

**Two rankings.** *Absolute*: units short with expected supply, which surfaces chronic gaps. *Emerging*: a triage score built from change signals.

| Signal | Points |
|---|---|
| Demand surge | +3 |
| Current delay notice | +3 |
| Customer deadline | +2 |
| Cover under 7 / 12 / 21 days | +3 / +2 / +1 |
| Stuck supply | +1 |

The emerging score is zero where cover is 21 days or more.

**Transfers** (`transfers.py`):

- **Need** = safety stock − expected end-of-week stock.
- **Source surplus** = physical stock − (stress demand + commitments + safety stock), following DOC-007.
- **Allocation** is greedy: the largest need is served first, from the largest surplus.
- **Arrival** = as-of date + 1 + 5 days (DOC-001).
- **Five checks** are reported: source surplus, destination shortage, arrives before deadline, arrives before stockout, and no shortage moved to the source.
- **Statuses**: `recommended`, `partial`, `not_feasible`, `no_source`.
- **Policy notes** are cited only if the document is current: DOC-001, DOC-007, DOC-008 (weekend arrival at SOUTH), DOC-020.

## Engine 3: supplier intelligence (`engines/supplier_risk/`)

- **KPIs** (`performance.py`) use delivered POs only:

  | KPI | |
  |---|---|
  | On-time rate | |
  | Average delay | |
  | 1-in-10 delay | the 90th percentile |
  | Unit fill rate | |
  | Full-fill share | |
  | Lead time | 10th percentile, median and 90th percentile |
  | Lead overrun vs promise | |
  | Cost index | against the product's median price |
  | Outstanding POs | |
  | 30-day on-time trend | flagged only if it moves 10+ points |

  The same functions feed Engine 2's expected receipts.
- **Notices** (`notices.py`) are classified with a keyword rule table. Each rule is (key, label, regex, points, severity), for example delay = +3, no firm recovery date = +1, capacity advisory = +1. Day ranges are parsed from digits or words: "8 to 12 days", "four to nine days". "In three working days" is converted to a date with Monday–Friday arithmetic.
- **Supplier risk** = document signals + performance signals. 4 or more points is high, 2–3 is medium, 0–1 is low.
- **Contradiction checks** are derived from the documents, not hard-coded:
  - the brief's 35% share vs the data
  - the superseded 7-day bulletin vs actual lead times
  - S206's premium vs prices, which is consistent at exactly 1.25×
- **Comparison.** A new order is placed the day after the as-of date.

  | Supplier situation | Arrival estimate |
  |---|---|
  | Normal | 10th-percentile to median historical lead time |
  | Emergency offer | the range stated in the notice |
  | Under a delay notice | normal lead time + the notice's delay |

  The verdict is one of likely, unlikely, possible-not-confirmed, or no. With a quantity, the total and premium costs are calculated.
- **Recommendations**, in order: avoid disrupted supply → chase stuck POs → use internal surplus → emergency supplier as a contingency (approval required, DOC-017) → regular replenishment → escalate (DOC-009), only if internal stock and suppliers both fall short. Each evidence item is tagged fact, estimate or assumption.

## Engine 4: document intelligence and planner Q&A (`engines/document_intelligence/`)

**Retrieval** (`retriever.py`):

- The 20 documents are split into 40 sentence passages. Each passage is indexed with its document's title and tags.
- TF-IDF over words and word pairs scores each passage. Boosts are added when the question names the same product (+0.25), supplier (+0.25) or warehouse (+0.15). Scores below 0.05 are ignored.
- Current and superseded documents are returned separately. Each superseded document carries `superseded_by`: same supplier and product with a later date, otherwise the most similar current document of the same type.
- TF-IDF rather than dense embeddings: the corpus is tiny with specific vocabulary, and the hard part is current-versus-superseded status, which is metadata.

**Question flow** (`service.py`):

1. Extract IDs and detect the intent: overview, product, supplier, policy or general.
2. Pick the focus. For "most at risk", Engine 2's emerging ranking decides.
3. Retrieve documents, plus every current document about the focus product.
4. Build the **evidence pack** (`evidence.py`): numbered items (E1…En), each with a kind (fact, estimate, assumption, recommendation, gap, superseded, document), a group, preformatted text and sources.
5. Narrate.

**Narrators** (`narrators.py`). Both share one interface and one output structure: `headline`, `communications`, `facts`, `estimates`, `assumptions`, `recommendations` (each with `requires_approval`), `gaps` and `insufficient_evidence`.

- **DeterministicNarrator** always runs. It is the answer when the LLM is disabled, and the fallback when it fails.
- **OpenAINarrator** works as follows.
  - **Request:** `POST {OPENAI_BASE_URL}/chat/completions` with `model`, a system prompt, and a user message containing the question, the as-of date and the evidence pack as JSON. The reply is constrained to the answer schema (`response_format: json_schema, strict: true`). `max_completion_tokens` is 6000, and the timeout is `SCI_LLM_TIMEOUT_SECONDS` (default 45 s).
  - **Prompt rules:** use only the evidence; copy every number, date and ID exactly; never calculate; cite evidence or document IDs on every item; put statements in the right section; superseded documents appear only in gaps; set `insufficient_evidence` rather than guess.
  - **Validation gate** (`validate_answer`). The reply is rejected if:
    1. it fails the schema
    2. any item lacks a source
    3. it cites an unknown source
    4. it cites a superseded document outside gaps
    5. it contains a number not in the evidence (rounding within 0.5 or 0.5% and small integers up to 10 are tolerated)
    6. it contains a date not in the evidence
    7. it contains an ID not in the evidence

    The deterministic answer passes the same gate, and a test checks it.
  - **Statuses:** `ok`, `llm_disabled`, `not_requested`, `timeout`, `network_error`, `http_<code>`, `refused`, `invalid_json`, `rejected`, `skipped_insufficient_evidence`. Every status except `ok` falls back to the deterministic answer, and the UI shows the reason.
- **Key handling** (`core/llm_config.py`):
  - The key is read from `backend/.env`, which python-dotenv loads and git ignores.
  - The settings object's printed form hides the key.
  - `redact()` strips key-like strings from every error message.
  - The browser only ever receives `public_status()`: whether the narrator is enabled, the model and the key-configured flag.
- **LLM limitations.**
  - Support for strict structured output depends on the chosen model.
  - The number check can reject a correct but reworded reply; the cost is only a fallback.
  - Intent detection is keyword-based.
  - The LLM adds wording, not knowledge.

## Frontend (`frontend/src`)

- **Single API client** (`services/api.js`) and a `useApi` hook that tracks loading, error and data, and ignores stale responses.
- **Pages:** Dashboard, Forecast, Inventory, Supplier, Ask and Data Quality. Navigation is state-based, and every page receives `navigate()`.
- **Chart colours carry meaning:**

  | Colour | Meaning |
  |---|---|
  | Blue | Actual orders |
  | Orange | Model forecast |
  | Aqua | Surge scenario |
  | Blue ramp, dark to light | Confirmed → expected → best case (the scenarios are nested) |
  | Status colours | Risk levels, always paired with a text label |

  The browser computes nothing beyond chart layout.

## Tests (`backend/tests`, 112)

| File | Tests | Covers |
|---|---|---|
| `test_loader.py` | 8 | Cleaning rules and quality findings |
| `test_forecasting.py` | 14 | Hand-calculated metrics, models, no look-ahead (all 5 models), parsimony rule, surge |
| `test_shortage.py` | 25 | Projection, scenario nesting, PO categories, no double-counting, safety stock, every transfer status, commitments, negative stock, zero demand, rounding |
| `test_supplier.py` | 19 | KPI hand counts, parsers, notice classification, superseded handling, alerts, contradictions, comparison, recommendations |
| `test_intelligence.py` | 19 | Retrieval, business-question answer, insufficient evidence, every LLM failure mode via a fake HTTP layer, key redaction |
| `test_dashboard_api.py` | 27 | Dashboard consistency with the engines, every endpoint, error codes, no key leak |
