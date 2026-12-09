"""Dense-vector helpers for local brute-force similarity (personal scale).

For a single-user corpus, exact brute-force cosine is simpler and more accurate
than an ANN index; `sqlite-vec` remains available for larger corpora.
"""

from __future__ import annotations

import numpy as np


def pack(vector) -> bytes:
    return np.asarray(vector, dtype=np.float32).tobytes()


def unpack(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype=np.float32)


def cosine_topk(query, matrix: np.ndarray, ids: list, k: int = 10) -> list[tuple]:
    """Return the top-k `(id, cosine_similarity)` rows for `query` against `matrix`.

    `matrix` is (n, dim); `ids` aligns to its rows.
    """
    q = np.asarray(query, dtype=np.float32)
    if matrix.size == 0:
        return []
    m = matrix.reshape(-1, q.shape[0])
    denom = np.linalg.norm(m, axis=1) * np.linalg.norm(q)
    denom = np.where(denom == 0, 1e-9, denom)
    scores = (m @ q) / denom
    order = np.argsort(-scores)[:k]
    return [(ids[i], float(scores[i])) for i in order]
