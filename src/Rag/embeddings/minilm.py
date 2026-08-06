"""Lazy singleton wrapper around all-MiniLM-L6-v2 for indexing and query."""

from __future__ import annotations

from typing import Any

import numpy as np
from chromadb.api.types import Documents, EmbeddingFunction, Embeddings, Space
from chromadb.utils.embedding_functions import register_embedding_function
from sentence_transformers import SentenceTransformer

from src.config import EMBEDDING_MODEL

_model: SentenceTransformer | None = None


def get_model() -> SentenceTransformer:
    """Return the shared SentenceTransformer instance, loading it on first use."""
    global _model
    if _model is None:
        _model = SentenceTransformer(EMBEDDING_MODEL)
    return _model


def embed_documents(texts: list[str]) -> list[list[float]]:
    """Batch-encode document texts for indexing."""
    if not texts:
        return []
    embeddings = get_model().encode(list(texts), convert_to_numpy=True)
    return [embedding.tolist() for embedding in embeddings]


def embed_query(text: str) -> list[float]:
    """Encode a single query string for retrieval."""
    embedding = get_model().encode(text, convert_to_numpy=True)
    return embedding.tolist()


@register_embedding_function
class MiniLMEmbeddingFunction(EmbeddingFunction[Documents]):
    """Chroma embedding function backed by the shared MiniLM singleton."""

    def __init__(self, model_name: str = EMBEDDING_MODEL) -> None:
        self.model_name = model_name

    def __call__(self, input: Documents) -> Embeddings:
        embeddings = get_model().encode(list(input), convert_to_numpy=True)
        return [np.array(embedding, dtype=np.float32) for embedding in embeddings]

    @staticmethod
    def name() -> str:
        return "minilm_l6_v2"

    @staticmethod
    def build_from_config(config: dict[str, Any]) -> MiniLMEmbeddingFunction:
        model_name = config.get("model_name", EMBEDDING_MODEL)
        return MiniLMEmbeddingFunction(model_name=model_name)

    def get_config(self) -> dict[str, Any]:
        return {"model_name": self.model_name}

    def default_space(self) -> Space:
        return "cosine"


_embedding_function: MiniLMEmbeddingFunction | None = None


def get_embedding_function() -> MiniLMEmbeddingFunction:
    """Return the shared Chroma embedding function instance."""
    global _embedding_function
    if _embedding_function is None:
        _embedding_function = MiniLMEmbeddingFunction()
    return _embedding_function
