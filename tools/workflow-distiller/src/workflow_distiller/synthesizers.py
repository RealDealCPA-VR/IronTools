"""Synthesizers: propose deterministic replacements for one call-site's LLM calls.

Every synthesizer looks at the observed ``(prompt, slots) -> response`` examples of a
call-site and proposes :class:`Candidate` specs that :func:`runtime.apply` can execute.
Proposals are cheap; :mod:`evaluate` measures each one against *all* examples.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from . import runtime as rt

ExampleT = tuple[str, dict[str, str], str]  # (prompt, slots, response)


@dataclass
class Candidate:
    kind: str
    spec: dict[str, Any]
    description: str
    complexity: float = 1.0
    prior: float = 1.0  # how well this kind of rule generalises beyond the examples
    loo: float | None = None  # leave-one-out accuracy, for learned tables
    baseline: float | None = None  # leave-one-out accuracy of always answering the majority label
    # filled by evaluation
    accuracy: float = 0.0
    correct: int = 0
    abstained: int = 0
    confidence: float = 0.0
    failures: list[dict[str, Any]] = field(default_factory=list)

    def run(self, prompt: str, slots: dict[str, str]) -> str | None:
        return rt.apply(self.spec, prompt, slots)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "description": self.description,
            "spec": self.spec,
            "accuracy": round(self.accuracy, 4),
            "correct": self.correct,
            "abstained": self.abstained,
            "confidence": round(self.confidence, 4),
            "loo": None if self.loo is None else round(self.loo, 4),
            "baseline": None if self.baseline is None else round(self.baseline, 4),
            "complexity": self.complexity,
            "failures": self.failures,
        }


@dataclass
class SiteData:
    examples: list[ExampleT]
    slot_names: list[str]
    mode: str = "strip"  # response normalisation (see runtime.normalize)

    @property
    def n(self) -> int:
        return len(self.examples)

    @property
    def responses(self) -> list[str]:
        return [rt.normalize(r, self.mode) or "" for _, _, r in self.examples]

    def texts(self, source: dict[str, Any]) -> list[str] | None:
        out = []
        for prompt, slots, _ in self.examples:
            t = rt.select(source, prompt, slots)
            if t is None:
                return None
            out.append(t)
        return out


def describe_source(source: dict[str, Any]) -> str:
    k = source["kind"]
    if k == "slot":
        return f"{{{source['name']}}}"
    if k == "slots":
        return "all slots"
    if k == "after":
        return f"text after {source['marker']!r}"
    if k == "quoted":
        return f"quoted string #{source['index']}"
    if k == "last_line":
        return "last line"
    return "prompt"


def selectors(site: SiteData) -> list[dict[str, Any]]:
    """Text sources defined for every example, most specific first."""
    out: list[dict[str, Any]] = [{"kind": "slot", "name": n} for n in site.slot_names]
    if len(site.slot_names) > 1:
        out.append({"kind": "slots", "names": list(site.slot_names), "sep": "\n"})
    prompts = [p for p, _, _ in site.examples]
    for marker in (":\n", ": ", ":"):
        if all(marker in p for p in prompts):
            out.append({"kind": "after", "marker": marker})
            break
    if all(rt.select({"kind": "quoted", "index": 0}, p, {}) is not None for p in prompts):
        out.append({"kind": "quoted", "index": 0})
        out.append({"kind": "quoted", "index": -1})
    if any("\n" in p.strip() for p in prompts):
        out.append({"kind": "last_line"})
    out.append({"kind": "prompt"})
    usable = []
    for s in out:
        texts = site.texts(s)
        if texts is not None and all(t.strip() for t in texts):
            usable.append(s)
    return usable


# ----------------------------------------------------------------- helpers
def common_suffix(strings: list[str], cap: int = 40) -> str:
    if not strings:
        return ""
    out = ""
    for i in range(1, min(len(s) for s in strings) + 1):
        ch = strings[0][-i]
        if all(s[-i] == ch for s in strings):
            out = ch + out
            if len(out) >= cap:
                break
        else:
            break
    return out


def common_prefix(strings: list[str], cap: int = 40) -> str:
    if not strings:
        return ""
    out = ""
    for i in range(min(len(s) for s in strings)):
        ch = strings[0][i]
        if all(s[i] == ch for s in strings):
            out += ch
            if len(out) >= cap:
                break
        else:
            break
    return out


def shape(text: str) -> str:
    """Regex describing the character-class shape of a value, e.g. ``ORD-12345`` → ``[A-Z]+-\\d+``."""
    out = []
    for m in re.finditer(r"[A-Z]+|[a-z]+|[A-Za-z]+|\d+|\s+|.", text):
        tok = m.group(0)
        if tok.isdigit():
            piece = r"\d+"
        elif tok.isalpha():
            piece = "[A-Z]+" if tok.isupper() else "[a-z]+" if tok.islower() else "[A-Za-z]+"
        elif tok.isspace():
            piece = r"\s+"
        else:
            piece = re.escape(tok)
        if not out or out[-1] != piece:
            out.append(piece)
    return "".join(out)


JSON_STYLES: list[dict[str, Any]] = [
    {"indent": None, "separators": [",", ":"]},
    {"indent": None, "separators": [", ", ": "]},
    {"indent": 2},
    {"indent": 4},
]


def detect_style(value: Any, text: str) -> dict[str, Any] | None:
    text = text.strip()
    for ensure_ascii in (False, True):
        for base in JSON_STYLES:
            for sort_keys in (False, True):
                style = dict(base, sort_keys=sort_keys)
                if ensure_ascii:
                    style["ensure_ascii"] = True
                if rt.dump_json(value, style) == text:
                    return style
    return None


def _detect_common_style(values: list[Any], texts: list[str]) -> dict[str, Any]:
    stripped = [t.strip() for t in texts]
    for ensure_ascii in (False, True):
        for base in JSON_STYLES:
            for sort_keys in (False, True):
                style = dict(base, sort_keys=sort_keys)
                if ensure_ascii:
                    style["ensure_ascii"] = True
                if all(rt.dump_json(v, style) == t for v, t in zip(values, stripped)):
                    return style
    return detect_style(values[0], stripped[0]) or {} if values else {}


def _json_eq(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_json_eq(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_json_eq(a[k], b[k]) for k in a)
    return a == b


def _safe_get_eq(doc: Any, path: tuple[Any, ...], target: Any) -> bool:
    try:
        return _json_eq(rt.get_path(doc, list(path)), target)
    except (KeyError, TypeError, IndexError):
        return False


def leaf_paths(value: Any, path: tuple[Any, ...] = (), depth: int = 0) -> Iterable[tuple[tuple[Any, ...], Any]]:
    yield path, value
    if depth >= 5:
        return
    if isinstance(value, dict):
        for k, v in value.items():
            yield from leaf_paths(v, path + (k,), depth + 1)
    elif isinstance(value, list):
        for i, v in enumerate(value[:50]):
            yield from leaf_paths(v, path + (i,), depth + 1)


def hits(site: SiteData, spec: dict[str, Any]) -> int:
    n = 0
    for (prompt, slots, _), resp in zip(site.examples, site.responses):
        out = rt.apply(spec, prompt, slots)
        n += out is not None and rt.normalize(out, site.mode) == resp
    return n


class Best:
    """Collects candidates that reproduce every example, remembering the best partial one."""

    def __init__(self, site: SiteData) -> None:
        self.site = site
        self.full: list[Candidate] = []
        self.partial: tuple[int, Candidate] | None = None

    def offer(self, cand: Candidate) -> bool:
        h = hits(self.site, cand.spec)
        if h == self.site.n:
            self.full.append(cand)
            return True
        if h * 2 >= self.site.n and h > 0 and (self.partial is None or h > self.partial[0]):
            self.partial = (h, cand)
        return False

    def result(self, limit: int = 3) -> list[Candidate]:
        if self.full:
            return self.full[:limit]
        return [self.partial[1]] if self.partial else []


# -------------------------------------------------------------- synthesizers
def synth_constant(site: SiteData) -> list[Candidate]:
    resp = site.responses
    if len(set(resp)) != 1:
        return []
    prior = 1.0 if site.n >= 3 else 0.8
    return [Candidate("constant", {"kind": "constant", "value": resp[0]}, f"always returns {resp[0]!r}",
                      complexity=0.5, prior=prior)]


def synth_lookup(site: SiteData) -> list[Candidate]:
    if len(set(site.responses)) == 1:
        return []  # the constant synthesizer covers this
    out = []
    sources = [{"kind": "slot", "name": n} for n in site.slot_names] + [{"kind": "prompt"}]
    for src in sources:
        keys = site.texts(src)
        if keys is None:
            continue
        keys = [k.strip() for k in keys]
        table: dict[str, str] = {}
        consistent = True
        for k, r in zip(keys, site.responses):
            if table.setdefault(k, r) != r:
                consistent = False
                break
        if not consistent:
            continue
        counts = Counter(keys)
        loo = sum(1 for k in keys if counts[k] > 1) / site.n
        if loo == 0:
            continue  # every key seen once: pure memorisation, never generalises
        out.append(Candidate("lookup", {"kind": "lookup", "source": src, "table": dict(sorted(table.items()))},
                             f"lookup table on {describe_source(src)} ({len(table)} keys)",
                             complexity=1.5 + len(table) / 50, loo=loo))
    return out


_NUM_RESPONSE = re.compile(r"(?P<pre>[^\d\-]*?)(?P<num>-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)(?P<suf>\D*)")
ONE_ARG = ["value", "sum", "mean", "min", "max", "count", "product"]
TWO_ARG = ["diff", "rdiff", "ratio", "percent_of", "share", "pct_change"]


def number_format(responses: list[str]) -> tuple[dict[str, Any], list[float]] | None:
    pres, sufs, decs, values, grouping = set(), set(), set(), [], False
    for r in responses:
        m = _NUM_RESPONSE.fullmatch(r)
        if not m:
            return None
        pres.add(m.group("pre"))
        sufs.add(m.group("suf"))
        num = m.group("num")
        grouping = grouping or "," in num
        decs.add(len(num.split(".")[1]) if "." in num else 0)
        values.append(float(num.replace(",", "")))
    if len(pres) != 1 or len(sufs) != 1:
        return None
    fmt: dict[str, Any] = {"decimals": decs.pop() if len(decs) == 1 else None, "grouping": grouping,
                           "prefix": pres.pop(), "suffix": sufs.pop()}
    if fmt["decimals"] == 0 and all(float(v).is_integer() for v in values):
        fmt["decimals"] = None  # plain integers
    return fmt, values


def synth_arithmetic(site: SiteData) -> list[Candidate]:
    parsed = number_format(site.responses)
    if parsed is None:
        return []
    fmt, _ = parsed
    fmts = [fmt]
    if fmt["decimals"] is None and all("." not in r for r in site.responses):
        fmts.append(dict(fmt, decimals=0))  # rounded-to-integer outputs (e.g. 12.6% -> 13%)
    best = Best(site)
    for cur_fmt in fmts:
        for src in selectors(site):
            texts = site.texts(src)
            if texts is None:
                continue
            nums = [rt.numbers(t) for t in texts]
            if not all(nums):
                continue
            for op in ONE_ARG + TWO_ARG:
                spec = {"kind": "arithmetic", "op": op, "source": src, "fmt": cur_fmt}
                best.offer(Candidate("arithmetic", spec, f"{op} of numbers in {describe_source(src)}",
                                     complexity=1.0 + (0.5 if op in TWO_ARG else 0) + (0.3 if src["kind"] == "prompt" else 0)))
            if best.full:
                break
            k = min(len(x) for x in nums)
            if 2 <= k <= 8:  # explicit operand positions
                for op in TWO_ARG + ["sum", "product", "value"]:
                    if op == "value":
                        pairs = [(i,) for i in range(k)]
                    elif op in ("sum", "product"):
                        pairs = [(i, j) for i in range(k) for j in range(i + 1, k)]
                    else:
                        pairs = [(i, j) for i in range(k) for j in range(k) if i != j]
                    for idx in pairs:
                        spec = {"kind": "arithmetic", "op": op, "source": src, "fmt": cur_fmt, "indices": list(idx)}
                        if best.offer(Candidate("arithmetic", spec,
                                                f"{op} of numbers #{', #'.join(str(i) for i in idx)} in {describe_source(src)}",
                                                complexity=2.5)):
                            break
                if best.full:
                    break
        if best.full:
            break
    return best.result()


VALUE_CLASSES = [None, r"-?\d+(?:[.,]\d+)*", r"[A-Za-z0-9_\-./@]+", r"\S+", r"[^\n]+?", r".+?"]


def synth_extract(site: SiteData) -> list[Candidate]:
    resp = site.responses
    if any(not r for r in resp) or len(set(resp)) == 1:
        return []  # empty or constant responses: nothing to extract
    best = Best(site)
    for src in selectors(site):
        texts = site.texts(src)
        if texts is None:
            continue
        present = [(t, r) for t, r in zip(texts, resp) if r in t]
        if len(present) * 2 < len(texts) or not present:
            continue
        if all(t.strip() == r for t, r in zip(texts, resp)):
            continue  # identity: handled by the transform synthesizer
        pos = [t.find(r) for t, r in present]
        lefts = [t[:p] for (t, _), p in zip(present, pos)]
        rights = [t[p + len(r):] for (t, r), p in zip(present, pos)]
        left, right = common_suffix(lefts, 40), common_prefix(rights, 40)
        shapes = {shape(r) for _, r in present}
        classes = [shapes.pop() if len(shapes) == 1 else None] + VALUE_CLASSES[1:]
        left_opts = list(dict.fromkeys([""] + [left[-k:] for k in (3, 6, 12, 24) if len(left) >= k] + [left]))
        right_opts = list(dict.fromkeys([""] + [right[:k] for k in (1, 4, 12) if len(right) >= k] + [right]))
        for ci, vc in enumerate(classes):
            if vc is None:
                continue
            for L in left_opts:
                for R in right_opts:
                    if vc.endswith("?") and not R:
                        continue  # a lazy class needs a right anchor
                    pattern = re.escape(L) + "(" + vc + ")" + re.escape(R)
                    spec = {"kind": "extract", "source": src, "pattern": pattern}
                    if best.offer(Candidate("extract", spec, f"regex {pattern!r} on {describe_source(src)}",
                                            complexity=1.0 + ci * 0.3 + (len(L) + len(R)) / 40, prior=0.95)):
                        break
                else:
                    continue
                break
            if len(best.full) >= 2:
                break
        if best.full:
            break
    return best.result(2)


def synth_json(site: SiteData) -> list[Candidate]:
    best = Best(site)
    for src in selectors(site):
        texts = site.texts(src)
        if texts is None:
            continue
        docs = [rt.find_json(t) for t in texts]
        if any(d is None for d in docs):
            continue
        parsed: list[Any] = []
        for r in site.responses:
            try:
                parsed.append(json.loads(r))
            except ValueError:
                parsed.append(None)
        specs: list[tuple[dict[str, Any], str, float]] = []
        if all(isinstance(p, dict) for p in parsed):
            style = _detect_common_style(parsed, site.responses)
            if all(_json_eq(p, d) for p, d in zip(parsed, docs)):
                exact = _detect_common_style(docs, site.responses)
                specs.append(({"kind": "json", "op": "reformat", "source": src, "style": exact, "path": []},
                              "re-serialise the JSON" + (" with sorted keys" if exact.get("sort_keys") else ""), 1.0))
            fields = []
            for key, val in parsed[0].items():
                candidates_pth = [pth for pth, v in leaf_paths(docs[0]) if pth and _json_eq(v, val)]
                chosen = next((pth for pth in candidates_pth
                               if all(key in p and _safe_get_eq(d, pth, p[key]) for d, p in zip(docs, parsed))),
                              candidates_pth[0] if candidates_pth else None)
                if chosen is None:
                    fields = []
                    break
                fields.append([key, list(chosen)])
            if fields:
                specs.append(({"kind": "json", "op": "project", "source": src, "style": style, "fields": fields},
                              "project fields " + ", ".join(f"{k}<-{'.'.join(map(str, p))}" for k, p in fields), 1.2))
        elif all(isinstance(p, list) for p in parsed):
            style = _detect_common_style(parsed, site.responses)
            wi = next((i for i, p in enumerate(parsed) if p), 0)
            for pth, v in leaf_paths(docs[wi]):
                if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
                    for key in v[0]:
                        if all(key in x for x in v) and _json_eq([x[key] for x in v], parsed[wi]):
                            specs.append(({"kind": "json", "op": "pluck", "source": src, "style": style,
                                           "path": list(pth), "key": key}, f"pluck {key!r} from each item", 1.3))
                if isinstance(v, list) and _json_eq(v, parsed[wi]):
                    specs.append(({"kind": "json", "op": "get", "source": src, "style": style, "path": list(pth)},
                                  f"get {'.'.join(map(str, pth)) or 'root'}", 1.1))
        else:
            r0 = site.responses[0]
            for pth, v in leaf_paths(docs[0]):
                if pth and not isinstance(v, (dict, list)) and rt.normalize(rt.scalar_text(v), site.mode) == r0:
                    specs.append(({"kind": "json", "op": "get", "source": src, "style": {}, "path": list(pth)},
                                  f"get field {'.'.join(map(str, pth))}", 1.0))
        for spec, desc, cx in specs:
            best.offer(Candidate("json", spec, desc, complexity=cx))
        if best.full:
            break
    return best.result(4)


def learn_decision_list(texts: list[str], labels: list[str]) -> tuple[list[list[str]], str]:
    if not labels:
        return [], ""
    sets = [rt.words(t) for t in texts]
    remaining = list(range(len(texts)))
    rules: list[list[str]] = []
    majority = Counter(labels).most_common(1)[0][0]
    default = majority
    while remaining:
        rem_labels = {labels[i] for i in remaining}
        if len(rem_labels) == 1:
            default = rem_labels.pop()
            break
        best: tuple[int, int, str, str] | None = None
        vocab = sorted(set().union(*(sets[i] for i in remaining)))
        for w in vocab:
            if len(w) < 3:
                continue
            covered = [i for i in remaining if w in sets[i]]
            lbls = {labels[i] for i in covered}
            if len(lbls) != 1:
                continue
            key = (len(covered), len(w), w, lbls.pop())
            if best is None or key[:2] > best[:2]:
                best = key
        if best is None:
            default = Counter(labels[i] for i in remaining).most_common(1)[0][0]
            break
        _, _, word, label = best
        rules.append([word, label])
        remaining = [i for i in remaining if word not in sets[i]]
    return rules, default


def synth_classify(site: SiteData) -> list[Candidate]:
    labels = site.responses
    distinct = set(labels)
    if not (2 <= len(distinct) <= 12) or len(distinct) >= site.n or any(len(lb) > 40 for lb in labels):
        return []
    out = []
    srcs = [s for s in selectors(site) if s["kind"] in ("slot", "slots")] or [{"kind": "prompt"}]
    for src in srcs:
        texts = site.texts(src)
        if texts is None:
            continue
        rules, default = learn_decision_list(texts, labels)
        hits = 0
        for i in range(site.n):
            r_i, d_i = learn_decision_list(texts[:i] + texts[i + 1:], labels[:i] + labels[i + 1:])
            pred = rt.classify("", {"t": texts[i]}, source={"kind": "slot", "name": "t"}, rules=r_i, default=d_i)
            hits += pred == labels[i]
        spec = {"kind": "classify", "source": src, "rules": rules, "default": default}
        counts = Counter(labels)
        baseline = sum(1 for lb in labels if counts[lb] - 1 >= max((c for k, c in counts.items() if k != lb),
                                                                   default=0)) / site.n
        out.append(Candidate("classify", spec,
                             f"keyword rules on {describe_source(src)}: "
                             + "; ".join(f"{w}->{lb}" for w, lb in rules[:6]) + f"; else {default}",
                             complexity=1.5 + len(rules) / 10, loo=hits / site.n, baseline=baseline))
    out.sort(key=lambda c: (-(c.loo or 0), c.complexity))
    return out[:2]


CASE_OPS = ["identity", "upper", "lower", "title", "capitalize", "snake", "kebab", "camel", "pascal", "strip_punct"]


def synth_fill(site: SiteData) -> list[Candidate]:
    if not site.slot_names:
        return []
    best = Best(site)
    seen: set[str] = set()
    order = sorted(range(site.n),
                   key=lambda i: (-sum(1 for n in site.slot_names if len((site.examples[i][1].get(n) or "").strip()) >= 2), i))
    sample_idxs = order[: min(3, site.n)]
    for min_len in (2, 1):
        for idx in sample_idxs:
            prompt, slots, _ = site.examples[idx]
            resp = site.responses[idx]
            occ: list[tuple[int, int, str, str]] = []
            for name in site.slot_names:
                val = (slots.get(name) or "").strip()
                if len(val) < min_len:
                    continue
                for op in ("identity", "upper", "lower", "title"):
                    piece = rt.case(val, op)
                    start = resp.find(piece)
                    while start >= 0:
                        occ.append((start, start + len(piece), name, op))
                        start = resp.find(piece, start + 1)
            if not occ:
                continue
            occ.sort(key=lambda t: (-(t[1] - t[0]), ["identity", "upper", "lower", "title"].index(t[3]), t[0]))
            taken = [False] * len(resp)
            chosen = []
            for s, e, name, op in occ:
                if any(taken[s:e]):
                    continue
                for i in range(s, e):
                    taken[i] = True
                chosen.append((s, e, name, op))
            chosen.sort()
            parts: list[dict[str, Any]] = []
            pos = 0
            for s, e, name, op in chosen:
                if s > pos:
                    parts.append({"lit": resp[pos:s]})
                parts.append({"slot": name, "op": op} if op != "identity" else {"slot": name})
                pos = e
            if pos < len(resp):
                parts.append({"lit": resp[pos:]})
            if all("lit" not in p for p in parts) and len(parts) == 1:
                continue  # identity of a slot: the transform synthesizer covers it
            spec = {"kind": "fill", "parts": parts}
            key = json.dumps(spec, sort_keys=True)
            if key in seen:
                continue
            seen.add(key)
            disp = "".join(p["lit"] if "lit" in p else "{" + p["slot"] + ("|" + p["op"] if "op" in p else "") + "}"
                           for p in parts)
            if best.offer(Candidate("fill", spec, f"template {disp!r}", complexity=1.2, prior=0.9)):
                return best.result(1)
        if best.full:
            break
    return best.result(1)


DATE_OUT = rt.DATE_FORMATS + ["%B %-d, %Y", "%-d %B %Y", "%b %-d, %Y", "%-d %b %Y", "%m/%d/%y", "%d/%m/%y",
                              "%Y.%m.%d", "%-m/%-d/%Y", "%-d/%-m/%Y"]


def synth_transform(site: SiteData) -> list[Candidate]:
    best = Best(site)
    for src in selectors(site):
        texts = site.texts(src)
        if texts is None:
            continue
        for op in CASE_OPS:
            spec = {"kind": "transform", "source": src, "op": op}
            if best.offer(Candidate("transform", spec, f"{op} of {describe_source(src)}",
                                    complexity=0.8 + (0.3 if src["kind"] not in ("slot", "slots") else 0))):
                break
        for in_fmt in rt.DATE_FORMATS:
            if not all(rt.parse_date(t, in_fmt) for t in texts):
                continue
            for out_fmt in DATE_OUT:
                spec = {"kind": "date", "source": src, "in_format": in_fmt, "out_format": out_fmt}
                if best.offer(Candidate("date", spec, f"date {in_fmt!r} -> {out_fmt!r} from {describe_source(src)}",
                                        complexity=1.0)):
                    break
            if any(c.kind == "date" for c in best.full):
                break
        if best.full:
            break
    return best.result(2)


LIST_SEPS = ["\n", ", ", ",", "; ", ";", " | ", " "]


def _list_format(text: str) -> dict[str, Any] | None:
    t = text.strip()
    if t.startswith("["):
        try:
            v = json.loads(t)
        except ValueError:
            return None
        if isinstance(v, list):
            style = detect_style(v, t) or {}
            return {"type": "json", "style": style, "numbers": any(not isinstance(x, str) for x in v)}
        return None
    for sep in LIST_SEPS:
        if sep in t:
            return {"type": "split", "sep": sep}
    return None


def _unify_list_formats(fmts: list[dict[str, Any] | None], texts: list[str], *, for_output: bool) -> dict[str, Any] | None:
    non_null = [f for f in fmts if f is not None]
    if not non_null:
        return None
    types = {f["type"] for f in non_null}
    if types == {"json"}:
        if any(f is None for f in fmts):
            return None
        parsed = [json.loads(t.strip()) for t in texts]
        style = _detect_common_style(parsed, texts) if for_output else non_null[0].get("style", {})
        return {"type": "json", "style": style, "numbers": any(f.get("numbers") for f in non_null)}
    if types == {"split"}:
        seps = {f["sep"] for f in non_null}
        if len(seps) == 1:
            sep = seps.pop()
            return {"type": "join" if for_output else "split", "sep": sep}
        if not for_output:
            return {"type": "split", "sep": ","}
    return None


def synth_sort(site: SiteData) -> list[Candidate]:
    out_fmts = [_list_format(r) for r in site.responses]
    out_fmt = _unify_list_formats(out_fmts, site.responses, for_output=True)
    if out_fmt is None:
        return []
    best = Best(site)
    for src in selectors(site):
        texts = site.texts(src)
        if texts is None:
            continue
        in_fmts = [_list_format(t) for t in texts]
        in_fmt = _unify_list_formats(in_fmts, texts, for_output=False)
        if in_fmt is None:
            continue
        for dedupe in (False, True):
            for order in (None, "asc", "desc", "reverse"):
                if not dedupe and order is None:
                    continue
                for key in ("text", "casefold", "number"):
                    if order not in ("asc", "desc") and key != "text" and not (dedupe and key == "casefold"):
                        continue
                    spec = {"kind": "sort", "source": src, "in_format": in_fmt, "out_format": out_fmt,
                            "dedupe": dedupe, "order": order, "key": key}
                    what = " + ".join(x for x in [("dedupe" if dedupe else ""), (f"sort {order}" if order else ""),
                                                  (f"by {key}" if key != "text" else "")] if x)
                    if best.offer(Candidate("sort", spec, f"{what} of list in {describe_source(src)}",
                                            complexity=1.0 + (0.2 if dedupe else 0))):
                        return best.result(1)
    return best.result(1)


SYNTHESIZERS: dict[str, Callable[[SiteData], list[Candidate]]] = {
    "constant": synth_constant,
    "arithmetic": synth_arithmetic,
    "json": synth_json,
    "extract": synth_extract,
    "transform": synth_transform,
    "fill": synth_fill,
    "sort": synth_sort,
    "classify": synth_classify,
    "lookup": synth_lookup,
}


def propose(site: SiteData, enabled: Iterable[str] | None = None) -> list[Candidate]:
    names = list(enabled) if enabled is not None else list(SYNTHESIZERS)
    out: list[Candidate] = []
    for name in names:
        fn = SYNTHESIZERS.get(name)
        if fn is None:
            continue
        try:
            out.extend(fn(site))
        except Exception:  # noqa: BLE001 - a broken synthesizer must not stop analysis
            continue
    return out
