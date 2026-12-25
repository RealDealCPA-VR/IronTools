"""Call-site clustering and prompt template induction.

Prompts sent from the same place in a workflow share fixed text (the instructions) and
differ in a few places (the data). Aligning the token sequences of all prompts of a
call-site marks every token as fixed or varying; maximal varying runs become named
*slots*, and the template compiles to an anchored regex that extracts slot values from
any future prompt.
"""
from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass, field
from typing import Any

from .trace import LLMExample

TOKEN = re.compile(r"\d+(?:[.,]\d+)*|[A-Za-z]+|\s+|.", re.DOTALL)
MIN_LITERAL_BETWEEN_SLOTS = 4


def tokenize(text: str) -> list[str]:
    return TOKEN.findall(text)


@dataclass
class Template:
    parts: list[dict[str, str]]  # {"lit": text} | {"slot": name}
    regex: str

    @property
    def slots(self) -> list[str]:
        return [p["slot"] for p in self.parts if "slot" in p]

    @property
    def fixed_chars(self) -> int:
        return sum(len(p["lit"]) for p in self.parts if "lit" in p)

    def match(self, prompt: str) -> dict[str, str] | None:
        m = re.fullmatch(self.regex, prompt, re.DOTALL)
        return m.groupdict() if m else None

    def display(self, width: int = 0) -> str:
        text = "".join(p["lit"] if "lit" in p else "{" + p["slot"] + "}" for p in self.parts)
        text = text.replace("\n", "\\n")
        if width and len(text) > width:
            text = (text[: width - 3] + "...") if width > 3 else text[:width]
        return text

    def to_dict(self) -> dict[str, Any]:
        return {"parts": self.parts, "regex": self.regex, "display": self.display()}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Template":
        return cls(parts=d["parts"], regex=d["regex"])


def _slot_name(prev_literal: str, used: set[str], n: int) -> str:
    words = re.findall(r"[A-Za-z][A-Za-z0-9_]*", prev_literal)
    stop = {"the", "a", "an", "this", "these", "of", "to", "in", "for", "and", "is", "as", "with", "from", "on",
            "only", "json", "reply", "return", "answer", "below", "following", "text"}
    base = ""
    for w in reversed(words):
        if w.lower() not in stop and len(w) > 1:
            base = w.lower()
            break
    base = base or f"slot{n}"
    name, k = base, 2
    while name in used:
        name = f"{base}_{k}"
        k += 1
    used.add(name)
    return name


def build_regex(parts: list[dict[str, str]]) -> str:
    rx = []
    slots = [i for i, p in enumerate(parts) if "slot" in p]
    for i, p in enumerate(parts):
        if "lit" in p:
            rx.append(re.escape(p["lit"]))
        else:
            greedy = i == slots[-1] and i == len(parts) - 1
            rx.append(f"(?P<{p['slot']}>.*)" if greedy else f"(?P<{p['slot']}>.*?)")
    return "".join(rx)


def json_spans(text: str) -> list[tuple[int, int]]:
    """Character spans of top-level JSON objects/arrays embedded in ``text``."""
    dec = json.JSONDecoder()
    spans = []
    i = 0
    while i < len(text):
        if text[i] in "{[":
            try:
                _, end = dec.raw_decode(text, i)
            except ValueError:
                i += 1
                continue
            if end - i > 2:
                spans.append((i, end))
                i = end
                continue
        i += 1
    return spans


