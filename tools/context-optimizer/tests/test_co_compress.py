from __future__ import annotations

import ast
import textwrap

from context_optimizer.chunking import ChunkOptions, chunk_source
from context_optimizer.compress import render, signatures_braces, strip_c_like, strip_python
from context_optimizer.model import CODE, FULL, SIGNATURES, STRIPPED, SUMMARY, Chunk
from context_optimizer.sources import source_from_text
from context_optimizer.tokens import HeuristicEstimator

PY_METHOD = '''    def send(self, to: str) -> None:
        """Send one email.

        Retries with backoff.
        """
        # try a few times
        for attempt in range(3):  # bounded
            self.transport.send(to)
'''


def test_strip_python_removes_comments_and_docstrings_but_stays_valid():
    out = strip_python(PY_METHOD)
    assert "#" not in out and "Send one email" not in out
    assert out.startswith("    def send(")
    ast.parse(textwrap.dedent(out))


def test_strip_python_keeps_docstring_only_bodies():
    src = 'def f():\n    """Only a docstring."""\n'
    assert "Only a docstring" in strip_python(src)


def test_signatures_python_elides_bodies_and_keeps_first_doc_line():
    src = textwrap.dedent('''
        class Mailer:
            """Sends mail.

            Long description.
            """
            retries = 3

            def send(self, to):
                for i in range(3):
                    pass

            async def close(self):
                await x()
    ''')
    c = Chunk(id="m.py#L1-12", source="m.py", kind=CODE, text=src, lang="python")
    sig = render(c, SIGNATURES)
    assert "def send(self, to):" in sig and "async def close(self):" in sig
    assert "for i in range" not in sig and "..." in sig and "retries = 3" in sig
    assert "Sends mail." in sig and "Long description" not in sig
    ast.parse(sig)


def test_strip_c_like_respects_strings_and_urls():
    src = 'const u = "http://x//y"; // trailing\n/* block\n comment */\nlet s = \'a // b\';\n'
    out = strip_c_like(src)
    assert '"http://x//y"' in out and "'a // b'" in out
    assert "trailing" not in out and "block" not in out


def test_signatures_braces_keeps_declarations_of_containers():
    src = "export class Store {\n  add(item) {\n    this.items.push(item);\n  }\n\n  size() {\n    return 1;\n  }\n}\n"
    out = signatures_braces(src)
    assert "export class Store {" in out and "  add(item) {" in out and "  size() {" in out
    assert "push" not in out and "..." in out
    fn = "function f(a) {\n  if (a) {\n    return 1;\n  }\n}\n"
    out = signatures_braces(fn)
    assert out.splitlines()[0] == "function f(a) {" and "return" not in out


def test_levels_are_monotone_in_tokens_for_every_example_chunk(project_chunks):
    est = HeuristicEstimator()
    for c in project_chunks:
        toks = [est.count(render(c, lv)) for lv in (FULL, STRIPPED, SIGNATURES, SUMMARY)]
        # rendering never grows the text; token counts follow within rounding of the estimator
        texts = [render(c, lv) for lv in (FULL, STRIPPED, SIGNATURES, SUMMARY)]
        assert all(len(texts[i + 1]) <= len(texts[i]) for i in range(3)), c.id
        assert toks[3] <= toks[0], c.id


def test_summary_lines_are_single_line_and_informative(project_chunks):
    by_id = {c.id: c for c in project_chunks}
    s = render(by_id["billing/tax.py#L17-22"], SUMMARY)
    assert "\n" not in s and s.startswith("# def tax_rate_for(") and "Return the tax rate" in s
    log = next(c for c in project_chunks if c.source == "logs/app.log" and c.meta["errors"])
    assert "error line" in render(log, SUMMARY)
    doc = next(c for c in project_chunks if c.title.endswith("Configuration"))
    assert render(doc, SUMMARY).startswith("Billing service > Configuration:")


def test_doc_and_log_compression():
    md = "# T\n\nFirst sentence here. Second sentence.\n\n```bash\nrun a\nrun b\n```\n\n- item one\n<!-- hidden -->\n[link](http://x)\n"
    c = chunk_source(source_from_text(md, "d.md"))[0]
    stripped = render(c, STRIPPED)
    assert "hidden" not in stripped and "http://x" not in stripped and "link" in stripped
    sig = render(c, SIGNATURES)
    assert "Second sentence" not in sig and "First sentence here." in sig and "run a" not in sig
    log = "\n".join([f"INFO tick {i}" for i in range(8)] + ["ERROR boom", "INFO tick 9"])
    lc = chunk_source(source_from_text(log, "x.log"), ChunkOptions(log_window=100))
    joined = "\n".join(render(c, STRIPPED) for c in lc)
    assert "similar lines" in joined and "ERROR boom" in joined and "INFO tick 5" not in joined


def test_strip_python_preserves_one_line_def_with_docstring():
    src = 'def f(): """doc"""; return 1\n'
    out = strip_python(src)
    ast.parse(out)
    assert "def f()" in out and "return 1" in out


def test_chat_compression_without_role_prefix():
    c = Chunk(id="c#1", source="c", kind="chat", text="Just plain chat text. Second sentence.")
    assert not render(c, SIGNATURES).endswith("] ")
    assert "Just plain chat text." in render(c, SUMMARY)
