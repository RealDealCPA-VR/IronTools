"""Embedding provider protocol and a deterministic hashed-embedding default."""
from __future__ import annotations

import hashlib
import math
from array import array
from typing import Protocol, Sequence, runtime_checkable

from .textutil import split_identifier, tokenize


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Anything that maps texts to fixed-size vectors. ``name`` is stored in the index."""

    name: str
    dim: int

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        ...


def _bucket(feature: str, dim: int) -> tuple[int, float]:
    h = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
    v = int.from_bytes(h, "little")
    return v % dim, (1.0 if (v >> 63) & 1 else -1.0)


class HashedEmbedding:
    """Feature hashing over normalised terms, term bigrams and identifier character trigrams.

    Deterministic, dependency-free and good at matching paraphrased identifiers
    (``calcTotal`` vs ``calculate_total``) because it shares stems and trigrams.
    """

    def __init__(self, dim: int = 256):
        self.dim = dim
        self.name = f"hashed-{dim}"

    def features(self, text: str) -> dict[str, float]:
        feats: dict[str, float] = {}
        terms = tokenize(text)
        for t in terms:
            feats["t:" + t] = feats.get("t:" + t, 0.0) + 1.0
        for a, b in zip(terms, terms[1:]):
            k = f"b:{a}_{b}"
            feats[k] = feats.get(k, 0.0) + 0.5
        for word in set(terms):
            w = f"^{word}$"
            for i in range(len(w) - 2):
                k = "c:" + w[i:i + 3]
                feats[k] = feats.get(k, 0.0) + 0.25
        return feats

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        out = []
        for text in texts:
            vec = [0.0] * self.dim
            for f, w in self.features(text).items():
                idx, sign = _bucket(f, self.dim)
                vec[idx] += sign * (1.0 + math.log(w)) if w >= 1 else sign * w
            norm = math.sqrt(sum(x * x for x in vec))
            if norm > 0:
                vec = [x / norm for x in vec]
            out.append(vec)
        return out


def pack(vec: Sequence[float]) -> bytes:
    return array("f", vec).tobytes()


def unpack(blob: bytes) -> list[float]:
    a = array("f")
    a.frombytes(blob)
    return a.tolist()


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def symbol_text(name: str, qualname: str, signature: str, docstring: str, comments: str = "") -> str:
    """The text that represents a symbol for embedding."""
    parts = [" ".join(split_identifier(name)), name, qualname, signature, docstring[:600], comments[:300]]
    return "\n".join(p for p in parts if p)
