# Demo script (about 9 minutes)

Written for the presenter. Every number below is in [SAMPLE_OUTPUT.md](SAMPLE_OUTPUT.md). If the data changes, regenerate that file, recheck the numbers, and update this script.

## Before the demo (10 minutes ahead)

1. Start the backend: `cd backend && .venv/bin/uvicorn app.main:app --port 8000`. Wait for the log line `Forecasting ready | selected model=dow_moving_avg`.
2. Start the frontend: `cd frontend && npm run dev`, then open http://localhost:5173.
3. Decide on the LLM.
   - **With the OpenAI narrator:** `backend/.env` must be set. Check with `.venv/bin/python scripts/check_llm.py --ask`, which should print `status: ok`.
   - **Without it:** nothing to do. The deterministic narrator is the default.
4. Open these tabs in order:
   - `/` (Dashboard)
   - `/?page=forecast`
   - `/?page=inventory`
   - `/?page=suppliers`
   - `/?page=ask&auto=1`
5. Have a terminal ready with `cd backend && .venv/bin/python scripts/demo_report.py --stdout` as the offline backup.

## 0:00 to 0:45 · The problem and our framing

> "A manufacturer's key product saw orders jump, its main supplier warned of a delay, one warehouse has spare stock, another may run short, and a priority customer order is due within seven days. The planner needs a trustworthy answer: which product is most at risk, what the supplier messages say, and what to do.
> Our principle: Python computes every number, documents are retrieved with their current or superseded status, and the answer always separates facts from estimates, assumptions and gaps."

## 0:45 to 2:00 · Executive Dashboard

- Point at **CRITICAL**: "12 product-warehouse locations are short even in the best case."
- Point at **Decision needed: P101**:
  - "P101 is the most urgent emerging risk, at WH-WEST, scoring 11."
  - "Five reasons: a demand surge, S201's delay notice DOC-004, the customer deadline in DOC-012, only 9.4 days of cover, and a 142-unit order stuck under the notice."
- Point at **Largest shortfall: P108**: "A different product. 861 units short with zero stock everywhere. A long-running gap, not new. We don't merge the two rankings, because size and urgency are different questions."
- Point at the **risk matrix**: "P101 shows *Low ⚑*. It's covered this week, but flagged as the decision to make now."

## 2:00 to 3:30 · Demand Forecasting (P101, all warehouses)

- "We forecast **customer orders, not sales**. On 283 stockout days, sales were capped by stock (DOC-010)."
- Tiles: **623** base forecast (80% band 574 to 679), **759** if the surge persists, orders **+71%** on the 4-week norm.
- **Model comparison**: "We replayed 5 models over 4 past weeks, 840 points each. Gradient boosting scored 11.8%, a 14-day level times weekday pattern scored **11.6%**. The ML didn't earn its complexity, so we chose the simple model. We set that rule before seeing the results."
- **Backtest chart**: "Honest limitation: in the surge week every model under-forecast P101 by about 38%. No model sees a surge before it starts. That's why planning uses the surge scenario."

## 3:30 to 5:30 · Inventory Intelligence

- **Three scenarios**: "Confirmed is stock on hand. Expected adds reliable open orders, timed with each supplier's real delay. Best case adds uncertain orders. Each order is counted at most once."
- Point at P101 WH-WEST: "Ends the week at 100 units against a 33-unit safety stock, so not short this week. But S201's order for WEST (PO10471) is under the delay notice, so only the best case counts it."
- Click **Load hypothetical demo**: "The memo gives no order quantity, so we never invent one. This is a labelled hypothetical: 150 units at WEST."
  - WEST turns **HIGH**, 50 units short.
  - The transfer card appears: **move 83 units NORTH→WEST, arriving 4 Oct**, and all five checks pass.
  - "NORTH keeps its stress demand plus its safety stock (DOC-007). DOC-001's 5-day transfer rule applies, and the old 2-day rule in DOC-013 is superseded. It's flagged as urgent, so it needs logistics manager approval."
- Optional, show P103: "This transfer is *partial*. WEST runs out on 2 Oct, before the 4 Oct arrival, and the engine says 59 units can't be saved. For P107 to P110 there's no source: we refuse to just move the shortage."

## 5:30 to 7:00 · Supplier Intelligence

- **S201 is HIGH risk** (score 5): a delay notice (+3), no firm recovery date (DOC-011, +1), and 1 in 10 deliveries 7+ days late (+1).
- **Alternatives for P101**: "An order placed 29 Sep with a standard supplier arrives around 8 Oct, too late. Only S206 *might* make it, on 3 Oct, and that's unconfirmed (DOC-019). It costs +25%: 537.5 vs 430 INR."
- **Contradictions**:
  - "The brief says the main supplier provides 35% of components. The data says 22.6%."
  - "The superseded bulletin promised 7-day delivery. Even before the disruption, only 40% of S201's P101 orders arrived that fast."
  - "The 25% premium checks out exactly."

## 7:00 to 8:30 · Operational Intelligence (the business question)

- The page has already asked the question via `auto=1`. Read the **headline**.
- Walk through the sections:
  - **Latest supplier communications**, newest first: DOC-019, DOC-011, DOC-006, DOC-004.
  - **Recommended options**: the S206 one is badged *needs approval*.
  - **Gaps**: the superseded DOC-005 and DOC-013, the missing quantity in DOC-012, and that DOC-004 is provisional.
- Hover a source chip such as **E26**: "Every statement links to evidence the engines computed."
- **The narrator panel** depends on whether the LLM is configured.
  - **LLM on:** "OpenAI wrote this text, but it passed our grounding check. Every number, date and ID must exist in the evidence pack. If not, we discard it and use the deterministic answer."
  - **LLM off:** "This is the deterministic narrator. With an OpenAI key, the model only rewrites the same evidence, under the same checks."
- Optional, ask *"What is our emergency transfer policy?"*: it returns DOC-001 and flags DOC-013's 2-day rule as superseded.

## 8:30 to 9:00 · Close

> "A narrow, tested solution: 112 automated tests, a backtest that's checked for look-ahead, and every assumption in one config file. Limitations we'd fix next: only 90 days of history, receipts that don't reconcile with POs, and calibrating the safety-stock and risk-score weights."

## If something goes wrong

| Problem | What to do |
|---|---|
| Browser or frontend fails | Run `scripts/demo_report.py --stdout`: the same results in the terminal, offline |
| Backend fails | Restart uvicorn (about 3 s). Check that the workbook is at `Usecase/…xlsx` |
| OpenAI slow or down | Nothing to do: the answer falls back automatically and the panel shows `timeout` or `http_…`. Present it as a feature. |
| A judge asks for a different product | Use the dropdowns, or `?page=inventory&product=P10x` |
