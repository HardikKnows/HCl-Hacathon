"""
Tests for Engine 4: retrieval, the evidence-grounded Q&A, and the optional
OpenAI narrator's safety net.

The OpenAI path is tested with a FAKE HTTP function, so these tests need no
network and no real key, and they prove the fallback behaviour for every
failure mode: invented numbers, unknown citations, superseded documents cited
as facts, timeouts and HTTP errors (with key redaction).
"""

import copy
import json

import httpx
import pytest

from app.core.llm_config import LLMSettings, redact
from app.data.loader import load_data_bundle
from app.engines.document_intelligence.narrators import validate_answer
from app.engines.document_intelligence.retriever import DocumentRetriever, extract_entities
from app.engines.document_intelligence.service import ask, detect_intent
from app.engines.forecasting.engine import run_forecasting
from app.engines.shortage.engine import run_shortage
from app.engines.supplier_risk.engine import run_supplier_risk

BUSINESS_Q = ("Which product is most at risk next week, what do the latest supplier communications tell us, "
              "and what practical options should we consider before the customer deadline?")
FAKE_KEY = "sk-test-SECRET1234567890"


@pytest.fixture(scope="module")
def ctx():
    b = load_data_bundle()
    fc = run_forecasting(b)
    return {"bundle": b, "fc": fc, "default_shortage": run_shortage(b, fc),
            "supplier_risk": run_supplier_risk(b), "retriever": DocumentRetriever(b.documents)}


def _settings(enabled=True):
    return LLMSettings(api_key=FAKE_KEY if enabled else "", model="test-model" if enabled else "",
                       base_url="https://llm.invalid/v1", timeout_seconds=5, enabled_flag=True)


def _ask(ctx, q=BUSINESS_Q, settings=None, post=None, **kw):
    return ask(q, settings=settings or _settings(enabled=False), post=post, **ctx, **kw)


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code, self._payload = status_code, payload
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


def fake_llm(answer=None, status=200, error=None, exc=None, calls=None):
    """Build a fake httpx.post that returns `answer` as the model's JSON content."""
    def post(url, json=None, headers=None, timeout=None):
        if calls is not None:
            calls.append({"url": url, "body": json, "headers": headers})
        if exc:
            raise exc
        if status != 200:
            return FakeResponse(status, {"error": {"message": error}})
        return FakeResponse(200, {"choices": [{"message": {"content": globals()["json"].dumps(answer)}}],
                                  "usage": {"total_tokens": 123}})
    return post


# ---------------------------------------------------------------------------
# Retrieval
# ---------------------------------------------------------------------------

def test_superseded_policy_is_history_with_replacement(ctx):
    res = ctx["retriever"].search("What is the emergency transfer policy?")
    assert [d["doc_id"] for d in res["superseded"]] == ["DOC-013"]
    assert res["superseded"][0]["superseded_by"] == ["DOC-001"]
    assert "DOC-013" not in [d["doc_id"] for d in res["current"]]
    assert res["current"][0]["doc_id"] == "DOC-001"


def test_entity_boost_finds_supplier_notices(ctx):
    res = ctx["retriever"].search("Can S206 deliver P101 before the deadline?")
    assert [d["doc_id"] for d in res["current"][:2]] == ["DOC-006", "DOC-019"]
    assert res["superseded"][0]["doc_id"] == "DOC-005"


def test_off_topic_question_retrieves_nothing(ctx):
    res = ctx["retriever"].search("What is the weather in Delhi?")
    assert res == {"current": [], "superseded": []}


def test_entity_extraction_and_intent():
    e = extract_entities("Can s206 ship P101 to wh-west?")
    assert e == {"products": ["P101"], "suppliers": ["S206"], "warehouses": ["WH-WEST"]}
    assert detect_intent(BUSINESS_Q, extract_entities(BUSINESS_Q)) == "overview"
    assert detect_intent("Is S201 reliable?", extract_entities("Is S201 reliable?")) == "supplier"
    assert detect_intent("What is our transfer policy?", extract_entities("")) == "policy"


# ---------------------------------------------------------------------------
# Deterministic answer for the business question
# ---------------------------------------------------------------------------

def test_business_question_answer(ctx):
    r = _ask(ctx)
    a = r["answer"]
    assert r["intent"] == "overview" and r["focus"]["products"] == ["P101"]
    assert "P101" in a["headline"] and "P108" in a["headline"]          # both rankings named
    comm_docs = [i["sources"][1] for i in a["communications"]]
    assert comm_docs == ["DOC-019", "DOC-011", "DOC-006", "DOC-004"]     # newest first
    gap_text = " ".join(i["text"] for i in a["gaps"])
    assert "DOC-005" in gap_text and "SUPERSEDED" in gap_text           # superseded only as history
    assert "no quantity" in gap_text                                    # DOC-012 gap acknowledged
    assert any(r_["requires_approval"] for r_ in a["recommendations"])  # S206 premium needs approval
    assert r["narrator"]["used"] == "deterministic" and r["narrator"]["status"] == "llm_disabled"


