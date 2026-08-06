"""Build the Chroma policy index from Markdown corpus."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from src.Rag.ingestion.indexer import build_index


def main() -> None:
    parser = argparse.ArgumentParser(description="Index policy documents into ChromaDB.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-embed and upsert even when all document IDs already exist.",
    )
    args = parser.parse_args()

    count = build_index(force=args.force)
    if count:
        print(f"Indexed {count} policy documents.")
    else:
        print("Index is up to date; no documents were re-indexed.")


if __name__ == "__main__":
    main()
