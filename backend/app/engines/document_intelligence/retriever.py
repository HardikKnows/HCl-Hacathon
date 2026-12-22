"""
Document retrieval over the Operational_Documents sheet (Engine 4, part 1).

PIPELINE
--------
1. LOAD      20 documents from the cleaned workbook (loader.clean_documents
             already parsed dates, tags and Current/Superseded status).
2. CHUNK     Split each document into sentences. Each sentence is a passage,
             e.g. DOC-004#2 = "Shipments may be delayed by 8 to 12 days."
             Documents are only 1-3 sentences, so a sentence is the natural
             "meaningful chunk": small enough to cite exactly, big enough to
             make sense on its own. The title is prepended for context.
3. EMBED     TF-IDF vectors (scikit-learn), words and word pairs. TF-IDF is a
             sparse "embedding" that needs no model download or API call,
             is deterministic, and works well on 20 short documents where the
             vocabulary (delay, transfer, priority, S201) is very specific.
             Dense embeddings would add cost and nondeterminism for no
             measurable gain at this size.
4. SCORE     cosine(question, passage) + metadata boosts when the question
             names the same product / supplier / warehouse as the document.
5. SPLIT     CURRENT documents are returned as usable evidence. SUPERSEDED
             documents are returned separately as HISTORY, with the current
             document that replaced them, and must never be presented as a
             current commitment.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

import numpy as np
import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

# Boosts added to the cosine score when the question and the document share an entity.
PRODUCT_BOOST = 0.25
SUPPLIER_BOOST = 0.25
WAREHOUSE_BOOST = 0.15
# Passages scoring below this are treated as not relevant.
MIN_SCORE = 0.05

_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")
ENTITY_PATTERNS = {
    "products": re.compile(r"\bP\d{3}\b", re.IGNORECASE),
    "suppliers": re.compile(r"\bS\d{3}\b", re.IGNORECASE),
    "warehouses": re.compile(r"\bWH-[A-Z]+\b", re.IGNORECASE),
}


def extract_entities(text: str) -> dict[str, list[str]]:
    """IDs mentioned in free text, e.g. {'products': ['P101'], 'suppliers': ['S206'], 'warehouses': []}."""
    return {k: sorted({m.upper() for m in p.findall(text or "")}) for k, p in ENTITY_PATTERNS.items()}


@dataclass
class Passage:
    """One sentence of one document, with the document's metadata."""

    chunk_id: str
    doc_id: str
    text: str
    position: int


