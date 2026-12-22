"""
Request and response models for the planner Q&A (Engine 4).

The answer is split into sections so a planner can always tell a recorded
fact from a model estimate, an assumption, a recommendation or a gap.
Every item lists its sources: evidence IDs (E1...) and document IDs (DOC-xxx).
"""

from pydantic import BaseModel, Field

from app.schemas.shortage import CommitmentIn


class AskRequest(BaseModel):
    """Body of POST /api/intelligence/ask."""

    question: str = Field(min_length=3, max_length=1000,
                          examples=["Which product is most at risk next week, what do the latest supplier "
                                    "communications tell us, and what practical options should we consider "
                                    "before the customer deadline?"])
    use_llm: bool = Field(True, description="Use the OpenAI narrator if configured (falls back automatically)")
    commitments: list[CommitmentIn] = Field(default_factory=list,
                                            description="Optional planner-entered customer commitments")


class AnswerItem(BaseModel):
    text: str
    sources: list[str]


class RecommendationItem(AnswerItem):
    requires_approval: bool


class Answer(BaseModel):
    headline: str
    communications: list[AnswerItem] = Field(description="What CURRENT supplier messages say, newest first")
    facts: list[AnswerItem]
    estimates: list[AnswerItem]
    assumptions: list[AnswerItem]
    recommendations: list[RecommendationItem]
    gaps: list[AnswerItem] = Field(description="Missing information, contradictions, superseded documents")
    insufficient_evidence: bool


class NarratorInfo(BaseModel):
    used: str = Field(description="'openai' or 'deterministic'")
    llm_available: bool
    model: str | None
    status: str = Field(description="ok | llm_disabled | not_requested | timeout | network_error | http_<code> | "
                                    "refused | invalid_json | rejected | skipped_insufficient_evidence")
    detail: str | None
    latency_ms: int | None
    validation_errors: list[str]
    usage: dict | None


class EvidenceOut(BaseModel):
    id: str
    kind: str = Field(description="fact | estimate | assumption | recommendation | gap | superseded | document")
    group: str
    text: str
    sources: list[str]


class Passage(BaseModel):
    chunk_id: str
    text: str


class RetrievedDoc(BaseModel):
    doc_id: str
    title: str
    type: str
    effective_date: str
    status: str
    score: float
    text: str
    best_passage: Passage
    products: list[str]
    suppliers: list[str]
    warehouses: list[str]
    superseded_by: list[str] | None = None


class RetrievedDocs(BaseModel):
    current: list[RetrievedDoc]
    superseded: list[RetrievedDoc]


class Focus(BaseModel):
    products: list[str]
    suppliers: list[str]
    warehouses: list[str]


class AskResponse(BaseModel):
    """Response of POST /api/intelligence/ask."""

    question: str
    intent: str = Field(description="overview | product | supplier | policy | general")
    as_of_date: str
    focus: Focus
    answer: Answer
    narrator: NarratorInfo
    evidence: list[EvidenceOut]
    documents: RetrievedDocs
    commitments: list[dict]


class LLMStatus(BaseModel):
    """Response of GET /api/intelligence/status. Never contains the API key."""

    provider: str
    enabled: bool
    model: str | None
    key_configured: bool
    reason_disabled: str | None


class SearchResponse(BaseModel):
    query: str
    documents: RetrievedDocs