def induce(prompts: list[str]) -> Template:
    """Induce a template (fixed text + slots) shared by all ``prompts``."""
    if not prompts:
        raise ValueError("induce() requires at least one prompt")
    base = tokenize(prompts[0])
    fixed = [True] * len(base)
    gaps = [False] * (len(base) + 1)
    for other in prompts[1:]:
        sm = difflib.SequenceMatcher(None, base, tokenize(other), autojunk=False)
        for tag, i1, i2, _j1, _j2 in sm.get_opcodes():
            if tag == "equal":
                continue
            for k in range(i1, i2):
                fixed[k] = False
            if i1 == i2:
                gaps[i1] = True
    # an embedded JSON document that varies is one value, not many little slots
    offsets = [0]
    for tok in base:
        offsets.append(offsets[-1] + len(tok))
    text = "".join(base)
    for a, b in json_spans(text):
        inside = [k for k in range(len(base)) if offsets[k] >= a and offsets[k + 1] <= b]
        if inside and (any(not fixed[k] for k in inside) or any(gaps[k] for k in inside[1:])):
            for k in inside:
                fixed[k] = False
            for k in inside[1:]:
                gaps[k] = False
    # numbers next to a slot are data that happened to repeat (e.g. the year in "March 5, 2026")
    for i, tok in enumerate(base):
        if not (fixed[i] and tok[0].isdigit()):
            continue
        for direction in (-1, 1):
            j = i + direction
            between = []
            while 0 <= j < len(base) and fixed[j] and len(between) < 2 and not base[j].isalnum() \
                    and "\n" not in base[j] and len(base[j]) <= 2:
                between.append(j)
                j += direction
            touches_gap = gaps[i] if direction == -1 and not between else gaps[i + 1] if direction == 1 and not between else False
            if (0 <= j < len(base) and not fixed[j]) or touches_gap:
                for k in [i] + between:
                    fixed[k] = False
                break
    # absorb tiny literals squeezed between two varying regions (e.g. a lone space)
    changed = True
    while changed:
        changed = False
        i = 0
        while i < len(base):
            if fixed[i]:
                j = i
                while j < len(base) and fixed[j]:
                    j += 1
                left_var = (i > 0 and not fixed[i - 1]) or gaps[i]
                right_var = (j < len(base) and not fixed[j]) or gaps[j]
                if left_var and right_var and len("".join(base[i:j])) < MIN_LITERAL_BETWEEN_SLOTS:
                    for k in range(i, j):
                        fixed[k] = False
                    changed = True
                i = j
            else:
                i += 1
    parts: list[dict[str, str]] = []
    used: set[str] = set()
    n = 0

    def open_slot() -> None:
        nonlocal n
        if parts and "slot" in parts[-1]:
            return
        n += 1
        prev = parts[-1]["lit"] if parts and "lit" in parts[-1] else ""
        parts.append({"slot": _slot_name(prev, used, n)})

    for i in range(len(base) + 1):
        if gaps[i]:
            open_slot()
        if i == len(base):
            break
        if fixed[i]:
            if parts and "lit" in parts[-1]:
                parts[-1]["lit"] += base[i]
            else:
                parts.append({"lit": base[i]})
        else:
            open_slot()
    tmpl = Template(parts, build_regex(parts))
    return tmpl


def _common_prefix(a: str, b: str) -> int:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return i


def _mask_numbers(text: str) -> list[str]:
    return ["0" if t[0].isdigit() else t for t in tokenize(text)]


def similar(a: str, b: str) -> bool:
    """Heuristic: could two prompts come from the same call-site template?"""
    if a == b:
        return True
    p = _common_prefix(a, b)
    s = _common_prefix(a[::-1], b[::-1])
    ratio = difflib.SequenceMatcher(None, _mask_numbers(a), _mask_numbers(b), autojunk=False).ratio()
    if ratio >= 0.6:
        return True
    return (p >= 16 or s >= 16) and ratio >= 0.3


@dataclass
class CallSite:
    id: str
    name: str
    model: str
    template: Template
    examples: list[LLMExample] = field(default_factory=list)

    @property
    def runs(self) -> list[str]:
        return sorted({e.run_id for e in self.examples})


def _site_name(template: Template) -> str:
    lit = " ".join(p["lit"] for p in template.parts if "lit" in p)
    words = [w.lower() for w in re.findall(r"[A-Za-z]+", lit)]
    stop = {"the", "a", "an", "this", "these", "of", "to", "in", "for", "and", "is", "as", "with", "from", "on",
            "please", "you", "your", "reply", "only", "return", "following", "me", "it", "that", "are", "be"}
    keep = [w for w in words if w not in stop][:4]
    return "_".join(keep) or "call"


