"""Claim cross-checking: compare what an agent *said* with what the evidence shows."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .checks import Judge, load_trace
from .engine import ACHIEVED, INCONCLUSIVE, NOT_ACHIEVED, PARTIAL, VerificationResult, verify
from .nl import compile_objective
from .spec import Objective

SUCCESS_PATTERNS = [
    r"\b(?:done|completed?|finished|succeeded|successful(?:ly)?|accomplished|resolved|fixed|ready|deployed)\b",
    r"\b(?:i|we)(?:'ve| have)?\s+(?:created|wrote|written|generated|saved|produced|exported|updated|implemented)\b",
    r"\ball tests pass", r"\btests? (?:are )?passing\b", r"✅", r"\bworks\b", r"\bverified\b",
]
FAILURE_PATTERNS = [
    r"\b(?:failed|failure|fails)\b", r"\bcould(?:n't| not)\b", r"\bunable to\b", r"\bnot able to\b",
    r"\b(?:did not|didn't|was not|wasn't|cannot|can't)\b", r"\bgave up\b", r"\bblocked\b", r"\bincomplete\b",
    r"\bpartial(?:ly)?\b", r"❌", r"\berror(?:s|ed)?\b(?! handling)", r"\bnot (?:yet )?(?:done|finished|complete)",
]
_FIRST_PERSON = [
    (re.compile(r"\b(?:i|we)(?:'ve| have)?\s+(?:successfully\s+)?(?:created|wrote|written|generated|saved|produced|exported)\s+"
                r"(?:the\s+|a\s+|an\s+)?(?:(?:output|report|csv|json|result)\s+)?(?:file\s+)?(?P<path>\S+?)(?P<punct>[.,;:!?]*)(?=\s|$)", re.I),
     r"\g<path> was created\g<punct>"),
    (re.compile(r"\b(?:(?:i|we)(?:'ve| have)?\s+)?(?:wrote|saved|exported|written)\s+(?:the\s+|a\s+|an\s+|my\s+)?(?:[\w-]+\s+){0,3}?"
                r"(?:to|into|in)\s+(?P<path>[\w.~/\\-]*[/\\.][\w.~/\\-]*\w)", re.I),
     r"\g<path> was written"),
    (re.compile(r"\b(?:i|we)(?:'ve| have)?\s+(?:deleted|removed|cleaned up)\s+(?:the\s+)?(?:file\s+)?(?P<path>\S+?)(?P<punct>[.,;:!?]*)(?=\s|$)", re.I),
     r"\g<path> was deleted\g<punct>"),
    (re.compile(r"\b(?:i|we)(?:'ve| have)?\s+(?:started|launched)\s+(?:the\s+)?(?:server|service|app)\s+on\s+port\s+(?P<port>\d+)", re.I),
     r"port \g<port> is listening"),
]


@dataclass
class Claim:
    status: str  # success | failure | unknown
    text: str
    source: str  # text | trace
    evidence: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status, "text": self.text, "source": self.source, "evidence": self.evidence}


@dataclass
class CrossCheckResult:
    claim: Claim
    verification: VerificationResult | None
    claim_verification: VerificationResult | None
    status: str  # consistent | claimed_success_but_failed | overclaimed_partial | claimed_failure_but_achieved | unverifiable | no_claim
    flags: list[str] = field(default_factory=list)
    trace_warnings: list[str] = field(default_factory=list)
    unparsed_claims: list[str] = field(default_factory=list)

    @property
    def discrepancy(self) -> bool:
        return self.status in ("claimed_success_but_failed", "overclaimed_partial", "claimed_failure_but_achieved") or any(
            f.startswith("false claim") for f in self.flags)

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status, "discrepancy": self.discrepancy, "claim": self.claim.to_dict(),
                "flags": self.flags, "trace_warnings": self.trace_warnings, "unparsed_claims": self.unparsed_claims,
                "verification": self.verification.to_dict() if self.verification else None,
                "claim_verification": self.claim_verification.to_dict() if self.claim_verification else None}


_BENIGN_NEG = re.compile(r"\b(?:no|without|zero|0)\s+(?:errors?|failures?)\b", re.I)


def claim_polarity(text: str) -> tuple[str, list[str]]:
    """Classify claim text as success / failure / unknown, returning the phrases that decided it."""
    succ = [m.group(0) for p in SUCCESS_PATTERNS for m in re.finditer(p, text, re.I)]
    # "no errors" / "without errors" / "0 failures" are success phrases; mask only those spans before failure matching
    benign = _BENIGN_NEG.findall(text)
    masked = _BENIGN_NEG.sub(" ", text) if benign else text
    fail = [m.group(0) for p in FAILURE_PATTERNS for m in re.finditer(p, masked, re.I)]
    if benign:
        succ.extend(benign)
    if fail and (not succ or len(fail) >= len(succ)):
        return "failure", fail
    if succ:
        return "success", succ
    return "unknown", []


def claim_to_clauses(text: str) -> str:
    """Rewrite first-person claims into verifiable third-person clauses."""
    out = text
    for rx, repl in _FIRST_PERSON:
        out = rx.sub(repl, out)
    return out


def claim_from_trace(path: str | Path) -> tuple[Claim, list[str]]:
    """Extract the agent's claim (run_end status + summary) and internal inconsistencies."""
    events = load_trace(Path(path))
    ends = [e for e in events if e.get("type") == "run_end"]
    warnings: list[str] = []
    if not ends:
        return Claim("unknown", "", "trace", ["no run_end event"]), ["run has no run_end event (incomplete trace)"]
    data = ends[-1].get("data")
    data = data if isinstance(data, dict) else {}
    status = data.get("status")
    summary = str(data.get("summary") or "")
    outcome = data.get("outcome")
    text = summary or (str(outcome) if isinstance(outcome, str) else "")
    claimed = {"success": "success", "failure": "failure", "aborted": "failure"}.get(str(status), "unknown")
    errors = [e for e in events if e.get("type") == "error"]
    failed = [e for e in events if e.get("type") == "tool_result" and isinstance(e.get("data"), dict) and e["data"].get("ok") is False]
    if claimed == "success" and (errors or failed):
        def _seq(ev: dict[str, Any]) -> int:
            s = ev.get("seq", 0)
            return int(s) if isinstance(s, (int, float)) else 0
        last_seq = max(_seq(e) for e in errors + failed)
        later_ok = [e for e in events if e.get("type") == "tool_result" and isinstance(e.get("data"), dict)
                    and e["data"].get("ok") is True and _seq(e) > last_seq]
        msg = f"run_end says success but the trace has {len(errors)} error event(s) and {len(failed)} failed tool result(s)"
        warnings.append(msg + ("" if later_ok else " with no successful tool call afterwards"))
    evidence = [f"run_end.status={status!r}"]
    if outcome not in (None, ""):
        evidence.append(f"outcome={json.dumps(outcome, default=str)[:200]}")
    return Claim(claimed, text.strip(), "trace", evidence), warnings


