from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Sequence

import numpy as np


MODEL_ID = "sentence-transformers/all-MiniLM-L6-v2"
MODEL_REVISION = "c9745ed1d9f207416be6d2e6f8de32d1f16199bf"


class LocalEmbeddingBackend:
    def __init__(self, *, model_id: str = MODEL_ID) -> None:
        from sentence_transformers import SentenceTransformer

        self.model_id = model_id
        self.model_revision = MODEL_REVISION
        # Explicit CPU avoids auto-selected MPS consuming the entire shared-memory
        # Mac during concurrent baselines. Device is part of execution provenance.
        self._model = SentenceTransformer(model_id, revision=MODEL_REVISION, local_files_only=True, device="cpu")

    @property
    def dimension(self) -> int:
        return int(self._model.get_sentence_embedding_dimension())

    def encode(self, texts: Sequence[str], *, batch_size: int = 128) -> np.ndarray:
        if not texts:
            return np.empty((0, self.dimension), dtype=np.float32)
        return np.asarray(
            self._model.encode(
                list(texts),
                batch_size=batch_size,
                normalize_embeddings=True,
                show_progress_bar=False,
            ),
            dtype=np.float32,
        )

    def evidence(self) -> dict:
        return {
            "model_id": self.model_id,
            "model_revision": self.model_revision,
            "dimension": self.dimension,
            "device": "cpu",
        }


def hash_vectors(vectors: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(vectors).tobytes()).hexdigest()
