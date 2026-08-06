"""Index parsed policy documents into ChromaDB."""

from __future__ import annotations

from src.Rag.db.chroma_client import get_or_create_collection
from src.Rag.embeddings.minilm import embed_documents
from src.Rag.ingestion.parser import DocumentChunk, parse_corpus


def collection_has_ids(ids: list[str]) -> bool:
    """Return True when every ID already exists in the collection."""
    if not ids:
        return True
    collection = get_or_create_collection()
    existing = collection.get(ids=ids, include=[])
    return len(existing["ids"]) == len(ids)


def index_documents(chunks: list[DocumentChunk], *, force: bool = False) -> int:
    """Upsert document chunks into Chroma. Returns number of indexed chunks."""
    if not chunks:
        return 0

    ids = [chunk.id for chunk in chunks]
    if not force and collection_has_ids(ids):
        return 0

    texts = [chunk.text for chunk in chunks]
    metadatas = [chunk.metadata for chunk in chunks]
    embeddings = embed_documents(texts)

    collection = get_or_create_collection()
    collection.upsert(
        ids=ids,
        documents=texts,
        metadatas=metadatas,
        embeddings=embeddings,
    )
    return len(chunks)


def build_index(*, force: bool = False) -> int:
    """Parse the corpus and index all policy documents."""
    chunks = parse_corpus()
    return index_documents(chunks, force=force)