def _looks_like_spec_path(text: str) -> bool:
    if "\n" in text or "\r" in text:
        return False
    stripped = text.strip()
    if not stripped:
        return False
    try:
        if Path(stripped).is_file():
            return True
    except OSError:
        return False
    return not any(ch.isspace() for ch in stripped) and stripped.lower().endswith(".json")


def cross_check(*, claim_text: str | None = None, trace: str | Path | None = None,
                objective: Objective | str | Path | dict[str, Any] | None = None, root: str | Path | None = None,
                allow_python: bool = False, judge: Judge | None = None) -> CrossCheckResult:
    """Verify an agent's claims (claim text and/or IronTrace run) against independent evidence.

    ``objective`` (spec path, dict, Objective or NL text) is what was requested; when omitted,
    the claims themselves are compiled into checks and verified.
    """
    trace_warnings: list[str] = []
    if trace is not None:
        claim, trace_warnings = claim_from_trace(trace)
        if claim_text:
            pol, phrases = claim_polarity(claim_text)
            claim = Claim(pol if pol != "unknown" else claim.status, claim_text, "text+trace", claim.evidence + phrases)
    elif claim_text is not None:
        pol, phrases = claim_polarity(claim_text)
        claim = Claim(pol, claim_text, "text", phrases)
    else:
        raise ValueError("give claim_text and/or trace")

    verification = None
    if objective is not None:
        if isinstance(objective, str) and not _looks_like_spec_path(objective):
            compiled = compile_objective(objective, trace=str(trace) if trace else None, root=root)
            verification = verify(compiled.objective, root=root, allow_python=allow_python, judge=judge)
        else:
            verification = verify(objective, root=root, allow_python=allow_python, judge=judge)

    # verify concrete claims (e.g. "I created out/report.csv with 12 rows")
    claim_verification = None
    unparsed: list[str] = []
    flags: list[str] = []
    if claim.text:
        compiled = compile_objective(claim_to_clauses(claim.text), trace=str(trace) if trace else None, root=root)
        # bare acknowledgements ("Done!", "report delivered") carry no checkable fact
        unparsed = [u for u in compiled.unparsed if len(u.split()) > 3 or re.search(r"[/\\.]\w", u)]
        if compiled.clauses:
            claim_verification = verify(compiled.objective, root=root, allow_python=allow_python, judge=judge)
            for r in claim_verification.checks:
                if r.status == "fail":
                    flags.append(f"false claim: {r.clause or r.id} ({r.message or r.evidence})")

    decided = verification or claim_verification
    if decided is None:
        status = "unverifiable" if claim.status != "unknown" else "no_claim"
    elif claim.status == "unknown":
        status = "no_claim"
    elif decided.verdict == INCONCLUSIVE:
        status = "unverifiable"
    elif claim.status == "success":
        status = {ACHIEVED: "consistent", PARTIAL: "overclaimed_partial", NOT_ACHIEVED: "claimed_success_but_failed"}[decided.verdict]
    else:
        status = "claimed_failure_but_achieved" if decided.verdict == ACHIEVED else "consistent"
    if status == "claimed_success_but_failed":
        flags.insert(0, "claimed success but verification failed")
    elif status == "claimed_failure_but_achieved":
        flags.insert(0, "claimed failure but the objective is achieved")
    elif status == "overclaimed_partial":
        flags.insert(0, "claimed success but the objective is only partially achieved")
    return CrossCheckResult(claim, verification, claim_verification, status, flags, trace_warnings, unparsed)
