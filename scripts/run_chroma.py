"""Run the local persistent Chroma vector database server."""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

import chromadb_rust_bindings

from src.config import CHROMA_HOST, CHROMA_PORT

CHROMA_DATA_DIR = PROJECT_ROOT / "chroma_data"


def main() -> None:
    CHROMA_DATA_DIR.mkdir(exist_ok=True)
    chromadb_rust_bindings.cli(
        [
            "chroma",
            "run",
            "--path",
            str(CHROMA_DATA_DIR),
            "--host",
            CHROMA_HOST,
            "--port",
            str(CHROMA_PORT),
        ]
    )


if __name__ == "__main__":
    main()
