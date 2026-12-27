"""Scorers turn a model response into a score in [0, 1] and a pass/fail verdict.

A scorer is selected by an item's ``scorer`` spec, e.g. ``{"type": "numeric", "tolerance":
0.01}``. All scorers share the signature ``fn(response, reference, spec, ctx) ->
ScoreResult`` and are registered in :data:`SCORERS`; :func:`register_scorer` adds more.
"""
from __future__ import annotations

import importlib
import json
import math
import re
import string
import sys
from dataclasses import dataclass
from typing import Any, Callable

from . import codeexec


@dataclass
class ScoreResult:
    score: float
    passed: bool
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"score": self.score, "passed": self.passed, "detail": self.detail}


@dataclass
class ScoreContext:
    allow_exec: bool = True
    exec_timeout: float = 10.0


ScorerFn = Callable[[str, Any, dict[str, Any], ScoreContext], ScoreResult]
SCORERS: dict[str, ScorerFn] = {}


def register_scorer(name: str) -> Callable[[ScorerFn], ScorerFn]:
    def deco(fn: ScorerFn) -> ScorerFn:
        SCORERS[name] = fn
        return fn
    return deco


def score(response: str, reference: Any, spec: dict[str, Any] | str | None,
          ctx: ScoreContext | None = None) -> ScoreResult:
    """Score *response* against *reference* using the scorer described by *spec*."""
    ctx = ctx or ScoreContext()
    if spec is None:
        spec = {"type": "normalized_exact"}
    if isinstance(spec, str):
        spec = {"type": spec}
    kind = spec.get("type", "normalized_exact")
    fn = SCORERS.get(kind)
    if fn is None:
        raise ValueError(f"unknown scorer type {kind!r}; known: {', '.join(sorted(SCORERS))}")
    try:
        result = fn(response or "", reference, spec, ctx)
    except Exception as exc:  # a scorer must never crash a run
        return ScoreResult(0.0, False, f"scorer error: {type(exc).__name__}: {exc}")
    result.score = max(0.0, min(1.0, float(result.score)))
    return result


def _binary(ok: bool, detail: str = "") -> ScoreResult:
    return ScoreResult(1.0 if ok else 0.0, bool(ok), detail)


# --------------------------------------------------------------------------- text helpers

_PUNCT = str.maketrans({c: " " for c in string.punctuation})


def normalize(text: str) -> str:
    """Lower-case, strip punctuation and collapse whitespace."""
    return " ".join(str(text).lower().translate(_PUNCT).split())


def strip_think(text: str) -> str:
    """Remove ``<think>...</think>`` reasoning blocks emitted by reasoning models."""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE).strip()


_NUM = re.compile(r"-?\$?\d[\d,]*(?:\.\d+)?(?:[eE][-+]?\d+)?|-?\.\d+")


def extract_numbers(text: str) -> list[float]:
    out = []
    for m in _NUM.findall(text):
        raw = m.replace("$", "").replace(",", "")
        try:
            v = float(raw)
            if math.isfinite(v):
                out.append(v)
        except ValueError:
            continue
    return out


def extract_answer_number(text: str) -> float | None:
    """Return the number a response commits to.

    Prefers an explicit ``answer: X`` / ``= X`` / ``\\boxed{X}`` marker, else the last number.
    """
    text = strip_think(text)
    for pat in (r"\\boxed\{([^}]*)\}", r"(?i)answer\s*(?:is|:)?\s*[:=]?\s*([^\n]*)", r"=\s*([^\n=]*)$"):
        for m in reversed(list(re.finditer(pat, text, flags=re.MULTILINE))):
            seg = m.group(1)
            if "=" in seg:
                rhs = extract_numbers(seg.rsplit("=", 1)[1])
                if rhs:
                    return rhs[0]
            nums = extract_numbers(seg)
            if nums:
                return nums[0]
    nums = extract_numbers(text)
    return nums[-1] if nums else None


def extract_json(text: str) -> Any:
    """Find and decode the first JSON object/array in *text*; raise ValueError if none."""
    text = strip_think(text).strip()
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        pass
    for m in re.finditer(r"```(?:json|JSON)?\s*\n?(.*?)```", text, re.DOTALL):
        try:
            return json.loads(m.group(1).strip())
        except json.JSONDecodeError:
            continue
    decoder = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch in "{[":
            try:
                obj, _ = decoder.raw_decode(text, i)
                return obj
            except json.JSONDecodeError:
                continue
    raise ValueError("no JSON found in response")


# --------------------------------------------------------------------------- schema-lite

_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,), "integer": (int,), "number": (int, float), "boolean": (bool,),
    "object": (dict,), "array": (list,), "null": (type(None),),
}


