"""
Narrators: turn an evidence pack into a planner-readable answer (Engine 4, part 3).

ONE INTERFACE, TWO IMPLEMENTATIONS
----------------------------------
Both narrators receive the SAME evidence pack and return the SAME answer
structure:

    headline, communications[], facts[], estimates[], assumptions[],
    recommendations[], gaps[], insufficient_evidence

(each list item = {"text", "sources"}; recommendations also carry
"requires_approval").

* DeterministicNarrator: pure Python. Always available, instant, offline.
  It is also the FALLBACK whenever the LLM is unavailable or fails validation.
* OpenAINarrator: sends the question + evidence pack to the OpenAI Chat
  Completions API with a strict JSON schema, then VALIDATES the reply before
  accepting it. The model only rephrases and prioritises: it never sees the raw
  workbook and cannot run calculations.

THE VALIDATION GATE (validate_answer)
-------------------------------------
An LLM answer is REJECTED, and the deterministic answer used instead, if:
  1. it is not valid JSON matching the schema;
  2. any item has no source, or cites an ID that is not in the evidence pack;
  3. a superseded document is cited as a fact, estimate, communication or
     recommendation (allowed only in "gaps");
  4. any number or date in the text does not appear in the evidence pack
     (small integers 0-10 and rounding differences are tolerated);
  5. it mentions a document, PO, product or supplier ID not in the evidence.
This is how "the LLM must never invent inventory figures, forecasts, delivery
dates or supplier metrics" is ENFORCED rather than just requested.
"""

from __future__ import annotations

import json
import re
import time
from typing import Callable

import httpx

from app.core.llm_config import LLMSettings, redact
from app.engines.document_intelligence.evidence import EvidencePack

SECTIONS = ["communications", "facts", "estimates", "assumptions", "recommendations", "gaps"]
MAX_ITEMS = 8

# ---------------------------------------------------------------------------
# Answer JSON schema (used for OpenAI structured output AND for validation)
# ---------------------------------------------------------------------------

_ITEM = {"type": "object", "additionalProperties": False, "required": ["text", "sources"],
         "properties": {"text": {"type": "string"}, "sources": {"type": "array", "items": {"type": "string"}}}}
_REC = {"type": "object", "additionalProperties": False, "required": ["text", "sources", "requires_approval"],
        "properties": {"text": {"type": "string"}, "sources": {"type": "array", "items": {"type": "string"}},
                       "requires_approval": {"type": "boolean"}}}
ANSWER_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["headline", *SECTIONS, "insufficient_evidence"],
    "properties": {
        "headline": {"type": "string"},
        "communications": {"type": "array", "items": _ITEM},
        "facts": {"type": "array", "items": _ITEM},
        "estimates": {"type": "array", "items": _ITEM},
        "assumptions": {"type": "array", "items": _ITEM},
        "recommendations": {"type": "array", "items": _REC},
        "gaps": {"type": "array", "items": _ITEM},
        "insufficient_evidence": {"type": "boolean"},
    },
}


# ---------------------------------------------------------------------------
# Deterministic narrator
# ---------------------------------------------------------------------------

class DeterministicNarrator:
    """Builds the answer directly from the evidence pack with fixed rules."""

    name = "deterministic"

    def compose(self, question: str, headline: str, pack: EvidencePack, insufficient: bool) -> dict:
        def items(*kinds, group=None, limit=MAX_ITEMS):
            return [{"text": i.text, "sources": [i.id] + i.sources} for i in pack.of(*kinds, group=group)][:limit]

        comms = [i for i in pack.items if i.group == "communication" and i.kind == "document"]
        # Latest communications first: the effective date is inside the text, so sort on it.
        comms.sort(key=lambda i: re.search(r"effective (\d{4}-\d{2}-\d{2})", i.text).group(1), reverse=True)
        recs = [{"text": i.text, "sources": [i.id] + i.sources, "requires_approval": "DOC-017" in i.text}
                for i in pack.of("recommendation")][:MAX_ITEMS]
        return {
            "headline": headline,
            "communications": [{"text": i.text, "sources": [i.id] + i.sources} for i in comms][:MAX_ITEMS],
            "facts": (items("fact") + items("document", group="policy"))[:MAX_ITEMS * 2],
            "estimates": items("estimate", limit=MAX_ITEMS * 2),
            "assumptions": items("assumption"),
            "recommendations": recs,
            "gaps": items("gap", "superseded", limit=MAX_ITEMS * 2),
            "insufficient_evidence": insufficient,
        }


