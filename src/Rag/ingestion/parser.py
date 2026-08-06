"""Parse Markdown policy documents into document-level chunks."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from src.config import DATA_DIR

DOCUMENT_HEADER = re.compile(r"^## Document (\d+):\s*(.+)$")
SHORT_DESC_HEADER = re.compile(r"^\*\*Short description:\*\*\s*$")
POLICY_HEADER = re.compile(r"^\*\*Policy content:\*\*\s*$")


@dataclass(frozen=True)
class DocumentChunk:
    id: str
    text: str
    metadata: dict[str, str]


def _read_until_boundary(lines: list[str], start: int) -> tuple[str, int]:
    """Read lines until a section boundary (policy header, rule, or next document)."""
    body_lines: list[str] = []
    index = start
    while index < len(lines):
        line = lines[index]
        if (
            DOCUMENT_HEADER.match(line)
            or POLICY_HEADER.match(line)
            or (line.strip() == "---" and body_lines)
        ):
            break
        body_lines.append(line)
        index += 1
    return "\n".join(body_lines).strip(), index


def _parse_document_block(
    document_id: str,
    title: str,
    lines: list[str],
    start: int,
    source_file: str,
) -> tuple[DocumentChunk | None, int]:
    short_description = ""
    policy_content = ""
    index = start

    while index < len(lines):
        line = lines[index]
        if DOCUMENT_HEADER.match(line):
            break
        if SHORT_DESC_HEADER.match(line):
            short_description, index = _read_until_boundary(lines, index + 1)
            continue
        if POLICY_HEADER.match(line):
            policy_content, index = _read_until_boundary(lines, index + 1)
            if index < len(lines) and lines[index].strip() == "---":
                index += 1
            break
        index += 1

    if not policy_content:
        return None, index

    text = (
        f"Title: {title}\n"
        f"Short description: {short_description}\n\n"
        f"{policy_content}"
    )
    metadata = {
        "document_id": document_id,
        "title": title,
        "short_description": short_description,
        "source_file": source_file,
    }
    return DocumentChunk(id=f"doc-{document_id}", text=text, metadata=metadata), index


def parse_markdown_file(path: Path) -> list[DocumentChunk]:
    """Parse one Markdown file into document-level chunks."""
    resolved_path = path.resolve()
    lines = resolved_path.read_text(encoding="utf-8").splitlines()
    chunks: list[DocumentChunk] = []
    index = 0

    while index < len(lines):
        match = DOCUMENT_HEADER.match(lines[index])
        if not match:
            index += 1
            continue

        document_id, title = match.group(1), match.group(2).strip()
        chunk, index = _parse_document_block(
            document_id=document_id,
            title=title,
            lines=lines,
            start=index + 1,
            source_file=str(resolved_path.relative_to(DATA_DIR.parent.resolve())),
        )
        if chunk is not None:
            chunks.append(chunk)

    return chunks


def parse_corpus(data_dir: Path | None = None) -> list[DocumentChunk]:
    """Scan Data/**/*.md and return all document chunks."""
    root = data_dir or DATA_DIR
    chunks: list[DocumentChunk] = []
    for path in sorted(root.rglob("*.md")):
        chunks.extend(parse_markdown_file(path))
    return chunks
