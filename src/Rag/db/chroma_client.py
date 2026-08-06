"""Chroma HttpClient and collection factory for the local RAG server."""

from __future__ import annotations

import chromadb
from chromadb.api import ClientAPI
from chromadb.api.models.Collection import Collection

from src.config import CHROMA_HOST, CHROMA_PORT, COLLECTION_NAME
from src.Rag.embeddings.minilm import get_embedding_function

_client: ClientAPI | None = None


def get_client() -> ClientAPI:
    """Return a shared HttpClient connected to the local Chroma server."""
    global _client
    if _client is None:
        _client = chromadb.HttpClient(host=CHROMA_HOST, port=CHROMA_PORT)
    return _client


def get_or_create_collection(name: str | None = None) -> Collection:
    """Get or create a collection using the shared MiniLM embedding function."""
    collection_name = name or COLLECTION_NAME
    return get_client().get_or_create_collection(
        name=collection_name,
        embedding_function=get_embedding_function(),
    )