def _strict_eq(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_strict_eq(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_strict_eq(x, y) for x, y in zip(a, b))
    return a == b


def validate_schema(instance: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """Validate *instance* against a JSON-Schema subset; return a list of error strings.

    Supported keywords: type (str or list), enum, const, required, properties,
    additionalProperties (bool), items, minItems, maxItems, minLength, maxLength,
    pattern, minimum, maximum.
    """
    errors: list[str] = []
    stype = schema.get("type")
    if stype:
        types = stype if isinstance(stype, list) else [stype]
        ok = False
        for t in types:
            pytypes = _TYPES.get(t)
            if pytypes is None:
                continue
            if isinstance(instance, bool) and t in ("integer", "number"):
                continue
            if t == "integer" and isinstance(instance, float) and instance.is_integer():
                ok = True
            elif isinstance(instance, pytypes):
                ok = True
        if not ok:
            return [f"{path}: expected {'/'.join(types)}, got {type(instance).__name__}"]
    if "enum" in schema and not any(_strict_eq(instance, e) for e in schema["enum"]):
        errors.append(f"{path}: {instance!r} not in {schema['enum']}")
    if "const" in schema and not _strict_eq(instance, schema["const"]):
        errors.append(f"{path}: expected const {schema['const']!r}")
    if isinstance(instance, dict):
        for key in schema.get("required", []):
            if key not in instance:
                errors.append(f"{path}: missing required '{key}'")
        props = schema.get("properties", {})
        for key, sub in props.items():
            if key in instance:
                errors.extend(validate_schema(instance[key], sub, f"{path}.{key}"))
        if schema.get("additionalProperties") is False:
            for key in instance:
                if key not in props:
                    errors.append(f"{path}: unexpected property '{key}'")
    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append(f"{path}: fewer than {schema['minItems']} items")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            errors.append(f"{path}: more than {schema['maxItems']} items")
        if "items" in schema:
            for i, el in enumerate(instance):
                errors.extend(validate_schema(el, schema["items"], f"{path}[{i}]"))
    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errors.append(f"{path}: shorter than {schema['minLength']}")
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            errors.append(f"{path}: longer than {schema['maxLength']}")
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            errors.append(f"{path}: does not match /{schema['pattern']}/")
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errors.append(f"{path}: {instance} < minimum {schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            errors.append(f"{path}: {instance} > maximum {schema['maximum']}")
    return errors


def values_match(actual: Any, expected: Any, tol: float = 1e-6) -> bool:
    """Lenient equality: case/space-insensitive strings, numeric tolerance, recursive containers."""
    if isinstance(expected, bool) or isinstance(actual, bool):
        return actual is expected or (isinstance(actual, str) and normalize(actual) == str(expected).lower())
    if isinstance(expected, (int, float)):
        try:
            return math.isclose(float(actual), float(expected), rel_tol=1e-9, abs_tol=tol)
        except (TypeError, ValueError):
            return False
    if isinstance(expected, str):
        return isinstance(actual, (str, int, float)) and normalize(str(actual)) == normalize(expected)
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(k in actual and values_match(actual[k], v, tol) for k, v in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(
            values_match(a, e, tol) for a, e in zip(actual, expected))
    return actual == expected


# --------------------------------------------------------------------------- scorers


@register_scorer("exact")
def score_exact(response: str, reference: Any, spec: dict[str, Any], ctx: ScoreContext) -> ScoreResult:
    return _binary(strip_think(response).strip() == str(reference).strip())


@register_scorer("normalized_exact")
def score_normalized_exact(response: str, reference: Any, spec: dict[str, Any], ctx: ScoreContext) -> ScoreResult:
    resp = normalize(strip_think(response))
    ref = normalize(str(reference))
    choices = spec.get("choices")
    if choices:
        # Find which label the response commits to: exact match first, else earliest mention.
        norm_choices = {normalize(c): c for c in choices}
        if resp in norm_choices:
            picked = resp
        else:
            found = []
            for nc in norm_choices:
                if not nc:
                    continue
                m = re.search(rf"(?<![a-z0-9]){re.escape(nc)}(?![a-z0-9])", resp)
                if m:
                    found.append((m.start(), -len(nc), nc))
            picked = min(found)[2] if found else ""
        return _binary(picked == ref, f"picked={picked or '<none>'}")
    return _binary(resp == ref)


@register_scorer("regex")
def score_regex(response: str, reference: Any, spec: dict[str, Any], ctx: ScoreContext) -> ScoreResult:
    pattern = spec.get("pattern") or str(reference)
    spec_flags = spec.get("flags", "")
    flags = re.IGNORECASE if "i" in spec_flags else 0
    flags |= re.DOTALL if "s" in spec_flags else 0
    flags |= re.MULTILINE if "m" in spec_flags else 0
    m = re.search(pattern, strip_think(response), flags)
    if not m:
        return _binary(False, "no match")
    if spec.get("match_reference") and m.groups():
        return _binary(normalize(m.group(1)) == normalize(str(reference)), f"group={m.group(1)!r}")
    return _binary(True)


@register_scorer("numeric")
def score_numeric(response: str, reference: Any, spec: dict[str, Any], ctx: ScoreContext) -> ScoreResult:
    got = extract_answer_number(response)
    if got is None:
        return _binary(False, "no number in response")
    try:
        want = float(spec.get("answer", reference))
    except (TypeError, ValueError):
        parsed = extract_answer_number(str(reference))
        if parsed is None:
            raise ValueError(f"reference {reference!r} has no number") from None
        want = parsed
    tol = float(spec.get("tolerance", 1e-6))
    rel = float(spec.get("rel_tolerance", 0.0))
    ok = math.isclose(got, want, rel_tol=rel, abs_tol=tol)
    return _binary(ok, f"got={got:g} want={want:g}")


@register_scorer("json")
def score_json(response: str, reference: Any, spec: dict[str, Any], ctx: ScoreContext) -> ScoreResult:
    try:
        obj = extract_json(response)
    except ValueError as exc:
        return _binary(False, str(exc))
    schema = spec.get("schema")
    if schema:
        errs = validate_schema(obj, schema)
        if errs:
            return ScoreResult(0.0, False, "schema: " + "; ".join(errs[:3]))
    expected = spec.get("fields")
    if expected is None:
        expected = json.loads(reference) if isinstance(reference, str) and reference.strip()[:1] in "{[" else reference
    if expected is None:
        return _binary(True, "valid JSON")
    if spec.get("strict"):
        return _binary(_strict_eq(obj, expected), "strict equality")
    if isinstance(expected, dict) and isinstance(obj, dict):
        if not expected:
            return _binary(True)
        hits = [k for k, v in expected.items() if k in obj and values_match(obj[k], v)]
        frac = len(hits) / len(expected)
        missed = [k for k in expected if k not in hits]
        return ScoreResult(frac, frac >= 1.0, f"fields {len(hits)}/{len(expected)}" + (f" missed={missed}" if missed else ""))
    return _binary(values_match(obj, expected))


def _keywords(reference: Any, spec: dict[str, Any]) -> list[str]:
    kws = spec.get("keywords")
    if kws is None:
        kws = reference if isinstance(reference, list) else [reference]
    return [str(k) for k in kws]


def _contains(haystack: str, needle: str) -> bool:
    return normalize(needle) in normalize(haystack) if normalize(needle) else False


@register_scorer("contains_all")
def score_contains_all(response: str, reference: Any, spec: dict[str, Any], ctx: ScoreContext) -> ScoreResult:
    kws = spec.get("keywords")
    if kws is None:
        kws = spec.get("facts", [])
    kws = [str(k) for k in kws] or _keywords(reference, spec)
    hits = [k for k in kws if any(_contains(response, alt) for alt in str(k).split("|"))]
    frac = len(hits) / len(kws) if kws else 0.0
    threshold = float(spec.get("threshold", 1.0))
    max_words = spec.get("max_words")
    if max_words is not None and len(strip_think(response).split()) > int(max_words):
        return ScoreResult(frac * 0.5, False, f"recall {len(hits)}/{len(kws)} but longer than {max_words} words")
    return ScoreResult(frac, frac >= threshold, f"recall {len(hits)}/{len(kws)}")


@register_scorer("contains_any")
def score_contains_any(response: str, reference: Any, spec: dict[str, Any], ctx: ScoreContext) -> ScoreResult:
    kws = _keywords(reference, spec)
    hit = next((k for k in kws if _contains(response, k)), None)
    return _binary(hit is not None, f"hit={hit}")


# ----------------------------------------------------------------- instruction constraints

_BULLET = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s+\S")


def check_constraint(response: str, c: dict[str, Any]) -> tuple[bool, str]:
    """Check one format constraint. Returns (ok, description)."""
    kind = c["type"]
    val = c.get("value")
    text = strip_think(response).strip()
    words = text.split()
    letters = [ch for ch in text if ch.isalpha()]
    if kind == "word_count_max":
        return len(words) <= int(val), f"<= {val} words (got {len(words)})"
    if kind == "word_count_min":
        return len(words) >= int(val), f">= {val} words (got {len(words)})"
    if kind == "word_count_between":
        lo, hi = val
        return lo <= len(words) <= hi, f"{lo}-{hi} words (got {len(words)})"
    if kind == "bullet_count":
        n = sum(1 for ln in text.splitlines() if _BULLET.match(ln))
        return n == int(val), f"exactly {val} bullets (got {n})"
    if kind == "only_bullets":
        lines = [ln for ln in text.splitlines() if ln.strip()]
        return bool(lines) and all(_BULLET.match(ln) for ln in lines), "only bullet lines"
    if kind == "line_count":
        n = len([ln for ln in text.splitlines() if ln.strip()])
        return n == int(val), f"exactly {val} non-empty lines (got {n})"
    if kind == "uppercase":
        return bool(letters) and all(ch.isupper() for ch in letters), "all uppercase"
    if kind == "lowercase":
        return bool(letters) and all(ch.islower() for ch in letters), "all lowercase"
    if kind == "json_only":
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            return False, "response is a bare JSON document"
        keys = c.get("keys")
        if keys:
            return isinstance(obj, dict) and sorted(obj) == sorted(keys), f"JSON with keys {keys}"
        return True, "response is a bare JSON document"
    if kind == "ends_with":
        tail = re.sub(r"[\s.!?\"']+$", "", text).lower()
        target = str(val).lower()
        return text.lower().endswith(target) or tail.endswith(target), f"ends with {val!r}"
    if kind == "starts_with":
        return text.lower().startswith(str(val).lower()), f"starts with {val!r}"
    if kind == "includes":
        items = val if isinstance(val, list) else [val]
        return all(str(v).lower() in text.lower() for v in items), f"includes {items}"
    if kind == "excludes":
        items = val if isinstance(val, list) else [val]
        return all(str(v).lower() not in text.lower() for v in items), f"excludes {items}"
    if kind == "no_commas":
        return "," not in text, "no commas"
    if kind == "sentence_count":
        n = len([s for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()])
        return n == int(val), f"exactly {val} sentences (got {n})"
    if kind == "regex":
        return re.search(str(val), text) is not None, f"matches /{val}/"
    raise ValueError(f"unknown constraint type {kind!r}")


@register_scorer("constraints")
def score_constraints(response: str, reference: Any, spec: dict[str, Any], ctx: ScoreContext) -> ScoreResult:
    cons = spec.get("constraints", [])
    if not cons:
        return _binary(False, "no constraints given")
    results = [check_constraint(response, c) for c in cons]
    ok = sum(1 for r, _ in results if r)
    failed = [d for r, d in results if not r]
    return ScoreResult(ok / len(cons), ok == len(cons), "failed: " + "; ".join(failed) if failed else "all constraints met")


@register_scorer("code_exec")
def score_code_exec(response: str, reference: Any, spec: dict[str, Any], ctx: ScoreContext) -> ScoreResult:
    if not ctx.allow_exec:
        return ScoreResult(0.0, False, "execution disabled (--no-exec)")
    entry = spec.get("entry")
    code = codeexec.extract_code(strip_think(response), entry)
    if entry and not re.search(rf"\bdef\s+{re.escape(entry)}\s*\(", code):
        return ScoreResult(0.0, False, f"no definition of {entry}()")
    res = codeexec.run_tests(code, list(spec.get("tests", [])), timeout=float(spec.get("timeout", ctx.exec_timeout)))
    detail = f"tests {res.passed}/{res.total}"
    if res.error:
        detail += f" error={res.error}"
    elif res.failures:
        detail += f" first_failure={res.failures[0]}"
    return ScoreResult(res.pass_rate, res.total > 0 and res.passed == res.total, detail)


def load_callable(target: str, path: str | None = None) -> Callable[..., Any]:
    """Import ``module:function``; *path* is temporarily prepended to sys.path."""
    if ":" not in target:
        raise ValueError(f"custom scorer {target!r} must be module:function")
    mod_name, fn_name = target.split(":", 1)
    added = False
    if path and path not in sys.path:
        sys.path.insert(0, path)
        added = True
    try:
        module = importlib.import_module(mod_name)
    finally:
        if added:
            sys.path.remove(path)  # type: ignore[arg-type]
    fn = module
    for part in fn_name.split("."):
        fn = getattr(fn, part)
    return fn  # type: ignore[return-value]


@register_scorer("custom")
def score_custom(response: str, reference: Any, spec: dict[str, Any], ctx: ScoreContext) -> ScoreResult:
    fn = load_callable(spec["function"], spec.get("path"))
    out = fn(response, reference, spec)
    if isinstance(out, ScoreResult):
        return out
    if isinstance(out, bool):
        return _binary(out)
    if isinstance(out, (int, float)):
        return ScoreResult(float(out), float(out) >= float(spec.get("threshold", 1.0)))
    if isinstance(out, tuple) and len(out) >= 2:
        return ScoreResult(float(out[0]), bool(out[1]), str(out[2]) if len(out) > 2 else "")
    if isinstance(out, dict):
        return ScoreResult(float(out.get("score", 0.0)), bool(out.get("passed", False)), str(out.get("detail", "")))
    raise TypeError(f"custom scorer returned unsupported {type(out).__name__}")