def test_deterministic_answer_passes_the_llm_validator(ctx):
    # The same grounding rules the LLM must meet are met by the deterministic narrator.
    r = _ask(ctx)
    from app.engines.document_intelligence.evidence import EvidencePack, EvidenceItem
    pack = EvidencePack()
    pack.items = [EvidenceItem(**e) for e in r["evidence"]]
    assert validate_answer(r["answer"], pack, BUSINESS_Q) == []


def test_insufficient_evidence(ctx):
    r = _ask(ctx, "What is the weather in Delhi?")
    assert r["answer"]["insufficient_evidence"] is True and r["evidence"] == []
    r = _ask(ctx, "Status of P999?")
    assert r["answer"]["insufficient_evidence"] is True and "not in the dataset" in r["answer"]["headline"]


def test_commitment_flows_into_answer(ctx):
    r = _ask(ctx, "Can S206 deliver P101 before the customer deadline, and at what cost?",
             commitments=[{"product_id": "P101", "warehouse_id": "WH-WEST", "quantity": 150}])
    assert "80,625" in r["answer"]["headline"]          # 150 x 537.5 INR, calculated in Python
    assert any("Planner input" in e["text"] for e in r["evidence"])


# ---------------------------------------------------------------------------
# OpenAI narrator: acceptance and every fallback path
# ---------------------------------------------------------------------------

def _deterministic(ctx):
    return _ask(ctx)["answer"]


def test_llm_valid_answer_is_used(ctx):
    calls = []
    good = copy.deepcopy(_deterministic(ctx))
    good["headline"] = "P101 is the most urgent emerging risk; P108 has the largest projected shortfall."
    r = _ask(ctx, settings=_settings(), post=fake_llm(good, calls=calls))
    assert r["narrator"]["used"] == "openai" and r["narrator"]["status"] == "ok"
    assert r["answer"]["headline"] == good["headline"]
    body = calls[0]["body"]
    assert body["model"] == "test-model"
    assert body["response_format"]["json_schema"]["strict"] is True
    assert calls[0]["url"] == "https://llm.invalid/v1/chat/completions"


@pytest.mark.parametrize("mutate, expected_error", [
    (lambda a: a.update(headline="P101 will be short by 437 units."), "number 437"),
    (lambda a: a["facts"][0]["sources"].append("E999"), "unknown source E999"),
    (lambda a: a["facts"].append({"text": "S201 delivers within seven days.", "sources": ["DOC-005"]}),
     "superseded document DOC-005"),
    (lambda a: a["estimates"].append({"text": "Arrives 2026-10-02.", "sources": ["E4"]}), "date 2026-10-02"),
    (lambda a: a["facts"].append({"text": "No source here.", "sources": []}), "no source"),
])
def test_llm_ungrounded_answer_is_rejected(ctx, mutate, expected_error):
    bad = copy.deepcopy(_deterministic(ctx))
    mutate(bad)
    r = _ask(ctx, settings=_settings(), post=fake_llm(bad))
    assert r["narrator"]["used"] == "deterministic"
    assert r["narrator"]["status"] == "rejected"
    assert any(expected_error in e for e in r["narrator"]["validation_errors"])
    assert r["answer"] == _deterministic(ctx)          # fell back to the deterministic answer


def test_llm_timeout_falls_back(ctx):
    r = _ask(ctx, settings=_settings(), post=fake_llm(exc=httpx.ReadTimeout("slow")))
    assert r["narrator"]["status"] == "timeout" and r["narrator"]["used"] == "deterministic"


def test_llm_http_error_is_redacted(ctx):
    r = _ask(ctx, settings=_settings(),
             post=fake_llm(status=401, error=f"Incorrect API key provided: {FAKE_KEY}."))
    assert r["narrator"]["status"] == "http_401"
    assert "sk-" not in r["narrator"]["detail"] and "[REDACTED]" in r["narrator"]["detail"]


def test_llm_invalid_json_falls_back(ctx):
    def post(url, json=None, headers=None, timeout=None):
        return FakeResponse(200, {"choices": [{"message": {"content": "not json"}}]})
    r = _ask(ctx, settings=_settings(), post=post)
    assert r["narrator"]["status"] == "invalid_json" and r["narrator"]["used"] == "deterministic"


def test_llm_not_called_when_disabled_or_not_requested(ctx):
    calls = []
    r = _ask(ctx, settings=_settings(enabled=False), post=fake_llm({}, calls=calls))
    assert r["narrator"]["status"] == "llm_disabled" and calls == []
    r = _ask(ctx, settings=_settings(), post=fake_llm({}, calls=calls), use_llm=False)
    assert r["narrator"]["status"] == "not_requested" and calls == []


def test_key_never_exposed():
    s = _settings()
    assert FAKE_KEY not in repr(s)
    assert FAKE_KEY not in json.dumps(s.public_status())
    assert redact(f"error for key {FAKE_KEY} and sk-proj-****abcd") == "error for key [REDACTED] and [REDACTED]"
