"""
Operational intelligence endpoints (Engine 4) and the analysis reload.

    POST /api/intelligence/ask      planner question -> grounded, sectioned answer
    GET  /api/intelligence/status   is the OpenAI narrator configured? (never the key)
    GET  /api/intelligence/search   raw document retrieval, for transparency
    POST /api/analysis/run          reload the workbook and recompute every engine

The OpenAI key is read on the SERVER from backend/.env. The browser only ever
receives the narrator's status and the finished answer.
"""

from fastapi import APIRouter, Query

from app.core.llm_config import load_llm_settings
from app.engines.document_intelligence.service import ask
from app.schemas.common import HealthResponse
from app.schemas.intelligence import AskRequest, AskResponse, LLMStatus, SearchResponse
from app.services.analysis_service import (
    get_default_shortage,
    get_forecast,
    get_retriever,
    get_supplier_risk,
    reset_all,
)
from app.services.data_service import get_bundle

router = APIRouter(tags=["Operational intelligence"])


@router.post("/intelligence/ask", response_model=AskResponse)
def intelligence_ask(req: AskRequest) -> dict:
    """Answer a planner question from engine results + retrieved documents."""
    return ask(
        req.question,
        bundle=get_bundle(), fc=get_forecast(), default_shortage=get_default_shortage(),
        supplier_risk=get_supplier_risk(), retriever=get_retriever(), settings=load_llm_settings(),
        commitments=[c.model_dump() for c in req.commitments], use_llm=req.use_llm,
    )


@router.get("/intelligence/status", response_model=LLMStatus)
def intelligence_status() -> dict:
    """Whether the optional LLM narrator is configured. Safe for the browser."""
    return load_llm_settings().public_status()


@router.get("/intelligence/search", response_model=SearchResponse)
def intelligence_search(q: str = Query(..., min_length=2, description="Search text")) -> dict:
    """Document retrieval only (no engines, no narrator)."""
    return {"query": q, "documents": get_retriever().search(q)}


@router.post("/analysis/run", response_model=HealthResponse)
def analysis_run() -> dict:
    """Reload the workbook from disk and recompute all engines (e.g. after editing the data)."""
    reset_all()
    from app.api.meta import health  # local import: reuse the health payload
    get_forecast(); get_default_shortage(); get_supplier_risk(); get_retriever()
    return health()
