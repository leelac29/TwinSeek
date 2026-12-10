from __future__ import annotations
import hashlib
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

from config import cfg

_PDF_WORKER = Path(__file__).resolve().with_name("pdf_worker.py")
PDF_TIMEOUT_SECONDS = 120
MAX_PDF_PAGES = 1000           # must match pdf_worker.MAX_PAGES
_EXIT_TOO_MANY_PAGES = 3       # pdf_worker.EXIT_TOO_MANY_PAGES


class PdfError(ValueError):
    """The PDF could not be read within the limits."""

    def __init__(self, message: str, too_many_pages: bool = False):
        super().__init__(message)
        self.too_many_pages = too_many_pages


@dataclass
class Chunk:
    text: str
    metadata: dict = field(default_factory=dict)

    @property
    def chunk_id(self) -> str:
        # Includes where the passage came from, so the same text in two documents
        # (or twice in one) gets two different IDs and citations don't merge.
        m = self.metadata
        key = json.dumps([m.get("source"), m.get("page"), m.get("chunk_index"), self.text])
        return hashlib.sha256(key.encode()).hexdigest()[:16]


def _split_text(text: str, chunk_size: int, overlap: int) -> List[str]:
    """Sentence-aware sliding window chunker."""
    # Split into sentences first (rough)
    sentences = re.split(r'(?<=[.!?])\s+', text.strip())
    chunks, current, current_len = [], [], 0

    for sent in sentences:
        words = sent.split()
        if current_len + len(words) > chunk_size and current:
            chunks.append(" ".join(current))
            # keep overlap. overlap == 0 needs its own case: current[-0:] is the
            # whole list, which made every passage repeat all the text before it.
            if overlap <= 0:
                overlap_words = []
            elif overlap < len(current):
                overlap_words = current[-overlap:]
            else:
                overlap_words = current
            current = overlap_words
            current_len = len(current)
        current.extend(words)
        current_len += len(words)

    if current:
        chunks.append(" ".join(current))
    return [c for c in chunks if len(c.split()) >= 10]


def _run_pdf_worker(mode: str, path: str | Path) -> dict:
    """Parse a PDF in a child process with CPU, memory and time limits (see pdf_worker.py)."""
    try:
        r = subprocess.run(  # noqa: S603 - fixed argv, our own interpreter and worker; no shell
            [sys.executable, "-I", str(_PDF_WORKER), mode, str(Path(path).resolve())],
            capture_output=True, timeout=PDF_TIMEOUT_SECONDS, check=False,
        )
    except subprocess.TimeoutExpired:
        raise PdfError(f"Reading {Path(path).name} took longer than {PDF_TIMEOUT_SECONDS} seconds") from None
    if r.returncode == _EXIT_TOO_MANY_PAGES:
        raise PdfError(f"More than {MAX_PDF_PAGES} pages", too_many_pages=True)
    if r.returncode != 0:
        raise PdfError(f"{Path(path).name} could not be read as a PDF")
    try:
        return json.loads(r.stdout)
    except ValueError:
        raise PdfError(f"{Path(path).name} could not be read as a PDF") from None


def check_pdf(path: str | Path) -> int:
    """Open a PDF in the limited child process and return its page count, or raise PdfError."""
    return int(_run_pdf_worker("check", path)["pages"])


def read_pdf_pages(path: str | Path) -> List[Tuple[int, str]]:
    """Text of every page, numbered from 1. Pages without a text layer give ''."""
    pages = _run_pdf_worker("pages", path)["pages"]
    return [(n, str(text)) for n, text in enumerate(pages, start=1)]


def chunk_pdf_pages(
    path: str | Path,
    pages: List[Tuple[int, str]],
    chunk_size: Optional[int] = None,
    chunk_overlap: Optional[int] = None,
) -> List[Chunk]:
    """Split already-read pages into chunks. Each page is split on its own."""
    path = Path(path)
    size = cfg.chunk_size if chunk_size is None else chunk_size
    overlap = cfg.chunk_overlap if chunk_overlap is None else chunk_overlap
    chunks: List[Chunk] = []
    global_idx = 0

    for page_num, raw in pages:
        if not raw.strip():
            continue
        page_chunks = _split_text(raw, size, overlap)
        for local_idx, chunk_text in enumerate(page_chunks):
            chunks.append(Chunk(
                text=chunk_text,
                metadata={
                    "source": path.name,
                    "source_path": str(path),
                    "page": page_num,
                    "chunk_index": global_idx,
                    "local_chunk_in_page": local_idx,
                    "word_count": len(chunk_text.split()),
                    "char_count": len(chunk_text),
                }
            ))
            global_idx += 1

    return chunks


def load_pdf(path: str | Path) -> List[Chunk]:
    path = Path(path)
    return chunk_pdf_pages(path, read_pdf_pages(path))


def read_text_file(path: str | Path) -> str:
    return Path(path).read_text(encoding="utf-8", errors="ignore")


def chunk_text(
    path: str | Path,
    text: str,
    chunk_size: Optional[int] = None,
    chunk_overlap: Optional[int] = None,
) -> List[Chunk]:
    path = Path(path)
    size = cfg.chunk_size if chunk_size is None else chunk_size
    overlap = cfg.chunk_overlap if chunk_overlap is None else chunk_overlap
    raw_chunks = _split_text(text, size, overlap)
    return [
        Chunk(
            text=c,
            metadata={
                "source": path.name,
                "source_path": str(path),
                "page": None,
                "chunk_index": i,
                "word_count": len(c.split()),
                "char_count": len(c),
            }
        )
        for i, c in enumerate(raw_chunks)
    ]


def load_text(path: str | Path) -> List[Chunk]:
    return chunk_text(path, read_text_file(path))


def load_documents(paths: List[str | Path]) -> List[Chunk]:
    chunks = []
    for raw in paths:
        p = Path(raw)
        if p.suffix.lower() == ".pdf":
            chunks.extend(load_pdf(p))
        else:
            chunks.extend(load_text(p))
    return chunks
