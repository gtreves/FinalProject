"""Agent tool for searching customer support policy documents."""

from __future__ import annotations

from src.Rag.retrieval.search import search_policies


def run(query: str, top_k: int | None = None) -> str:
    """Run policy search and return compact markdown for LLM context."""
    results = search_policies(query, top_k=top_k)
    if not results:
        return "No matching policy documents were found."

    sections: list[str] = []
    for index, result in enumerate(results, start=1):
        sections.append(
            "\n".join(
                [
                    f"### Result {index}: {result.title} (doc {result.document_id})",
                    f"Relevance: {result.score:.3f}",
                    f"Summary: {result.short_description}",
                    result.content,
                ]
            )
        )

    return "\n\n---\n\n".join(sections)