# ---------------------------------------------------------------------------
# Validation gate for LLM output
# ---------------------------------------------------------------------------

_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_ID_RE = re.compile(r"\b(?:DOC-\d{3}|PO\d{5}|P\d{3}|S\d{3}|WH-[A-Z]+|E\d+)\b")
_NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
SMALL_INT_ALLOWANCE = 10


def _numbers(text: str) -> list[float]:
    """All numbers in a text, ignoring IDs (P101, DOC-004) and ISO dates."""
    t = _DATE_RE.sub(" ", text)
    t = _ID_RE.sub(" ", t)
    return [float(n.replace(",", "")) for n in _NUM_RE.findall(t) if n.replace(",", "").replace(".", "").isdigit()]


def _allowed(pack: EvidencePack, question: str) -> tuple[set[float], set[str], set[str]]:
    """Numbers, ISO dates and IDs that the answer is allowed to use."""
    corpus = " ".join(i.text + " " + " ".join(i.sources) for i in pack.items) + " " + question
    nums = set(_numbers(corpus))
    dates = {m.group(0) for m in _DATE_RE.finditer(corpus)}
    for m in _DATE_RE.finditer(corpus):        # allow "29 Sep" style references to evidence dates
        nums.update({float(m.group(1)), float(int(m.group(2))), float(int(m.group(3)))})
    ids = set(_ID_RE.findall(corpus)) | {i.id for i in pack.items}
    return nums, dates, ids


def _number_ok(n: float, allowed: set[float]) -> bool:
    if n.is_integer() and 0 <= n <= SMALL_INT_ALLOWANCE:
        return True
    return any(abs(n - a) <= 0.5 or (a and abs(n - a) / abs(a) <= 0.005) for a in allowed)


def validate_answer(answer: dict, pack: EvidencePack, question: str) -> list[str]:
    """Return a list of problems; an empty list means the answer is grounded."""
    errors: list[str] = []
    missing = [k for k in ["headline", *SECTIONS] if k not in answer]
    if missing:
        return [f"missing fields: {missing}"]
    nums, dates, ids = _allowed(pack, question)
    source_ids = {i.id for i in pack.items} | {s for i in pack.items for s in i.sources}
    # The superseded document is the one named at the START of a superseded item
    # ("DOC-005 (effective ...) is SUPERSEDED ..."). Its sources also list the
    # replacement documents, which must NOT be treated as superseded.
    superseded = {re.match(r"(DOC-\d{3})", i.text).group(1) for i in pack.of("superseded")}

    def check_text(where: str, text: str):
        for n in _numbers(text):
            if not _number_ok(n, nums):
                errors.append(f"{where}: number {n:g} is not in the evidence")
        for d in _DATE_RE.findall(text):
            iso = "-".join(d)
            if iso not in dates:
                errors.append(f"{where}: date {iso} is not in the evidence")
        for ident in _ID_RE.findall(text):
            if ident not in ids:
                errors.append(f"{where}: ID {ident} is not in the evidence")

    check_text("headline", answer["headline"])
    for sec in SECTIONS:
        for k, item in enumerate(answer[sec]):
            where = f"{sec}[{k}]"
            if not item.get("sources"):
                errors.append(f"{where}: no source cited")
            for s in item.get("sources", []):
                if s not in source_ids:
                    errors.append(f"{where}: unknown source {s}")
                if sec != "gaps" and s in superseded:
                    errors.append(f"{where}: cites superseded document {s} outside 'gaps'")
            check_text(where, item.get("text", ""))
    return errors


