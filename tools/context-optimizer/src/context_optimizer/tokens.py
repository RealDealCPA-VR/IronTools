"""Token estimation: a deterministic heuristic, or tiktoken when it is installed."""
from __future__ import annotations

import math
import re
from typing import Protocol, runtime_checkable

_PIECES = re.compile(r"[A-Za-z]+|\d+|\s+|[^\sA-Za-z\d]")


@runtime_checkable
class TokenEstimator(Protocol):
    name: str

    def count(self, text: str) -> int:
        ...


class HeuristicEstimator:
    """Approximates BPE tokenizers (cl100k-like) without dependencies.

    Words cost ~1 token per 4 characters (min 1), digits ~1 per 3, each punctuation mark 1,
    runs of whitespace ~1 per 4 characters beyond a single space (indentation is cheap but not
    free). Tends to land within ~10-15% of real tokenizers on code and prose.
    """

    name = "heuristic"

    def __init__(self, chars_per_token: float = 4.0):
        if not math.isfinite(chars_per_token) or chars_per_token <= 0:
            raise ValueError("chars_per_token must be a positive finite number")
        self.cpt = chars_per_token

    def count(self, text: str) -> int:
        if not text:
            return 0
        n = 0.0
        for m in _PIECES.finditer(text):
            p = m.group(0)
            c = p[0]
            if c.isalpha():
                n += max(1.0, len(p) / self.cpt)
            elif c.isdigit():
                n += max(1.0, len(p) / 3.0)
            elif c.isspace():
                if "\n" in p:
                    n += p.count("\n") * 0.5 + max(0, len(p) - p.count("\n") - 1) / 4.0
                elif len(p) > 1:
                    n += (len(p) - 1) / 4.0
            else:
                n += 1.0
        return max(1, int(round(n)))


class CharEstimator:
    """The crude classic: ``ceil(len(text) / chars_per_token)``."""

    def __init__(self, chars_per_token: float = 4.0):
        if not math.isfinite(chars_per_token) or chars_per_token <= 0:
            raise ValueError("chars_per_token must be a positive finite number")
        self.cpt = chars_per_token
        self.name = f"chars/{chars_per_token:g}"

    def count(self, text: str) -> int:
        return math.ceil(len(text) / self.cpt) if text else 0


class TiktokenEstimator:
    """Exact counts with ``tiktoken`` (optional dependency, imported lazily)."""

    def __init__(self, encoding: str = "cl100k_base"):
        try:
            import tiktoken  # noqa: PLC0415 - optional
        except ImportError as exc:
            raise ImportError(
                "tiktoken is not installed; install it with `pip install tiktoken` "
                "or use --estimator heuristic"
            ) from exc

        self._enc = tiktoken.get_encoding(encoding)
        self.name = f"tiktoken:{encoding}"

    def count(self, text: str) -> int:
        return len(self._enc.encode(text, disallowed_special=()))


def get_estimator(name: str = "auto") -> TokenEstimator:
    """``heuristic``, ``chars``, ``tiktoken`` or ``auto`` (tiktoken if importable, else heuristic)."""
    if name in ("heuristic", "default"):
        return HeuristicEstimator()
    if name == "chars":
        return CharEstimator(4.0)
    if name.startswith("chars:"):
        _, _, n = name.partition(":")
        if not n.strip():
            raise ValueError(f"missing chars-per-token value in {name!r}")
        return CharEstimator(float(n))
    if name == "tiktoken":
        return TiktokenEstimator()
    if name.startswith("tiktoken:"):
        _, _, enc = name.partition(":")
        if not enc.strip():
            raise ValueError(f"missing tiktoken encoding in {name!r}")
        return TiktokenEstimator(enc.strip())
    if name == "auto":
        try:
            return TiktokenEstimator()
        except Exception:  # ImportError, or the encoding cannot be loaded offline
            return HeuristicEstimator()
    raise ValueError(f"unknown token estimator {name!r} (heuristic, chars[:N], tiktoken[:ENC], auto)")


class CachedEstimator:
    """Memoises counts (texts are re-counted many times during selection)."""

    def __init__(self, inner: TokenEstimator):
        self.inner = inner
        self.name = inner.name
        self._cache: dict[str, int] = {}

    def count(self, text: str) -> int:
        v = self._cache.get(text)
        if v is None:
            v = self._cache[text] = self.inner.count(text)
        return v
