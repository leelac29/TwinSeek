from __future__ import annotations
import json
from pathlib import Path
from typing import List, Dict, Any

import faiss
import numpy as np

from config import cfg
from core.document_processor import Chunk
from core.embeddings import get_embedding_model
from core.fs import private_dir

VECTORS_FILE = "vectors.npy"
META_FILE = "metadata.json"
# Files written by older versions. They are pickles, so they are never loaded.
LEGACY_FILES = ("faiss.index", "metadata.pkl", "bm25.pkl")


def index_exists(directory: Path | str) -> bool:
    directory = Path(directory)
    return (directory / VECTORS_FILE).exists() and (directory / META_FILE).exists()


def legacy_index_exists(directory: Path | str) -> bool:
    directory = Path(directory)
    return not index_exists(directory) and any((directory / f).exists() for f in LEGACY_FILES)


class FAISSVectorStore:
    def __init__(self, dim: int = cfg.embedding_dim):
        self.dim = dim
        self.index = faiss.IndexFlatIP(dim)   # cosine (vectors are L2-normalised)
        self.metadata: List[Dict[str, Any]] = []
        self.texts: List[str] = []

    def add_chunks(self, chunks: List[Chunk], batch_size: int = 128, show_progress: bool = True) -> None:
        model = get_embedding_model()
        texts = [c.text for c in chunks]
        from tqdm import tqdm
        for start in tqdm(range(0, len(texts), batch_size), desc="Indexing", disable=not show_progress):
            batch = texts[start: start + batch_size]
            vecs = model.embed(batch)
            self.index.add(vecs)
            for i, c in enumerate(chunks[start: start + batch_size]):
                self.texts.append(c.text)
                self.metadata.append({**c.metadata, "chunk_id": c.chunk_id, "text": c.text})

    def search(self, query: str, top_k: int = cfg.top_k_dense) -> List[Dict[str, Any]]:
        model = get_embedding_model()
        q_vec = model.embed_one(query).reshape(1, -1)
        k = min(top_k, self.index.ntotal)
        if k == 0:
            return []
        scores, indices = self.index.search(q_vec, k)
        results = []
        for score, idx in zip(scores[0], indices[0]):
            if idx == -1:
                continue
            entry = dict(self.metadata[idx])
            entry["dense_score"] = float(score)
            entry["rank_dense"] = len(results) + 1
            results.append(entry)
        return results

    # Vectors are saved as a plain .npy array and metadata as JSON. Neither format
    # can carry code, unlike the pickle and faiss.read_index files used before.
    def save(self, directory: Path | str) -> None:
        directory = private_dir(directory)
        n = self.index.ntotal
        vecs = self.index.reconstruct_n(0, n) if n else np.zeros((0, self.dim), dtype=np.float32)
        with open(directory / VECTORS_FILE, "wb") as f:
            np.save(f, np.ascontiguousarray(vecs, dtype=np.float32), allow_pickle=False)
        (directory / META_FILE).write_text(json.dumps({"dim": int(self.index.d), "metadata": self.metadata}))

    def load(self, directory: Path | str) -> None:
        directory = Path(directory)
        vecs = np.load(directory / VECTORS_FILE, allow_pickle=False)
        data = json.loads((directory / META_FILE).read_text())
        metadata = data.get("metadata") if isinstance(data, dict) else None
        dim = data.get("dim") if isinstance(data, dict) else None
        if (
            not isinstance(metadata, list) or not isinstance(dim, int) or vecs.dtype != np.float32
            or vecs.ndim != 2 or vecs.shape != (len(metadata), dim)
            or not all(isinstance(m, dict) and isinstance(m.get("text"), str) for m in metadata)
        ):
            raise ValueError("The index files don't match each other. Rebuild the index.")
        self.dim = dim
        self.index = faiss.IndexFlatIP(dim)
        if len(vecs):
            self.index.add(np.ascontiguousarray(vecs))
        self.metadata = metadata
        self.texts = [m["text"] for m in metadata]

    @property
    def total_chunks(self) -> int:
        return self.index.ntotal
