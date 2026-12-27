"""Extraction of procedures, parameters, preconditions, warnings, expectations,
API endpoints and CLI references from a parsed :class:`Document`."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

from .doctree import Admonition, Block, CodeBlock, Document, ListBlock, ListItem, Paragraph, Quote, Section, Table
from .model import Command, Expectation, Parameter, Precondition, Procedure, Step, ToolSpec
from .params import (
    WELL_KNOWN_ENV,
    canonical_name,
    find_placeholders,
    infer_type,
    is_secret,
)
from .risk import assess, assess_warning_text, max_level
from .shellutil import (
    KNOWN_COMMANDS,
    PROMPT_RE,
    logical_lines,
    looks_like_command,
    parse_console,
    parse_pycon,
    split_chain,
)

SHELL_LANGS = {"bash", "sh", "shell", "zsh", "ksh", "fish", "posix", "shell-script", "bash-script"}
CONSOLE_LANGS = {"console", "shell-session", "shellsession", "terminal", "session", "sh-session", "bash-session"}
POWERSHELL_LANGS = {"powershell", "ps1", "pwsh", "ps", "posh"}
CMD_LANGS = {"cmd", "bat", "batch", "dos", "batchfile"}
PYTHON_LANGS = {"python", "py", "python3", "py3"}
PYCON_LANGS = {"pycon", "pycon3", "python-console", "pythonconsole", "python-repl"}
OUTPUT_LANGS = {"text", "output", "plaintext", "txt", "log", "stdout", "out", "none", "plain", "result"}

WARN_KINDS = {"warning", "danger", "caution", "important"}

PREREQ_TITLE = re.compile(
    r"^(prerequisites?|pre-?requisites?|requirements?|before you (?:begin|start)|you(?:'ll| will) need|"
    r"dependencies|what you need|pre-?flight(?: checks?)?)\b", re.I)
PREREQ_SENTENCE = re.compile(
    r"^(?:requires?\b|prerequisites?\s*:|before you (?:begin|start)|you (?:will |must )?need\b|make sure\b|"
    r"ensure (?:that )?\b|this (?:procedure|runbook|guide|step) requires)", re.I)
PARAM_SECTION_TITLE = re.compile(r"^(parameters?|variables?|inputs?|placeholders?|arguments?|configuration|settings|options|flags)\b", re.I)
STEP_TITLE = re.compile(r"^(?:step\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b\s*[:.\-\u2014]?\s*|(\d+)[.)]\s+)(.*)$", re.I)
NON_PROCEDURE_TITLE = re.compile(
    r"\b(examples?|usage|synopsis|reference|output|response|request|options|flags|arguments|parameters|"
    r"changelog|faq|troubleshooting tips|see also|glossary|errors?|status codes?|overview)\b", re.I)

ENDPOINT_RE = re.compile(r"(?<![\w/])(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+`?((?:https?://[^\s`'\"<>]+)|/[^\s`'\"<>]*)`?")
BASE_URL_RE = re.compile(r"\bbase[\s_-]*url\b\s*(?:is|:)?\s*:?\s*`?(https?://[^\s`'\")<>]+)`?", re.I)
BEARER_RE = re.compile(r"Authorization:\s*Bearer\b|\bbearer\s+token\b", re.I)

_EXPECT_QUOTED = re.compile(
    r"\b(?:should|will|must|to)\s+(?:now\s+|then\s+)?(?:print|output|display|show|return|contain|include|say|read|"
    r"respond\s+with|log|emit|echo|report|write)s?\s+(?:out\s+)?(?:something\s+like\s+|the\s+(?:following\s+)?"
    r"(?:text|line|message|string|word|value)?\s*|exactly\s+|a\s+(?:line|message)\s+(?:like|saying|containing)\s+)?:?\s*"
    r"(`[^`\n]+`|\"[^\"\n]+\"|'[^'\n]{2,}')", re.I)
_SEE_QUOTED = re.compile(
    r"\byou\s+(?:should|will|may|must)\s+(?:now\s+|then\s+)?see\s+(?:something\s+like\s+|the\s+(?:text|message|line|"
    r"word|output)\s+|a\s+(?:line|message)\s+(?:like|saying|containing)\s+)?:?\s*(`[^`\n]+`|\"[^\"\n]+\"|'[^'\n]{2,}')", re.I)
_EXIT_CODE = re.compile(
    r"\b(?:exits?|returns?|finish(?:es)?|terminates?|ends?|fails?)\s+with\s+(?:an?\s+)?(?:non-?zero\s+)?"
    r"(?:exit\s+)?(?:code|status)\s+(\d+)", re.I)
_REGEX_EXPECT = re.compile(r"\bmatch(?:es|ing)?\s+(?:the\s+)?(?:regex|regular expression|pattern)\s+`([^`]+)`", re.I)
_MANUAL_EXPECT = re.compile(
    r"\b(?:you should (?:now )?see|you will see|should (?:print|output|display|show|return)|verify that|"
    r"confirm that|check that)\b[^.\n]*", re.I)
_EXPECT_INTRO = re.compile(
    r"(expected output|expected result|example output|sample output|output|should (?:see|print|output|display|"
    r"return|show|look like)|you(?:'ll| will) see|prints?|returns?|response|result|displays?|shows?)"
    r"(?:\s+(?:something\s+)?(?:like|similar to)(?:\s+(?:this|the following))?|\s+the\s+following|\s+is)?\s*[:.]?\s*$", re.I)
_FILE_INTRO = re.compile(
    r"\b(create|write|save|put|add|append|paste)\b[^`\n]{0,60}?`([^`\s]+\.[A-Za-z0-9]+|[^`\s]*/[^`\s]+)`"
    r"[^`\n]{0,60}?(?:with|containing|:|following|content)", re.I)
_FILE_INTRO2 = re.compile(
    r"\b(create|write|save|put|add|append|paste)\b[^\n]{0,60}?(?:following|this|content)[^\n]{0,30}?"
    r"\b(?:as|to|in|into)\s+`([^`\s]+)`", re.I)
_CAPTURE = re.compile(
    r"\b(?:save|store|note|record|copy|capture|remember|keep)\s+(?:down\s+)?(?:the\s+|this\s+|that\s+)?"
    r"(?:printed\s+|returned\s+|resulting\s+|generated\s+)?(?:output|result|value|id|token|it|number|path|address|name)?"
    r"\s*(?:\(\w+\)\s*)?(?:as|in|into|to)\s+(?:the\s+|a\s+)?(?:variable\s+|placeholder\s+)?"
    r"(`[^`]+`|<[A-Za-z][\w-]*>|\$\{?[A-Za-z_]\w*\}?)", re.I)
_RUN_INLINE = re.compile(r"\b(?:run|execute|type|enter|invoke|issue)\b[^`\n]{0,30}?`([^`\n]+)`", re.I)
_REPLACE = re.compile(
    r"\breplace\s+(`[^`]+`|<[\w.-]+>|\{\{[^}]+\}\}|\$\{?\w+\}?|\[your[-_ ][\w -]+\])\s+with\s+([^.\n]+)", re.I)
_DEFLIST = re.compile(r"^\s*(`[^`]+`|<[\w.-]+>|\{\{[^}]+\}\})\s*(?:[:\u2014\u2013]|\s-\s|\s+is\s+)\s*(.+)$", re.S)
_DEFAULT_IN_TEXT = re.compile(r"\(?\bdefaults?(?:\s+(?:is|to|value(?:\s+is)?))?\s*[:=]?\s*`([^`]+)`|\(\s*default\s*[:=]?\s*([^),;`]+)\)", re.I)
_ENUM_IN_TEXT = re.compile(r"\b(?:one of|either|allowed values?|possible values?|choices?)\s*(?:are|is)?\s*:?\s*((?:`[^`]+`(?:\s*,\s*|\s+or\s+|,\s*or\s+|\s*\|\s*)?){2,})", re.I)
_SPAN = re.compile(r"`([^`\n]+)`")
_ASSIGN = re.compile(r"^(?:export\s+|set\s+|declare\s+(?:-x\s+)?|local\s+|readonly\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$")

USAGE_RE = re.compile(r"^\s*(?:usage|synopsis)\s*:\s*`?(.+?)`?\s*$", re.I)
OPT_SPEC_RE = re.compile(r"^((?:-{1,2}[A-Za-z0-9?][\w-]*(?:[ =](?:<[^>]+>|[A-Z][A-Z0-9_-]*|\{[^}]+\}|\[[^\]]+\]))?(?:,\s*|\s*\|\s*|\s+)?)+)$")
OPT_LINE_RE = re.compile(
    r"^\s{0,8}((?:-{1,2}[A-Za-z0-9?][\w-]*(?:[ =](?:<[^>]+>|[A-Z][A-Z0-9_-]*|\{[^}]+\}))?(?:,\s*)?)+)"
    r"(?:\s{2,}|\t+|\s+[-:\u2014]\s+)(\S.*)$")


@dataclass
class ExtractResult:
    procedures: list[Procedure] = field(default_factory=list)
    tools: list[ToolSpec] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def slugify(text: str, max_len: int = 60) -> str:
    text = re.sub(r"`", "", text)
    text = re.sub(r"\{([^}]+)\}", r"by_\1", text)
    text = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_").lower()
    words = [w for w in text.split("_") if w and w not in ("a", "an", "the", "how", "to")] or [w for w in text.split("_") if w]
    out = "_".join(words)[:max_len].strip("_")
    if not out:
        out = "procedure"
    if out[0].isdigit():
        out = "p_" + out
    return out


def _unquote(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "`'\"":
        return s[1:-1]
    return s


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z`<])|\n", text)
    return [p.strip() for p in parts if p.strip()]


class Extractor:
    """Walks a document and produces procedures and tool specs."""

    def __init__(self, doc: Document, known_commands: Iterable[str] = ()):
        self.doc = doc
        self.known = set(known_commands)
        self.notes: list[str] = []
        self.programs: set[str] = set()

    # ------------------------------------------------------------------ public
    def run(self) -> ExtractResult:
        res = ExtractResult()
        cli_tools = self.extract_cli()
        self.known |= self.programs
        endpoints = self.extract_endpoints()
        api_sections = {id(t[1]) for t in endpoints}
        cli_sections = {id(t[1]) for t in cli_tools}
        prereqs = self._collect_prereq_sections()
        for sec in self.doc.sections():
            if sec.level == 0 and not sec.blocks:
                continue
            if PREREQ_TITLE.match(sec.title) or PARAM_SECTION_TITLE.match(sec.title):
                continue
            if sec.level > 0 and STEP_TITLE.match(sec.title) and sec.parent is not None and \
                    sum(1 for c in sec.parent.children if STEP_TITLE.match(c.title)) >= 1 and sec.parent.level > 0:
                continue
            if id(sec) in api_sections or id(sec) in cli_sections:
                continue
            proc = self.section_procedure(sec)
            if proc is None:
                continue
            for psec, items in prereqs:
                if self._in_subtree(sec, psec.parent):
                    for pc in items:
                        if pc.text not in [x.text for x in proc.preconditions]:
                            proc.preconditions.append(pc)
            res.procedures.append(proc)
        res.tools.extend(t for t, _ in endpoints)
        res.tools.extend(t for t, _ in cli_tools)
        res.notes = self.notes
        return res

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _in_subtree(sec: Section, ancestor: Section | None) -> bool:
        if ancestor is None:
            return True
        s: Section | None = sec
        while s is not None:
            if s is ancestor:
                return True
            s = s.parent
        return False

    def _collect_prereq_sections(self) -> list[tuple[Section, list[Precondition]]]:
        out = []
        for sec in self.doc.sections():
            if sec.level > 0 and PREREQ_TITLE.match(sec.title):
                out.append((sec, self._preconditions_from_blocks(sec.blocks, all_items=True)))
        return out

    def _preconditions_from_blocks(self, blocks: list[Block], all_items: bool) -> list[Precondition]:
        out: list[Precondition] = []
        for b in blocks:
            texts: list[tuple[str, int]] = []
            if isinstance(b, ListBlock):
                texts = [(it.full_text(), it.line) for it in b.items]
            elif isinstance(b, (Paragraph, Admonition, Quote)):
                if all_items:
                    texts = [(s, b.line) for s in _sentences(b.text)]
                else:
                    texts = [(s, b.line) for s in _sentences(b.text) if PREREQ_SENTENCE.match(s)]
            for t, line in texts:
                if not all_items and not PREREQ_SENTENCE.match(t):
                    continue
                out.extend(self._precondition(t, line))
        return out

    def _precondition(self, text: str, line: int) -> list[Precondition]:
        text = text.strip()
        out: list[Precondition] = []
        lowered = text.lower()
        tool_ctx = re.search(r"install|available|on (?:your |the )?path|version|or (?:later|newer|above)|\d+\.\d+|>=|\brequires?\b|\bcli\b", lowered)
        if tool_ctx:
            for m in _SPAN.finditer(text):
                tok = m.group(1).strip()
                if re.fullmatch(r"[A-Za-z][\w+-]*", tok) and (tok in KNOWN_COMMANDS or tok in self.known or tok.islower()):
                    out.append(Precondition(text=text, kind="command", command=tok, line=line))
        if not out:
            out.append(Precondition(text=text, kind="text", line=line))
        return out

    # ------------------------------------------------------------------ code classification
    def classify(self, cb: CodeBlock) -> str:
        lang = cb.lang.lower()
        if lang in SHELL_LANGS:
            return "shell"
        if lang in CONSOLE_LANGS:
            return "console"
        if lang in POWERSHELL_LANGS:
            return "powershell"
        if lang in CMD_LANGS:
            return "cmd"
        if lang in PYTHON_LANGS:
            if any(l.startswith(">>> ") for l in cb.code.split("\n")):
                return "pycon"
            return "python"
        if lang in PYCON_LANGS:
            return "pycon"
        if lang in OUTPUT_LANGS:
            return "output"
        if lang:
            return "data"
        first = next((l for l in cb.code.split("\n") if l.strip()), "")
        if first.lstrip().startswith(">>>"):
            return "pycon"
        if PROMPT_RE.match(first):
            return "console"
        if looks_like_command(first, self.known):
            return "shell"
        return "output"

    # ------------------------------------------------------------------ steps
    def build_step(self, index: int, text: str, blocks: list[Block], line: int) -> Step:
        step = Step(index=index, text=text.strip(), line=line)
        texts: list[str] = [text]
        pending_expect = bool(text and self._is_expect_intro(text))
        pending_file = self._file_intro(text) if text else None

        def handle(blocks: list[Block]) -> None:
            nonlocal pending_expect, pending_file
            for b in blocks:
                if isinstance(b, (Paragraph, Quote)):
                    texts.append(b.text)
                    pending_expect = self._is_expect_intro(b.text)
                    pending_file = self._file_intro(b.text) or None
                    if isinstance(b, Quote) and b.blocks:
                        handle([x for x in b.blocks if isinstance(x, CodeBlock)])
                elif isinstance(b, Admonition):
                    if b.kind in WARN_KINDS:
                        step.warnings.append(b.text)
                    else:
                        texts.append(b.text)
                elif isinstance(b, ListBlock):
                    for it in b.items:
                        texts.append(it.text)
                        pending_expect = self._is_expect_intro(it.text)
                        pending_file = self._file_intro(it.text) or pending_file
                        handle(it.blocks)
                elif isinstance(b, CodeBlock):
                    self._handle_code(step, b, pending_expect, pending_file)
                    pending_expect = False
                    pending_file = None

        handle(blocks)
        if not step.commands:
            for cmd in self._inline_commands(text):
                step.commands.append(Command(kind="shell", code=cmd, lang="inline", line=line))
        full = "\n".join(t for t in texts if t)
        step.expectations.extend(self._text_expectations(full, line))
        cm = _CAPTURE.search(full)
        if cm:
            step.captures = canonical_name(_unquote(cm.group(1)))
        self._assess_step(step)
        return step

    def _handle_code(self, step: Step, b: CodeBlock, pending_expect: bool, pending_file: tuple[str, str] | None) -> None:
        kind = self.classify(b)
        if pending_file is not None:
            verb, path = pending_file
            step.commands.append(Command(kind="append_file" if verb in ("add", "append") else "write_file",
                                         code=b.code, lang=b.lang, line=b.line, path=path))
            return
        if (pending_expect and kind in ("output", "data")) or (kind == "output" and step.commands):
            lines = [l.rstrip() for l in b.code.split("\n") if l.strip()]
            if lines:
                exp = Expectation(kind="lines", value=lines, source_line=b.line)
                if step.commands and step.commands[-1].kind in ("shell", "python"):
                    step.commands[-1].expect.append(exp)
                else:
                    step.expectations.append(exp)
            return
        if kind in ("shell", "powershell", "cmd"):
            lang = b.lang or "sh"
            step.commands.append(Command(kind="shell", code=b.code.strip("\n"), lang=lang, line=b.line))
        elif kind == "console":
            for cmd, out in parse_console(b.code):
                c = Command(kind="shell", code=cmd, lang="console", line=b.line)
                if out:
                    c.expect.append(Expectation(kind="lines", value=[l for l in out if l.strip()], source_line=b.line))
                step.commands.append(c)
        elif kind == "python":
            step.commands.append(Command(kind="python", code=b.code.strip("\n"), lang="python", line=b.line))
        elif kind == "pycon":
            src, out = parse_pycon(b.code)
            c = Command(kind="python", code=src, lang="pycon", line=b.line)
            if out:
                c.expect.append(Expectation(kind="lines", value=out, source_line=b.line))
            step.commands.append(c)

    @staticmethod
    def _is_expect_intro(text: str) -> bool:
        t = text.strip()
        if not t:
            return False
        last = _sentences(t)[-1] if _sentences(t) else t
        if re.search(r"expected (output|result)|sample output|example output", last, re.I):
            return True
        return t.endswith(":") and bool(_EXPECT_INTRO.search(last))

    @staticmethod
    def _file_intro(text: str) -> tuple[str, str] | None:
        if not text:
            return None
        m = _FILE_INTRO.search(text) or _FILE_INTRO2.search(text)
        if not m:
            return None
        return m.group(1).lower(), m.group(2)

    def _inline_commands(self, text: str) -> list[str]:
        out: list[str] = []
        if not text:
            return out
        for m in _RUN_INLINE.finditer(text):
            span = m.group(1).strip()
            if (" " in span or looks_like_command(span, self.known)) and not re.fullmatch(r"[\w.-]+\.\w{1,5}", span):
                if looks_like_command(span, self.known) or " " in span and not span.endswith(":"):
                    out.append(span.lstrip("$ ").strip())
        if not out:
            for m in _SPAN.finditer(text):
                span = m.group(1).strip()
                if " " in span and looks_like_command(span, self.known):
                    out.append(span.lstrip("$ ").strip())
        for line in text.split("\n"):
            pm = re.match(r"^\s*\$\s+(.+)$", line)
            if pm and pm.group(1) not in out:
                out.append(pm.group(1).strip())
        seen: list[str] = []
        for o in out:
            if o not in seen:
                seen.append(o)
        return seen

    def _text_expectations(self, text: str, line: int) -> list[Expectation]:
        out: list[Expectation] = []
        seen: set[tuple[str, str]] = set()

        def add(kind: str, value) -> None:
            key = (kind, str(value))
            if key not in seen:
                seen.add(key)
                out.append(Expectation(kind=kind, value=value, source_line=line))

        for rx in (_EXPECT_QUOTED, _SEE_QUOTED):
            for m in rx.finditer(text):
                add("contains", _unquote(m.group(1)))
        for m in _EXIT_CODE.finditer(text):
            add("exit_code", int(m.group(1)))
        for m in _REGEX_EXPECT.finditer(text):
            add("regex", m.group(1))
        if not out:
            for m in _MANUAL_EXPECT.finditer(text):
                frag = m.group(0).strip()
                if not frag.endswith(":") and len(frag) > 12:
                    add("manual", frag)
        return out

    def _assess_step(self, step: Step) -> None:
        findings = []
        for c in step.commands:
            if c.kind in ("write_file", "append_file"):
                continue
            findings.extend(assess(c.code, "python" if c.kind == "python" else c.lang or "shell"))
        for w in step.warnings:
            findings.extend(assess_warning_text(w))
        dedup = {}
        for f in findings:
            dedup.setdefault(f.rule, f)
        step.risk_findings = [f.to_dict() for f in dedup.values()]
        step.risk = max_level([f.level for f in dedup.values()] + ["none"])

    # ------------------------------------------------------------------ procedures
    def section_procedure(self, sec: Section) -> Procedure | None:
        steps: list[Step] = []
        confidence = 0.0
        ordered_idx = [i for i, b in enumerate(sec.blocks) if isinstance(b, ListBlock) and b.ordered]
        step_children = [c for c in sec.children if STEP_TITLE.match(c.title)]
        intro_blocks: list[Block] = []
        if ordered_idx:
            confidence = 0.9
            items: list[tuple[ListItem, list[Block]]] = []
            first = ordered_idx[0]
            intro_blocks = sec.blocks[:first]
            last_list = ordered_idx[-1]
            for i in range(first, len(sec.blocks)):
                b = sec.blocks[i]
                if isinstance(b, ListBlock) and b.ordered:
                    for it in b.items:
                        items.append((it, list(it.blocks)))
                elif items and (i < last_list or items[-1][0].text.rstrip().endswith(":") or
                                (isinstance(b, CodeBlock) and not items[-1][1] and i == last_list + 1)):
                    items[-1][1].append(b)
            for k, (it, blocks) in enumerate(items, 1):
                steps.append(self.build_step(k, it.text, blocks, it.line))
        elif step_children:
            confidence = 0.85
            intro_blocks = sec.blocks
            for k, c in enumerate(step_children, 1):
                m = STEP_TITLE.match(c.title)
                title = (m.group(3) if m else c.title).strip() or c.title
                blocks = list(c.blocks)
                for gc in c.children:
                    blocks.extend(gc.blocks)
                steps.append(self.build_step(k, title, blocks, c.line))
        else:
            unordered = [b for b in sec.blocks if isinstance(b, ListBlock) and not b.ordered]
            for lb in unordered:
                cand = [self.build_step(k, it.text, it.blocks, it.line) for k, it in enumerate(lb.items, 1)]
                with_cmd = [s for s in cand if s.commands]
                if len(with_cmd) >= 2 and len(with_cmd) * 2 >= len(cand):
                    steps = cand
                    confidence = 0.6
                    intro_blocks = sec.blocks[: sec.blocks.index(lb)]
                    break
            if not steps and not NON_PROCEDURE_TITLE.search(sec.title or "") and sec.level > 0:
                steps, intro_blocks = self._implicit_steps(sec)
                confidence = 0.5
        if not any(s.commands for s in steps):
            return None
        title = sec.title or self.doc.title
        desc_parts = []
        warnings: list[str] = []
        preconds: list[Precondition] = []
        for b in intro_blocks:
            if isinstance(b, Paragraph):
                sents = _sentences(b.text)
                pre = [s for s in sents if PREREQ_SENTENCE.match(s)]
                for s in pre:
                    preconds.extend(self._precondition(s, b.line))
                rest = " ".join(s for s in sents if s not in pre)
                if rest:
                    desc_parts.append(rest)
            elif isinstance(b, Admonition):
                if b.kind in WARN_KINDS:
                    warnings.append(b.text)
                elif PREREQ_SENTENCE.match(b.text):
                    preconds.extend(self._precondition(b.text, b.line))
            elif isinstance(b, ListBlock) and not b.ordered and desc_parts and desc_parts[-1].rstrip().endswith(":") and \
                    PREREQ_SENTENCE.match(desc_parts[-1]):
                for it in b.items:
                    preconds.extend(self._precondition(it.full_text(), it.line))
        proc = Procedure(
            id=slugify(title),
            title=title,
            description=" ".join(desc_parts).strip(),
            source=self.doc.path,
            line=sec.line,
            section_path=sec.path(),
            preconditions=preconds,
            warnings=warnings,
            steps=steps,
            confidence=confidence,
        )
        self._analyse_variables(proc, sec)
        proc.recompute()
        if warnings and proc.risk in ("none", "low"):
            for w in warnings:
                if assess_warning_text(w):
                    proc.risk = "medium"
                    break
        return proc

    def _implicit_steps(self, sec: Section) -> tuple[list[Step], list[Block]]:
        steps: list[Step] = []
        intro: list[Block] = []
        last_text = ""
        last_line = sec.line
        pending: list[Block] = []
        k = 0
        for b in sec.blocks:
            if isinstance(b, CodeBlock):
                kind = self.classify(b)
                if kind in ("shell", "console", "python", "pycon", "powershell", "cmd") and b.lang:
                    k += 1
                    steps.append(self.build_step(k, last_text, pending + [b], last_line))
                    pending = []
                    last_text = ""
                    continue
                if steps and kind == "output":
                    self._handle_code(steps[-1], b, True, None)
                    continue
                pending.append(b)
            elif isinstance(b, Paragraph):
                if not steps and not last_text:
                    intro.append(b)
                if last_text:
                    pending.append(Paragraph(text=last_text, line=last_line))
                last_text = b.text
                last_line = b.line
            else:
                pending.append(b)
        if steps and intro and steps[0].text == intro[-1].text:
            intro = intro[:-1]
        return steps, intro

    def _analyse_variables(self, proc: Procedure, sec: Section) -> None:
        produced: list[str] = []
        for s in proc.steps:
            if s.captures and s.captures not in produced:
                produced.append(s.captures)
            for c in s.commands:
                if c.kind != "shell":
                    continue
                for line, _ in logical_lines(c.code):
                    for _, seg in split_chain(line):
                        m = _ASSIGN.match(seg.strip())
                        if m and " " not in m.group(1):
                            name = canonical_name(m.group(1))
                            if name not in produced:
                                produced.append(name)
        proc.variables = produced
        params: dict[str, Parameter] = {}

        def note(ph, step_idx: int) -> None:
            if ph.style in ("dollar", "dollar_brace") and (ph.name in produced or ph.raw.strip("${}") in WELL_KNOWN_ENV):
                return
            p = params.get(ph.name)
            if p is None:
                p = Parameter(name=ph.name)
                params[ph.name] = p
            if ph.raw not in p.placeholders:
                p.placeholders.append(ph.raw)
            if ph.default is not None and p.default is None:
                p.default = ph.default

        full_styles = ("angle", "mustache", "dollar_brace", "dollar", "bracket")
        nodollar = ("angle", "mustache", "bracket")
        for s in proc.steps:
            for c in s.commands:
                if c.kind == "shell":
                    styles = full_styles if c.lang not in POWERSHELL_LANGS | CMD_LANGS else nodollar + ("dollar_brace",)
                    for ph in find_placeholders(c.code, styles):
                        note(ph, s.index)
                elif c.kind == "python":
                    for ph in find_placeholders(c.code, ("angle", "mustache", "bracket", "dollar_brace")):
                        note(ph, s.index)
                else:
                    for ph in find_placeholders((c.path or "") + "\n" + c.code, nodollar):
                        note(ph, s.index)
                for e in c.expect:
                    for v in (e.value if isinstance(e.value, list) else [e.value]):
                        for ph in find_placeholders(str(v), nodollar):
                            note(ph, s.index)
            for e in s.expectations:
                if e.kind in ("contains", "regex"):
                    for ph in find_placeholders(str(e.value), nodollar):
                        note(ph, s.index)
        # documentation for parameters
        doc_blocks: list[tuple[Block, bool]] = [(b, True) for b in sec.blocks]
        for c in sec.children:
            if PARAM_SECTION_TITLE.match(c.title) or STEP_TITLE.match(c.title):
                doc_blocks.extend((b, True) for b in c.blocks)
        texts = [s.text for s in proc.steps] + [proc.description]
        declared_types = apply_param_docs(params, doc_blocks, texts)
        for p in params.values():
            t, f = infer_type(p.name, p.default, declared_types.get(p.name))
            p.type, p.format = t, f
            if p.default is not None and t in ("integer", "number", "boolean"):
                from .params import BindingError, coerce
                try:
                    p.default = coerce(p.default, t, p.name)
                except BindingError:
                    pass
            if p.default is not None:
                p.required = False
            p.secret = p.secret or is_secret(p.name)
        proc.parameters = list(params.values())

    # ------------------------------------------------------------------ endpoints
    def extract_endpoints(self) -> list[tuple[ToolSpec, Section]]:
        out: list[tuple[ToolSpec, Section]] = []
        src = self.doc.source
        bm = BASE_URL_RE.search(src)
        base_url = bm.group(1).rstrip("/.,") if bm else None
        bearer = bool(BEARER_RE.search(src))
        for sec in self.doc.sections():
            if sec.level == 0:
                continue
            m = ENDPOINT_RE.search(sec.title)
            heading_endpoint = bool(m)
            if not m:
                for b in sec.blocks[:3]:
                    txt = b.code if isinstance(b, CodeBlock) and b.lang in ("http", "", "text") else (
                        b.text if isinstance(b, Paragraph) else "")
                    first = txt.strip().split("\n")[0] if txt.strip() else ""
                    m2 = ENDPOINT_RE.match(first.strip().strip("`"))
                    if m2:
                        m = m2
                        break
            if m:
                out.append((self._endpoint_tool(sec, m.group(1), m.group(2), base_url, bearer, heading_endpoint), sec))
                continue
            for b in sec.blocks:
                if isinstance(b, Table):
                    out.extend((t, sec) for t in self._endpoint_table(b, base_url, bearer, sec))
        return out

    def _endpoint_tool(self, sec: Section, method: str, path: str, base_url: str | None, bearer: bool,
                       heading_endpoint: bool) -> ToolSpec:
        method = method.upper()
        url_base = base_url
        if path.startswith("http"):
            mm = re.match(r"(https?://[^/]+)(/.*)?$", path)
            if mm:
                url_base = mm.group(1)
                path = mm.group(2) or "/"
        path = path.rstrip(".,;:")
        title = sec.title
        if heading_endpoint:
            rest = ENDPOINT_RE.sub("", title).strip(" -:\u2014`")
            parent = sec.parent
            if not rest and parent is not None and parent.level > 0 and not ENDPOINT_RE.search(parent.title) \
                    and not any(isinstance(b, (Paragraph, Table)) for b in parent.blocks):
                rest = parent.title
            name = slugify(rest) if rest else slugify(f"{method} {path}")
        else:
            name = slugify(title)
        desc_parts = [b.text for b in sec.blocks if isinstance(b, Paragraph) and not ENDPOINT_RE.match(b.text.strip("`"))][:2]
        params: dict[str, Parameter] = {}
        for ph in find_placeholders(path, ("path",)):
            params[ph.name] = Parameter(name=ph.name, required=True, location="path", placeholders=[ph.raw])
        default_loc = "query" if method in ("GET", "DELETE", "HEAD", "OPTIONS") else "body"
        blocks_ctx: list[tuple[Block, str | None]] = []
        loc_hint: str | None = None
        for b in sec.blocks:
            if isinstance(b, Paragraph):
                loc_hint = _location_hint(b.text) or loc_hint
            blocks_ctx.append((b, loc_hint))
        for c in sec.children:
            hint = _location_hint(c.title)
            for b in c.blocks:
                if isinstance(b, Paragraph):
                    hint = _location_hint(b.text) or hint
                blocks_ctx.append((b, hint))
        examples = []
        for b, hint in blocks_ctx:
            if isinstance(b, Table):
                for p in params_from_table(b):
                    if p.location is None:
                        p.location = "path" if p.name in params and params[p.name].location == "path" else (hint or default_loc)
                    existing = params.get(p.name)
                    if existing:
                        existing.description = existing.description or p.description
                        existing.type, existing.format = p.type, p.format
                        if existing.location != "path":
                            existing.location = p.location
                            existing.required = p.required
                            existing.default = p.default
                        existing.enum = existing.enum or p.enum
                        existing.documented = True
                    else:
                        params[p.name] = p
            elif isinstance(b, CodeBlock) and len(examples) < 4:
                examples.append({"lang": b.lang, "code": b.code})
        for p in params.values():
            if p.location == "path":
                p.required = True
                p.default = None
                if p.type == "string" and not p.documented:
                    p.type, p.format = infer_type(p.name)
            p.secret = p.secret or is_secret(p.name)
        http: dict = {"method": method, "path": path, "base_url": url_base, "examples": examples}
        if bearer:
            http["auth"] = "bearer"
            if "api_token" not in params:
                params["api_token"] = Parameter(name="api_token", description="Bearer token sent in the Authorization header",
                                                required=False, secret=True, location="header", documented=True)
        risk = "medium" if method == "DELETE" else "none"
        tool = ToolSpec(name=name, description=(f"{method} {path}. " + " ".join(desc_parts)).strip(), kind="http",
                        parameters=list(params.values()), source=self.doc.path, line=sec.line, risk=risk, http=http)
        tool.recompute()
        return tool

    def _endpoint_table(self, table: Table, base_url: str | None, bearer: bool, sec: Section) -> list[ToolSpec]:
        hdr = [h.strip().lower() for h in table.headers]
        mcol = next((i for i, h in enumerate(hdr) if h in ("method", "verb", "http method")), None)
        pcol = next((i for i, h in enumerate(hdr) if h in ("path", "endpoint", "url", "route", "resource")), None)
        dcol = next((i for i, h in enumerate(hdr) if "desc" in h or h in ("purpose", "summary", "action")), None)
        out = []
        if mcol is None or pcol is None:
            for row in table.rows:
                for cell in row:
                    m = ENDPOINT_RE.search(cell)
                    if m and pcol is None:
                        desc = row[dcol] if dcol is not None and dcol < len(row) else ""
                        out.append(self._simple_endpoint(m.group(1), m.group(2), desc, base_url, bearer, table.line))
            return out
        for row in table.rows:
            if max(mcol, pcol) >= len(row):
                continue
            method = row[mcol].strip("` ").upper()
            if method not in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"):
                continue
            desc = row[dcol] if dcol is not None and dcol < len(row) else ""
            out.append(self._simple_endpoint(method, row[pcol].strip("` "), desc, base_url, bearer, table.line))
        return out

    def _simple_endpoint(self, method: str, path: str, desc: str, base_url: str | None, bearer: bool, line: int) -> ToolSpec:
        params = [Parameter(name=ph.name, required=True, location="path", placeholders=[ph.raw])
                  for ph in find_placeholders(path, ("path",))]
        http: dict = {"method": method, "path": path, "base_url": base_url, "examples": []}
        if bearer:
            http["auth"] = "bearer"
            params.append(Parameter(name="api_token", description="Bearer token", required=False, secret=True,
                                    location="header", documented=True))
        name = slugify(desc) if desc and len(desc) < 50 else slugify(f"{method} {path}")
        t = ToolSpec(name=name, description=f"{method} {path}. {desc}".strip(), kind="http", parameters=params,
                     source=self.doc.path, line=line, risk="medium" if method == "DELETE" else "none", http=http)
        t.recompute()
        return t

    # ------------------------------------------------------------------ CLI references
    def extract_cli(self) -> list[tuple[ToolSpec, Section]]:
        found: list[tuple[list[str], Section, int]] = []
        for sec in self.doc.sections():
            usage_lines: list[tuple[str, int]] = []
            for b in sec.blocks:
                if isinstance(b, CodeBlock):
                    code_lines = b.code.split("\n")
                    for k, l in enumerate(code_lines):
                        um = USAGE_RE.match(l)
                        if um:
                            usage_lines.append((um.group(1), b.line + k))
                    if re.match(r"^(usage|synopsis)\b", sec.title, re.I) and not any(USAGE_RE.match(l) for l in code_lines):
                        for k, l in enumerate(code_lines):
                            if l.strip() and not l.strip().startswith(("#", "-")):
                                usage_lines.append((l.strip(), b.line + k))
                elif isinstance(b, Paragraph):
                    for l in b.text.split("\n"):
                        um = USAGE_RE.match(l)
                        if um:
                            usage_lines.append((_unquote(um.group(1)), b.line))
            for u, line in usage_lines:
                toks = _usage_tokens(u)
                if toks and re.fullmatch(r"[\w./-]+", toks[0]):
                    found.append((toks, sec, line))
                    self.programs.add(toks[0].rsplit("/", 1)[-1])
        out: list[tuple[ToolSpec, Section]] = []
        used_sections: set[int] = set()
        for toks, sec, line in found:
            if id(sec) in used_sections:
                tool = self._cli_tool(toks, sec, line, with_options=False)
            else:
                tool = self._cli_tool(toks, sec, line, with_options=True)
                used_sections.add(id(sec))
            out.append((tool, sec))
        # sections titled "prog sub" with option tables but no usage line
        for sec in self.doc.sections():
            if id(sec) in used_sections or sec.level == 0:
                continue
            title = sec.title.strip().strip("`").strip()
            words = title.split()
            if len(words) >= 2 and words[0] in self.programs and all(re.fullmatch(r"[a-z][\w-]*", w) for w in words[1:]):
                opts = self._options_in(sec)
                if opts:
                    tool = self._cli_tool(words, sec, sec.line, with_options=True)
                    used_sections.add(id(sec))
                    out.append((tool, sec))
        return out

    def _options_in(self, sec: Section) -> list[tuple[Parameter, dict]]:
        found: list[tuple[Parameter, dict]] = []
        blocks = list(sec.blocks)
        for c in sec.children:
            if PARAM_SECTION_TITLE.match(c.title) or re.match(r"^(global )?(options|flags|arguments)", c.title, re.I):
                blocks.extend(c.blocks)
        for b in blocks:
            if isinstance(b, Table):
                found.extend(_options_from_table(b))
            elif isinstance(b, CodeBlock):
                for l in b.code.split("\n"):
                    m = OPT_LINE_RE.match(l)
                    if m:
                        found.append(_option(m.group(1), m.group(2)))
            elif isinstance(b, ListBlock):
                for it in b.items:
                    mm = re.match(r"^`([^`]+)`\s*(?:[:\u2014\u2013]|\s-\s)?\s*(.*)$", it.text, re.S)
                    if mm and mm.group(1).startswith("-") and OPT_SPEC_RE.match(mm.group(1)):
                        found.append(_option(mm.group(1), mm.group(2)))
        return found

    def _cli_tool(self, toks: list[str], sec: Section, line: int, with_options: bool) -> ToolSpec:
        program = toks[0]
        sub: list[str] = []
        positionals: list[str] = []
        options: dict[str, dict] = {}
        params: dict[str, Parameter] = {}
        for tok in toks[1:]:
            low = tok.strip("[]").lower()
            if low in ("options", "option", "flags", "opts", "global options", "args..."):
                continue
            if tok == "..." or tok.endswith("...") and tok.strip(".") == "":
                if positionals:
                    params[positionals[-1]].type = "array"
                continue
            optional = tok.startswith("[") and tok.endswith("]")
            inner = tok[1:-1].strip() if optional else tok
            repeat = inner.endswith("...")
            inner = inner.rstrip(".").strip()
            if inner.startswith("-"):
                for alt in re.split(r"\s*\|\s*", inner):
                    if alt.split()[0].split("=")[0] in ("-h", "--help"):
                        continue
                    p, meta = _option(alt, "")
                    p.required = not optional
                    if p.name not in params:
                        params[p.name] = p
                        options[p.name] = meta
                continue
            if inner.startswith("<") or (inner.isupper() and len(inner) > 1) or optional:
                pname = canonical_name(inner)
                if pname in params:
                    continue
                p = Parameter(name=pname, required=not optional, location="positional")
                p.type, p.format = ("array", None) if repeat else infer_type(pname)
                params[pname] = p
                positionals.append(pname)
                continue
            if not positionals and re.fullmatch(r"[a-z][\w-]*", tok):
                sub.append(tok)
        if with_options:
            for p, meta in self._options_in(sec):
                if meta.get("flag") in ("-h", "--help"):
                    continue
                if p.name in params:
                    existing = params[p.name]
                    existing.description = existing.description or p.description
                    if p.documented and existing.location == "positional":
                        existing.type, existing.format = p.type, p.format
                    if existing.location != "positional":
                        options[p.name] = {**options.get(p.name, {}), **meta}
                        existing.type, existing.format = p.type, p.format
                        existing.default = p.default if p.default is not None else existing.default
                        existing.enum = p.enum or existing.enum
                    continue
                if meta.get("positional"):
                    p.location = "positional"
                    positionals.append(p.name)
                else:
                    options[p.name] = meta
                params[p.name] = p
        name = slugify(" ".join([program.rsplit("/", 1)[-1]] + sub))
        desc_parts = [b.text for b in sec.blocks if isinstance(b, Paragraph) and not USAGE_RE.match(b.text)][:2]
        risk = max_level([f.level for f in assess(" ".join([program] + sub))] + ["none"])
        for p in params.values():
            p.secret = p.secret or is_secret(p.name)
            if p.default is not None:
                p.required = False
        tool = ToolSpec(
            name=name,
            description=(f"`{' '.join([program] + sub)}` command. " + " ".join(desc_parts)).strip(),
            kind="cli",
            parameters=list(params.values()),
            source=self.doc.path,
            line=line,
            risk=risk,
            cli={"program": program, "subcommand": sub, "positionals": positionals, "options": options,
                 "usage": " ".join(toks)},
        )
        tool.recompute()
        return tool


# ---------------------------------------------------------------------------------------
# helpers shared by procedures, endpoints and CLI extraction
# ---------------------------------------------------------------------------------------

_NAME_COLS = ("parameter", "param", "name", "variable", "placeholder", "field", "argument", "arg", "key",
              "option", "flag", "property", "attribute", "env var", "environment variable")
_DESC_COLS = ("description", "desc", "meaning", "purpose", "notes", "details", "explanation", "comment", "value")
_TYPE_COLS = ("type", "kind", "format", "data type", "datatype")
_DEFAULT_COLS = ("default", "default value", "defaults")
_REQ_COLS = ("required", "mandatory", "required?", "optional", "req")
_IN_COLS = ("in", "location", "where", "source", "param type", "parameter type")


def _col(hdr: list[str], names: tuple[str, ...]) -> int | None:
    for i, h in enumerate(hdr):
        if h in names:
            return i
    for i, h in enumerate(hdr):
        if any(h.startswith(n) for n in names):
            return i
    return None


def _cell_param_name(cell: str) -> tuple[str, str]:
    raw = cell.strip().strip("`").strip()
    phs = find_placeholders(raw, ("angle", "mustache", "dollar_brace", "dollar", "bracket"))
    if phs:
        return phs[0].name, phs[0].raw
    raw2 = raw.split()[0] if raw.split() else raw
    if raw2.startswith("-"):
        longs = [f for f in re.split(r"[,\s|]+", raw) if f.startswith("--")]
        raw2 = longs[0] if longs else raw2
    return canonical_name(raw2.strip("-:{}")), raw


def _truthy_required(v: str, header: str) -> bool | None:
    s = v.strip().strip("`*_").lower()
    if not s:
        return None
    yes = s in ("yes", "y", "true", "required", "\u2713", "\u2714", "x", "mandatory", "always")
    no = s in ("no", "n", "false", "optional", "-", "\u2717", "\u2718")
    if header.startswith("optional"):
        yes, no = no, yes
    if yes:
        return True
    if no:
        return False
    return None


def params_from_table(table: Table) -> list[Parameter]:
    hdr = [h.strip().strip("`*_").lower() for h in table.headers]
    ncol = _col(hdr, _NAME_COLS)
    if ncol is None:
        return []
    dcol = _col(hdr, _DESC_COLS)
    tcol = _col(hdr, _TYPE_COLS)
    defcol = _col(hdr, _DEFAULT_COLS)
    rcol = _col(hdr, _REQ_COLS)
    icol = _col(hdr, _IN_COLS)
    out = []
    for row in table.rows:
        cells = list(row) + [""] * (len(hdr) - len(row))
        name, raw = _cell_param_name(cells[ncol])
        if not name:
            continue
        desc = cells[dcol].strip() if dcol is not None else ""
        declared = cells[tcol].strip() if tcol is not None else None
        default = cells[defcol].strip().strip("`") if defcol is not None else None
        if default in ("", "-", "\u2014", "none", "None", "n/a", "N/A"):
            default = None
        if default is None:
            dm = _DEFAULT_IN_TEXT.search(desc)
            if dm:
                default = (dm.group(1) or dm.group(2) or "").strip() or None
        req = _truthy_required(cells[rcol], hdr[rcol]) if rcol is not None else None
        if req is None:
            if re.search(r"\brequired\b", desc + " " + (declared or ""), re.I):
                req = True
            elif re.search(r"\boptional\b", desc + " " + (declared or ""), re.I):
                req = False
            else:
                req = default is None
        if declared and re.search(r"\b(required|optional)\b", declared, re.I):
            declared = re.sub(r"[,;(]?\s*\b(required|optional)\b\)?", "", declared, flags=re.I).strip() or None
        loc = None
        if icol is not None:
            v = cells[icol].strip().strip("`").lower()
            loc = {"path": "path", "query": "query", "body": "body", "header": "header", "form": "body",
                   "json": "body", "querystring": "query", "url": "path"}.get(v)
        t, f = infer_type(name, default, declared or None)
        p = Parameter(name=name, type=t, format=f, description=desc, default=default, required=req,
                      location=loc, documented=True, placeholders=[raw] if find_placeholders(raw) else [])
        em = _ENUM_IN_TEXT.search(desc)
        if em:
            p.enum = [x for x in re.findall(r"`([^`]+)`", em.group(1))]
        elif declared and re.match(r"^\s*(enum|one of)\b", declared, re.I):
            vals = re.findall(r"`([^`]+)`|\b([\w-]+)\b", declared.split(None, 1)[1] if len(declared.split(None, 1)) > 1 else "")
            p.enum = [a or b for a, b in vals if (a or b) and (a or b).lower() not in ("of",)] or None
        if p.default is not None and t in ("integer", "number", "boolean"):
            from .params import BindingError, coerce
            try:
                p.default = coerce(p.default, t, name)
            except BindingError:
                pass
        if p.enum and t in ("integer", "number"):
            from .params import BindingError, coerce
            try:
                p.enum = [coerce(e, t, name) for e in p.enum]
            except BindingError:
                pass
        p.secret = is_secret(name)
        out.append(p)
    return out


def apply_param_docs(
    params: dict[str, Parameter],
    blocks: list[tuple[Block, bool]],
    texts: list[str],
) -> dict[str, str]:
    """Attach descriptions, defaults, types and enums from tables, definition lists and prose.

    Returns a mapping of parameter name to declared type/format for type inference.
    """
    declared_types: dict[str, str] = {}
    for b, _ in blocks:
        if isinstance(b, Table):
            for p in params_from_table(b):
                tgt = params.get(p.name)
                if tgt is None:
                    # declared in a table but never used: keep as declared-only, flagged by validation
                    p.required = p.default is None and p.required
                    p.documented = True
                    p.location = "declared-only"
                    params[p.name] = p
                    continue
                tgt.description = p.description or tgt.description
                tgt.default = tgt.default if tgt.default is not None else p.default
                tgt.enum = p.enum or tgt.enum
                tgt.documented = True
                if p.type != "string" or p.format:
                    declared_types[tgt.name] = p.type if p.format is None else p.format
                if p.default is None and not p.required:
                    tgt.required = False
        elif isinstance(b, ListBlock):
            for it in b.items:
                _deflist(params, it.full_text())
        elif isinstance(b, Paragraph):
            for line in b.text.split("\n"):
                _deflist(params, line)
    for t in texts + [b.text for b, _ in blocks if isinstance(b, Paragraph)]:
        for m in _REPLACE.finditer(t or ""):
            name = canonical_name(_unquote(m.group(1)))
            if name in params and not params[name].description:
                params[name].description = m.group(2).strip()
                params[name].documented = True
    return declared_types


def _deflist(params: dict[str, Parameter], text: str) -> None:
    m = _DEFLIST.match(text.strip())
    if not m:
        return
    name = canonical_name(_unquote(m.group(1)))
    if name not in params:
        return
    desc = m.group(2).strip()
    p = params[name]
    p.description = p.description or desc
    p.documented = True
    dm = _DEFAULT_IN_TEXT.search(desc)
    if dm and p.default is None:
        p.default = (dm.group(1) or dm.group(2) or "").strip() or None
    em = _ENUM_IN_TEXT.search(desc)
    if em and not p.enum:
        p.enum = re.findall(r"`([^`]+)`", em.group(1))
    if re.search(r"\boptional\b", desc, re.I):
        p.required = False


def _location_hint(text: str) -> str | None:
    t = text.lower()
    if re.search(r"\bpath param", t):
        return "path"
    if re.search(r"\bquery\b", t):
        return "query"
    if re.search(r"\b(request body|body param|json body|body|payload|form)\b", t):
        return "body"
    if re.search(r"\bheaders?\b", t):
        return "header"
    return None


def _usage_tokens(usage: str) -> list[str]:
    usage = usage.strip().strip("`").strip()
    usage = re.sub(r"^\$\s+", "", usage)
    raw = re.findall(r"\[[^\]]*\]|<[^>]+>(?:\.\.\.)?|\{[^}]+\}|\S+", usage)
    out: list[str] = []
    i = 0
    while i < len(raw):
        tok = raw[i]
        nxt = raw[i + 1] if i + 1 < len(raw) else ""
        if tok.startswith("-") and "=" not in tok and nxt and (
                nxt.startswith("<") or nxt.startswith("{") or re.fullmatch(r"[A-Z][A-Z0-9_-]*", nxt)):
            out.append(f"{tok} {nxt}")
            i += 2
            continue
        out.append(tok)
        i += 1
    return out


def _option(spec: str, desc: str) -> tuple[Parameter, dict]:
    spec = spec.strip().strip("`")
    flags = re.findall(r"-{1,2}[A-Za-z0-9?][\w-]*", spec)
    meta_m = re.search(r"(?:[ =])(<[^>]+>|[A-Z][A-Z0-9_-]*|\{[^}]+\}|\[[^\]]+\])", spec)
    metavar = meta_m.group(1) if meta_m else None
    longs = [f for f in flags if f.startswith("--")]
    flag = longs[0] if longs else (flags[0] if flags else spec)
    name = canonical_name(flag.lstrip("-"))
    if flag.startswith("--no-") and metavar is None:
        name = canonical_name(flag[5:])
    enum = None
    if metavar and metavar.startswith("{"):
        enum = [x.strip() for x in metavar.strip("{}").split(",") if x.strip()]
    desc = desc.strip()
    default = None
    dm = _DEFAULT_IN_TEXT.search(desc)
    if dm:
        default = (dm.group(1) or dm.group(2) or "").strip() or None
    takes_value = metavar is not None
    if takes_value:
        t, f = infer_type(name, default, None)
        if metavar and not metavar.startswith("{"):
            t2, f2 = infer_type(canonical_name(metavar), default, None)
            if (t, f) == ("string", None):
                t, f = t2, f2
    else:
        t, f = "boolean", None
        default = None
    em = _ENUM_IN_TEXT.search(desc)
    if em and not enum:
        enum = re.findall(r"`([^`]+)`", em.group(1))
    if default is not None and t in ("integer", "number", "boolean"):
        from .params import BindingError, coerce
        try:
            default = coerce(default, t, name)
        except BindingError:
            pass
    p = Parameter(name=name, type=t, format=f, description=desc, default=default, required=False,
                  enum=enum, location="option", documented=bool(desc))
    meta = {"flag": flag, "flags": flags, "takes_value": takes_value}
    if flag.startswith("--no-") and not takes_value:
        meta["negated"] = True
    return p, meta


def _options_from_table(table: Table) -> list[tuple[Parameter, dict]]:
    hdr = [h.strip().strip("`*_").lower() for h in table.headers]
    ncol = _col(hdr, ("flag", "flags", "option", "options", "argument", "arguments", "name", "parameter", "switch"))
    if ncol is None:
        return []
    dcol = _col(hdr, _DESC_COLS)
    tcol = _col(hdr, _TYPE_COLS)
    defcol = _col(hdr, _DEFAULT_COLS)
    rcol = _col(hdr, _REQ_COLS)
    out = []
    for row in table.rows:
        cells = list(row) + [""] * (len(hdr) - len(row))
        spec = cells[ncol].replace("`", "").strip()
        desc = cells[dcol] if dcol is not None else ""
        if not spec:
            continue
        if spec.startswith("-"):
            p, meta = _option(spec, desc)
        else:
            pname = canonical_name(spec.strip("<>[]."))
            p = Parameter(name=pname, description=desc, location="positional", documented=True,
                          required=not spec.startswith("["))
            meta = {"positional": True}
        if tcol is not None and cells[tcol].strip():
            declared = cells[tcol].strip()
            if declared.lower() in ("flag", "bool", "boolean", "switch") and not meta.get("positional"):
                meta["takes_value"] = False
            t, f = infer_type(p.name, None, declared)
            p.type, p.format = t, f
            if t != "boolean" and not meta.get("positional"):
                meta["takes_value"] = True
        if defcol is not None and cells[defcol].strip() not in ("", "-", "\u2014", "none"):
            p.default = cells[defcol].strip().strip("`")
            if p.type in ("integer", "number", "boolean"):
                from .params import BindingError, coerce
                try:
                    p.default = coerce(p.default, p.type, p.name)
                except BindingError:
                    pass
        if rcol is not None:
            req = _truthy_required(cells[rcol], hdr[rcol])
            if req is not None:
                p.required = req
        p.documented = True
        out.append((p, meta))
    return out


def extract(doc: Document, known_commands: Iterable[str] = ()) -> ExtractResult:
    return Extractor(doc, known_commands).run()