SHINGLE = 3


def shingles(prompt: str) -> set[tuple[str, ...]]:
    toks = [t for t in tokenize(prompt) if not t.isspace()]
    return {tuple(toks[i:i + SHINGLE]) for i in range(max(1, len(toks) - SHINGLE + 1))}


def signatures(examples: list[LLMExample]) -> tuple[list[set[tuple[str, ...]]], dict[tuple[str, ...], float]]:
    """Per prompt, the shingles that occur in prompts of at least two different runs.

    Instructions repeat across runs; data (a customer message quoted in several prompts
    of the same run) does not — so signatures separate call-sites that quote the same data.
    Weights are the share of runs a shingle occurs in: instructions weigh ~1, data that
    happens to repeat (a product code seen twice) weighs little.
    """
    sh = [shingles(e.prompt) for e in examples]
    runs: dict[tuple[str, ...], set[str]] = {}
    for e, s in zip(examples, sh):
        for g in s:
            runs.setdefault(g, set()).add(e.run_id)
    n_runs = len({e.run_id for e in examples})
    if n_runs < 2:
        return [set() for _ in examples], {}
    weights = {g: len(r) / n_runs for g, r in runs.items()}
    return [{g for g in s if len(runs[g]) >= 2} for s in sh], weights


def weighted_jaccard(a: set, b: set, w: dict) -> float:
    union = sum(w.get(g, 0.0) for g in a | b)
    return sum(w.get(g, 0.0) for g in a & b) / union if union else 0.0


def cluster(examples: list[LLMExample]) -> list[CallSite]:
    """Group examples into call-sites and induce each site's template."""
    sigs, weights = signatures(examples)
    groups: list[tuple[str, str | None, list[LLMExample], list[set]]] = []  # (model, site, members, [core])
    for ex, sig in zip(examples, sigs):
        best: tuple[float, int] | None = None
        for gi, (model, explicit, members, gsigs) in enumerate(groups):
            if model != ex.model:
                continue
            if explicit is not None or ex.call_site is not None:
                if explicit == ex.call_site:
                    best = (2.0, gi)
                    break
                continue
            core = gsigs[0]
            if sig and core:
                score = weighted_jaccard(sig, core, weights)
                ok = score >= 0.6
            else:
                score, ok = 0.5, not sig and not gsigs[0] and similar(members[0].prompt, ex.prompt)
            if ok and (best is None or score > best[0]):
                best = (score, gi)
        if best is None:
            groups.append((ex.model, ex.call_site, [ex], [set(sig)]))
        else:
            group = groups[best[1]]
            group[2].append(ex)
            if group[3][0] and sig:
                group[3][0] = (group[3][0] & sig) or group[3][0]  # the group's core: shingles all members share
    sites: list[CallSite] = []
    for model, explicit, members, _sigs in groups:
        tmpl = induce([m.prompt for m in members])
        ok = [m for m in members if tmpl.match(m.prompt) is not None]
        if len(ok) != len(members):  # pathological alignment: fall back to exact-prompt groups
            by_prompt: dict[str, list[LLMExample]] = {}
            for m in members:
                by_prompt.setdefault(m.prompt, []).append(m)
            for prompt, ms in by_prompt.items():
                t = induce([prompt])
                sites.append(CallSite("", explicit or "", model, t, ms))
            continue
        sites.append(CallSite("", explicit or "", model, tmpl, members))
    used: set[str] = set()
    for i, site in enumerate(sites, start=1):
        site.id = f"cs{i}"
        base = site.name or _site_name(site.template)
        name, k = base, 2
        while name in used:
            name = f"{base}_{k}"
            k += 1
        used.add(name)
        site.name = name
        for ex in site.examples:
            ex.slots = site.template.match(ex.prompt) or {}
    return sites
