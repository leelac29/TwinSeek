from __future__ import annotations
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

from config import cfg
from core.document_processor import Chunk
from core.fs import private_dir

META_FILE = "bm25_metadata.json"


def _tokenize(text: str) -> List[str]:
    return text.lower().split()


class BM25Okapi:
    """Okapi BM25, the same scoring as rank_bm25.BM25Okapi (k1=1.5, b=0.75, epsilon=0.25).

    Kept in the repo instead of depending on rank-bm25, which is no longer maintained.
    """

    def __init__(self, corpus: List[List[str]], k1: float = 1.5, b: float = 0.75, epsilon: float = 0.25):
        self.k1, self.b, self.epsilon = k1, b, epsilon
        self.doc_len = np.array([len(doc) for doc in corpus], dtype=np.float64)
        self.corpus_size = len(corpus)
        self.avgdl = float(self.doc_len.mean()) if self.corpus_size else 0.0
        self.doc_freqs: List[Dict[str, int]] = []
        df: Dict[str, int] = {}
        for doc in corpus:
            freqs: Dict[str, int] = {}
            for word in doc:
                freqs[word] = freqs.get(word, 0) + 1
            self.doc_freqs.append(freqs)
            for word in freqs:
                df[word] = df.get(word, 0) + 1

        # Terms in more than half the documents get a negative IDF; like rank_bm25,
        # floor those at epsilon times the average IDF.
        self.idf: Dict[str, float] = {}
        negative = []
        for word, freq in df.items():
            idf = math.log(self.corpus_size - freq + 0.5) - math.log(freq + 0.5)
            self.idf[word] = idf
            if idf < 0:
                negative.append(word)
        average_idf = sum(self.idf.values()) / len(self.idf) if self.idf else 0.0
        for word in negative:
            self.idf[word] = self.epsilon * average_idf

    def get_scores(self, query: List[str]) -> np.ndarray:
        scores = np.zeros(self.corpus_size)
        if not self.corpus_size or self.avgdl == 0:
            return scores
        norm = self.k1 * (1 - self.b + self.b * self.doc_len / self.avgdl)
        for term in query:
            idf = self.idf.get(term)
            if not idf:
                continue
            tf = np.array([d.get(term, 0) for d in self.doc_freqs], dtype=np.float64)
            scores += idf * (tf * (self.k1 + 1) / (tf + norm))
        return scores


class BM25Store:
    def __init__(self):
        self._bm25: Optional[BM25Okapi] = None
        self._metadata: List[Dict[str, Any]] = []

    def add_chunks(self, chunks: List[Chunk]) -> None:
        self.set_entries([{**c.metadata, "chunk_id": c.chunk_id, "text": c.text} for c in chunks])

    def set_entries(self, entries: List[Dict[str, Any]]) -> None:
        """Build the index from passage metadata that already has chunk_id and text."""
        self._metadata = [dict(e) for e in entries]
        self._bm25 = BM25Okapi([_tokenize(e["text"]) for e in self._metadata]) if self._metadata else None

    def search(self, query: str, top_k: int = cfg.top_k_sparse) -> List[Dict[str, Any]]:
        if self._bm25 is None:
            return []
        tokens = _tokenize(query)
        scores = self._bm25.get_scores(tokens)
        top_indices = scores.argsort()[::-1][:top_k]
        results = []
        for rank, idx in enumerate(top_indices, start=1):
            entry = dict(self._metadata[idx])
            entry["bm25_score"] = float(scores[idx])
            entry["rank_sparse"] = rank
            results.append(entry)
        return results

    # Only the passage text and metadata are saved, as JSON; the BM25 statistics
    # are rebuilt on load. No pickle: loading an index file must never run code.
    def save(self, directory: Path | str) -> None:
        directory = private_dir(directory)
        (directory / META_FILE).write_text(json.dumps(self._metadata))

    def load(self, directory: Path | str) -> None:
        data = json.loads((Path(directory) / META_FILE).read_text())
        if not isinstance(data, list) or not all(isinstance(e, dict) and isinstance(e.get("text"), str) for e in data):
            raise ValueError(f"{META_FILE} is not a list of passages")
        self.set_entries(data)