class DocumentRetriever:
    """TF-IDF passage retriever with entity boosts and current/superseded separation."""

    def __init__(self, documents: pd.DataFrame):
        self.docs = documents.set_index("Document_ID", drop=False)
        self.passages: list[Passage] = []
        for _, d in documents.iterrows():
            for i, sentence in enumerate(s for s in _SENTENCE_RE.split(d["Document_Text"].strip()) if s):
                self.passages.append(Passage(f"{d['Document_ID']}#{i + 1}", d["Document_ID"], sentence, i + 1))
        # Each passage is indexed together with its document title and tags for context.
        corpus = [f"{self.docs.loc[p.doc_id, 'Title']}. {self.docs.loc[p.doc_id, 'Product_or_Supplier']}. {p.text}"
                  for p in self.passages]
        self.vectorizer = TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True, stop_words="english")
        self.matrix = self.vectorizer.fit_transform(corpus)

    # -----------------------------------------------------------------------
    def _boost(self, doc_id: str, ents: dict[str, list[str]]) -> float:
        d = self.docs.loc[doc_id]
        boost = 0.0
        if set(ents["products"]) & set(d["products"]):
            boost += PRODUCT_BOOST
        if set(ents["suppliers"]) & set(d["suppliers"]):
            boost += SUPPLIER_BOOST
        if set(ents["warehouses"]) & set(d["warehouses"]):
            boost += WAREHOUSE_BOOST
        return boost

    def search(self, query: str, entities: dict[str, list[str]] | None = None, top_k: int = 8) -> dict:
        """
        Rank documents for a query.

        Args:
            query:    the question (optionally expanded with intent keywords).
            entities: IDs to boost; defaults to the IDs found in the query.
            top_k:    maximum number of CURRENT documents returned.

        Returns {"current": [...], "superseded": [...]}; each item:
            doc_id, title, type, effective_date, status, score, text,
            best_passage {chunk_id, text, score}, products, suppliers, warehouses
        Superseded items also carry "superseded_by" (current doc IDs).
        """
        ents = entities or extract_entities(query)
        cos = cosine_similarity(self.vectorizer.transform([query]), self.matrix).ravel()
        best: dict[str, tuple[float, Passage]] = {}
        for score, p in zip(cos, self.passages):
            total = float(score) + self._boost(p.doc_id, ents)
            if p.doc_id not in best or total > best[p.doc_id][0]:
                best[p.doc_id] = (total, p)

        ranked = sorted(((s, p) for s, p in best.values() if s >= MIN_SCORE), key=lambda x: -x[0])
        current, superseded = [], []
        for score, p in ranked:
            item = self._doc_item(p.doc_id, score, p)
            if item["status"] == "Current":
                if len(current) < top_k:
                    current.append(item)
            else:
                item["superseded_by"] = self.replacement_for(p.doc_id)
                superseded.append(item)
        return {"current": current, "superseded": superseded}

    def _doc_item(self, doc_id: str, score: float, passage: Passage) -> dict:
        d = self.docs.loc[doc_id]
        return {
            "doc_id": doc_id, "title": d["Title"], "type": d["Document_Type"],
            "effective_date": d["effective_date"].date().isoformat(), "status": d["Status"],
            "score": round(score, 3), "text": d["Document_Text"],
            "best_passage": {"chunk_id": passage.chunk_id, "text": passage.text},
            "products": list(d["products"]), "suppliers": list(d["suppliers"]),
            "warehouses": list(d["warehouses"]),
        }

    def replacement_for(self, doc_id: str) -> list[str]:
        """
        Which CURRENT documents replace a superseded one.

        Rule 1: same supplier and product, later effective date (DOC-005 -> DOC-004, DOC-011).
        Rule 2 (company-wide policies): the most textually similar current
        document of the same type (DOC-013 -> DOC-001, "use the current
        inventory transfer guidance").
        """
        old = self.docs.loc[doc_id]
        cur = self.docs[self.docs["is_current"]]
        same = cur[cur["suppliers"].apply(lambda s: bool(set(s) & set(old["suppliers"])))
                   & cur["products"].apply(lambda p: bool(set(p) & set(old["products"])))
                   & (cur["effective_date"] > old["effective_date"])]
        if len(same) and old["suppliers"]:
            return same.sort_values("effective_date", ascending=False)["Document_ID"].tolist()
        pool = cur[cur["Document_Type"] == old["Document_Type"]]
        if not len(pool):
            return []
        sims = cosine_similarity(self.vectorizer.transform([old["Title"] + ". " + old["Document_Text"]]),
                                 self.vectorizer.transform((pool["Title"] + ". " + pool["Document_Text"]).tolist())).ravel()
        return [pool.iloc[int(np.argmax(sims))]["Document_ID"]]

    def documents_about(self, products=(), suppliers=(), warehouses=(), include_superseded=False) -> list[dict]:
        """All documents tagged with any of the given IDs, newest first (for 'latest communications')."""
        d = self.docs
        mask = (d["products"].apply(lambda x: bool(set(x) & set(products)))
                | d["suppliers"].apply(lambda x: bool(set(x) & set(suppliers)))
                | d["warehouses"].apply(lambda x: bool(set(x) & set(warehouses))))
        if not include_superseded:
            mask &= d["is_current"]
        out = d[mask].sort_values("effective_date", ascending=False)
        return [self._doc_item(r["Document_ID"], 1.0, Passage(f"{r['Document_ID']}#1", r["Document_ID"],
                                                              r["Document_Text"], 1)) for _, r in out.iterrows()]
