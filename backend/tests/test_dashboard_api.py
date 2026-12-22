"""
Dashboard consistency tests and an API contract test for every endpoint.

The dashboard must never disagree with the detail pages, so these tests check
that its numbers are exactly the engines' numbers. The API test calls every
endpoint through FastAPI's TestClient (validating the response schemas).
"""

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.analysis_service import get_dashboard, get_default_shortage, get_supplier_risk


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:   # runs the startup (lifespan) code too
        yield c


def test_dashboard_matches_engines():
    d, sh, sr = get_dashboard(), get_default_shortage(), get_supplier_risk()
    levels = {lvl: sum(1 for s in sh["series"] if s["risk_level"] == lvl) for lvl in ("critical", "high", "medium", "low")}
    assert d["counts"]["risk_levels"] == levels
    assert d["status"] == "critical"                                         # best-case shortfalls exist
    assert d["decision"]["product_id"] == sh["rankings"]["emerging_products"][0]["product_id"] == "P101"
    assert d["largest_shortfall"]["product_id"] == sh["rankings"]["absolute_products"][0]["product_id"] == "P108"
    assert len(d["products"]) == 10 and all(len(p["cells"]) == 3 for p in d["products"])
    assert d["supplier_summary"]["by_level"]["high"] == [s["supplier_id"] for s in sr["suppliers"] if s["risk_level"] == "high"]
    assert [w["kind"] for w in d["weekly_demand"]] == ["actual"] * 8 + ["forecast"]
    assert d["alerts"][0]["title"].startswith("P101: decision needed")


def test_surge_texts_state_their_scope():
    d = get_dashboard()
    assert any("(all warehouses): demand surge" in a["title"] for a in d["alerts"])
    assert d["decision"]["drivers"][0]["evidence"].startswith("P101 WH-WEST orders")


@pytest.mark.parametrize("method, url, body", [
    ("get", "/api/health", None),
    ("get", "/api/products", None),
    ("get", "/api/warehouses", None),
    ("get", "/api/suppliers", None),
    ("get", "/api/data/quality", None),
    ("get", "/api/dashboard/summary", None),
    ("get", "/api/demand/forecast?product_id=P101", None),
    ("get", "/api/demand/forecast?product_id=P110&warehouse_id=WH-WEST", None),
    ("get", "/api/demand/evaluation", None),
    ("get", "/api/demand/overview", None),
    ("get", "/api/shortages", None),
    ("get", "/api/shortages?demand_basis=base", None),
    ("get", "/api/shortages/demo-scenarios", None),
    ("post", "/api/shortages/simulate", {"commitments": [{"product_id": "P101", "warehouse_id": "WH-WEST", "quantity": 150}]}),
    ("get", "/api/suppliers/risk", None),
    ("get", "/api/suppliers/comparison?product_id=P101&quantity=50", None),
    ("get", "/api/intelligence/status", None),
    ("get", "/api/intelligence/search?q=transfer", None),
    ("post", "/api/intelligence/ask", {"question": "Which product is most at risk next week?", "use_llm": False}),
])
def test_every_endpoint_responds(client, method, url, body):
    r = getattr(client, method)(url, json=body) if body else getattr(client, method)(url)
    assert r.status_code == 200, r.text[:300]


@pytest.mark.parametrize("method, url, body, code", [
    ("get", "/api/demand/forecast?product_id=P999", None, 400),
    ("get", "/api/demand/forecast?product_id=P101&warehouse_id=WH-EAST", None, 400),
    ("post", "/api/shortages/simulate", {"commitments": [{"product_id": "P101", "warehouse_id": "WH-WEST", "quantity": -1}]}, 422),
    ("get", "/api/suppliers/comparison?product_id=P999", None, 400),
    ("post", "/api/intelligence/ask", {"question": "?"}, 422),
])
def test_bad_input_gives_clear_errors(client, method, url, body, code):
    r = getattr(client, method)(url, json=body) if body else getattr(client, method)(url)
    assert r.status_code == code
    assert "detail" in r.json()


def test_status_endpoint_never_leaks_a_key(client, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-DO-NOT-LEAK-123456")
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    r = client.get("/api/intelligence/status")
    assert r.json()["enabled"] is True and "sk-" not in r.text
