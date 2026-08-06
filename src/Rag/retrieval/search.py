"""Semantic search over indexed policy documents."""

from __future__ import annotations

from dataclasses import dataclass

from src.config import DEFAULT_TOP_K
from src.Rag.db.chroma_client import get_or_create_collection
from src.Rag.embeddings.minilm import embed_query


@dataclass(frozen=True)
class SearchResult:
    title: str
    document_id: str
    content: str
    short_description: str
    score: float


def _distance_to_similarity(distance: float) -> float:
    return max(0.0, 1.0 - distance)


def search_policies(query: str, top_k: int | None = None) -> list[SearchResult]:
    """Return ranked policy hits for a natural-language query."""
    limit = top_k or DEFAULT_TOP_K
    collection = get_or_create_collection()
    results = collection.query(
        query_embeddings=[embed_query(query)],
        n_results=limit,
        include=["documents", "metadatas", "distances"],
    )

    hits: list[SearchResult] = []
    documents = results.get("documents", [[]])[0]
    metadatas = results.get("metadatas", [[]])[0]
    distances = results.get("distances", [[]])[0]

    for document, metadata, distance in zip(documents, metadatas, distances, strict=True):
        hits.append(
            SearchResult(
                title=metadata.get("title", ""),
                document_id=metadata.get("document_id", ""),
                content=document,
                short_description=metadata.get("short_description", ""),
                score=_distance_to_similarity(distance),
            )
        )

    return hits