# ---------------------------------------------------------------------------
# OpenAI narrator
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = """You are a supply-chain planning assistant writing for a human planner.
You receive a question and an EVIDENCE PACK: numbered items (E1, E2, ...) produced by
Python analytics engines and by retrieval over company documents (DOC-xxx).

Rules you must follow:
1. Use ONLY the evidence pack. Every number, date, quantity, percentage, price, lead time,
   PO ID and document ID you write must appear in the evidence exactly as written there.
   Do not calculate, add, subtract, round, convert or estimate any new number.
2. Every list item must cite at least one source: evidence IDs (E1...) and/or document IDs
   (DOC-xxx) that appear in the evidence.
3. Put each statement in the right section:
   communications  what CURRENT supplier notices/emails say, latest first
   facts           recorded data and current documents
   estimates       model outputs and projections (forecasts, stock projections, arrival estimates)
   assumptions     modelling choices and planner inputs
   recommendations practical actions; set requires_approval=true when the evidence says
                   human approval is needed (e.g. DOC-017)
   gaps            missing information, contradictions and SUPERSEDED documents
4. Superseded documents are history. Never present them as current commitments and cite
   them only in "gaps".
5. Never invent supplier commitments, delivery dates, inventory figures, forecasts or
   performance metrics. Estimates must be described as estimates.
6. If the evidence does not answer the question, set insufficient_evidence=true and say
   what information is missing. Do not guess.
7. Be concise: a headline of at most two sentences that answers the question directly,
   and at most 6 items per section, in plain English. Write dates as YYYY-MM-DD."""


def build_user_prompt(question: str, as_of: str, pack: EvidencePack) -> str:
    evidence = [{"id": i.id, "kind": i.kind, "group": i.group, "text": i.text, "sources": i.sources}
                for i in pack.items]
    return (f"Question: {question}\nPlanning as-of date: {as_of}\n\n"
            f"EVIDENCE PACK (JSON):\n{json.dumps(evidence, ensure_ascii=False)}")


class OpenAINarrator:
    """
    Calls the OpenAI Chat Completions API with a strict JSON schema.

    ``post`` is injectable so tests can simulate success, timeouts, HTTP errors
    and invented numbers without a network connection or a real key.
    """

    name = "openai"

    def __init__(self, settings: LLMSettings, post: Callable | None = None):
        self.settings = settings
        self._post = post or httpx.post

    def compose(self, question: str, as_of: str, pack: EvidencePack) -> tuple[dict | None, dict]:
        """
        Returns (answer or None, meta). meta = {status, detail, latency_ms,
        validation_errors, usage}. status is one of: ok, timeout, network_error,
        http_<code>, refused, invalid_json, rejected.
        """
        s = self.settings
        meta = {"status": "", "detail": None, "latency_ms": None, "validation_errors": [], "usage": None}
        body = {
            "model": s.model,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                         {"role": "user", "content": build_user_prompt(question, as_of, pack)}],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "planner_answer", "strict": True, "schema": ANSWER_SCHEMA}},
            "max_completion_tokens": 6000,
        }
        t0 = time.perf_counter()
        try:
            resp = self._post(f"{s.base_url}/chat/completions", json=body, timeout=s.timeout_seconds,
                              headers={"Authorization": f"Bearer {s.api_key}", "Content-Type": "application/json"})
        except httpx.TimeoutException:
            meta.update(status="timeout", detail=f"No reply within {s.timeout_seconds:.0f} s.")
            return None, meta
        except httpx.HTTPError as e:
            meta.update(status="network_error", detail=redact(f"{type(e).__name__}: {e}"))
            return None, meta
        finally:
            meta["latency_ms"] = round((time.perf_counter() - t0) * 1000)

        if resp.status_code != 200:
            try:
                msg = resp.json().get("error", {}).get("message", "")
            except ValueError:
                msg = resp.text[:300]
            meta.update(status=f"http_{resp.status_code}", detail=redact(msg))
            return None, meta

        data = resp.json()
        meta["usage"] = data.get("usage")
        message = (data.get("choices") or [{}])[0].get("message", {})
        if message.get("refusal"):
            meta.update(status="refused", detail=redact(message["refusal"]))
            return None, meta
        try:
            answer = json.loads(message.get("content") or "")
        except (TypeError, ValueError):
            meta.update(status="invalid_json", detail="The reply was not valid JSON.")
            return None, meta

        errors = validate_answer(answer, pack, question)
        if errors:
            meta.update(status="rejected", detail="Reply failed grounding validation.", validation_errors=errors[:20])
            return None, meta
        meta["status"] = "ok"
        return answer, meta
