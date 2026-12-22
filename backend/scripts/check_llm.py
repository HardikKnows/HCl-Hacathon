"""
Check the optional OpenAI narrator configuration WITHOUT printing the key.

Usage (from the backend folder):
    .venv/bin/python scripts/check_llm.py            # verify key, list matching model IDs
    .venv/bin/python scripts/check_llm.py --ask      # also run the business question end to end

What it prints: whether a key is configured, the model ID, model IDs your key
can access (filtered), and for --ask the narrator status, latency and any
validation errors. Every message passes through redact() first.
"""

import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.llm_config import load_llm_settings, redact  # noqa: E402

BUSINESS_Q = ("Which product is most at risk next week, what do the latest supplier communications tell us, "
              "and what practical options should we consider before the customer deadline?")


def main() -> int:
    s = load_llm_settings()
    print("Settings:", s)                      # __repr__ never includes the key
    if not s.api_key:
        print("OPENAI_API_KEY is not set. Copy backend/.env.example to backend/.env and add your key.")
        return 1

    try:
        r = httpx.get(f"{s.base_url}/models", headers={"Authorization": f"Bearer {s.api_key}"},
                      timeout=s.timeout_seconds)
    except httpx.HTTPError as e:
        print("Could not reach the API:", redact(e))
        return 1
    if r.status_code != 200:
        print(f"API returned HTTP {r.status_code}:", redact(r.text[:300]))
        return 1
    ids = sorted(m["id"] for m in r.json().get("data", []))
    print(f"Key works. {len(ids)} models available.")
    interesting = [i for i in ids if any(k in i.lower() for k in ("luna", "5.6", "gpt-5"))]
    print("Candidate model IDs:", ", ".join(interesting) or "(none matched 'luna', '5.6' or 'gpt-5')")
    if s.model:
        print(f"Configured OPENAI_MODEL={s.model!r}:", "FOUND" if s.model in ids else "NOT in your model list")
    else:
        print("OPENAI_MODEL is empty: set it in backend/.env to one of the IDs above.")

    if "--ask" in sys.argv and s.enabled:
        from app.engines.document_intelligence.service import ask
        from app.services.analysis_service import (get_default_shortage, get_forecast, get_retriever,
                                                   get_supplier_risk)
        from app.services.data_service import get_bundle
        res = ask(BUSINESS_Q, bundle=get_bundle(), fc=get_forecast(), default_shortage=get_default_shortage(),
                  supplier_risk=get_supplier_risk(), retriever=get_retriever(), settings=s)
        n = res["narrator"]
        print(f"\nNarrator used: {n['used']} | status: {n['status']} | latency: {n['latency_ms']} ms | usage: {n['usage']}")
        if n["detail"]:
            print("Detail:", redact(n["detail"]))
        for e in n["validation_errors"]:
            print("  validation:", e)
        print("\nHeadline:", res["answer"]["headline"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
