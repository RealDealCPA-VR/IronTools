from __future__ import annotations

import json
import textwrap

from context_optimizer.chunking import ChunkOptions, chunk_source, _brace_depths
from context_optimizer.sources import detect_kind, load_sources, source_from_text
from context_optimizer.model import CHAT, CODE, DOC, LOG, TOOL, TRACE

PY = textwrap.dedent('''
    """Module doc."""
    import os
    from .tax import apply_tax, TAX_RATES

    LIMIT = 3


    # helper comment
    def total(amount, region):
        """Total with tax."""
        return apply_tax(amount, region)


    @decorator
    class Big:
        """A big class."""
        rate = TAX_RATES["x"]

        def one(self):
            return os.path.join("a", "b")

        def two(self):
            return self.one()


    if __name__ == "__main__":
        print(total(1, "x"))
''')


def by_title(chunks):
    return {c.title: c for c in chunks}


def test_python_chunks_functions_classes_and_header():
    chunks = chunk_source(source_from_text(PY, "pkg/m.py"))
    titles = [c.title for c in chunks]
    assert titles[0] == "module header"
    hdr = chunks[0]
    assert hdr.start_line == 1 and "LIMIT" in hdr.defines and hdr.meta["doc"] == "Module doc."
    fn = next(c for c in chunks if c.symbol == "total")
    assert fn.title == "def total(amount, region)"
    assert fn.text.startswith("# helper comment")          # leading comment belongs to the function
    assert fn.meta["imports"] == ["from .tax import apply_tax, TAX_RATES"]
    assert "apply_tax" in fn.uses and "amount" not in fn.uses  # parameters are not dependencies
    big = next(c for c in chunks if c.symbol == "Big")
    assert big.text.lstrip().startswith("@decorator")
    assert {"Big.one", "Big.two"} <= set(big.defines)
    main = chunks[-1]
    assert main.title.startswith('if __name__') and main.meta["role"] == "module-code"
    assert all(c.id == f"pkg/m.py#L{c.start_line}-{c.end_line}" for c in chunks)


def test_large_python_class_splits_into_methods_with_header_companion():
    chunks = chunk_source(source_from_text(PY, "pkg/m.py"), ChunkOptions(max_tokens=30))
    header = next(c for c in chunks if c.meta.get("role") == "class-header")
    methods = [c for c in chunks if c.meta.get("role") == "method"]
    assert [m.symbol for m in methods] == ["Big.one", "Big.two"]
    assert all(m.companions == [header.id] for m in methods)
    assert "rate = " in header.text and "def one" not in header.text
    assert methods[0].meta["imports"] == ["import os"]


def test_python_syntax_error_falls_back_to_brace_chunker():
    chunks = chunk_source(source_from_text("def broken(:\n    pass\n\nx = 1\n", "bad.py"))
    assert chunks and all(c.kind == CODE for c in chunks)


JS = '''import { formatCurrency } from './format.js';

const URL = "https://x/{not-a-brace}";

// Load an invoice.
export async function getInvoice(id) {
  const s = `${id} {}`;
  if (id) {
    return fetch(URL + s);
  }
}

export class Store {
  constructor() { this.items = []; }

  add(item) {
    this.items.push(formatCurrency(item));
  }
}
'''


def test_brace_depths_ignore_strings_comments_and_templates():
    depths = _brace_depths(JS)
    lines = JS.split("\n")
    assert depths[lines.index("// Load an invoice.")] == 0
    assert depths[lines.index("export class Store {")] == 0
    assert depths[lines.index("  add(item) {")] == 1


def test_brace_chunker_splits_top_level_declarations():
    chunks = chunk_source(source_from_text(JS, "web/api.js"))
    names = [c.symbol for c in chunks]
    assert "getInvoice" in names and "Store" in names
    get = next(c for c in chunks if c.symbol == "getInvoice")
    assert get.text.startswith("// Load an invoice.")
    assert get.meta["imports"] == [] or "formatCurrency" not in get.text
    store = next(c for c in chunks if c.symbol == "Store")
    assert store.meta["imports"] == ["import { formatCurrency } from './format.js';"]
    assert chunks[0].meta["role"] == "header"


def test_markdown_sections_with_heading_paths_and_fences():
    md = "# Guide\nintro\n\n## Install\n```bash\n# not a heading\npip install x\n```\n\n## Usage\nrun it\n\nSetext\n------\nbody\n"
    chunks = chunk_source(source_from_text(md, "docs/g.md"))
    assert [c.title for c in chunks] == ["Guide", "Guide > Install", "Guide > Usage", "Guide > Setext"]
    assert "# not a heading" in chunks[1].text
    assert all(c.kind == DOC for c in chunks)


def test_large_markdown_section_splits_by_paragraph():
    md = "# Big\n\n" + "\n\n".join(f"Paragraph {i} " + "word " * 60 for i in range(6))
    chunks = chunk_source(source_from_text(md, "big.md"), ChunkOptions(max_tokens=120))
    assert len(chunks) > 2 and chunks[1].title.startswith("Big (part")


def test_rst_sections():
    rst = "Title\n=====\n\nintro\n\nSection\n-------\nbody text\n"
    chunks = chunk_source(source_from_text(rst, "a.rst"))
    assert [c.title for c in chunks] == ["Title", "Section"]


def test_chat_turns_and_recency():
    data = json.dumps([{"role": "user", "content": "hi"}, {"role": "assistant", "content": [{"type": "text", "text": "hello"}]}])
    src = source_from_text(data, "chat.json")
    assert src.kind == CHAT
    chunks = chunk_source(src)
    assert [c.id for c in chunks] == ["chat.json#turn-1", "chat.json#turn-2"]
    assert chunks[1].text == "[assistant] hello" and chunks[1].recency == 1.0


def test_log_windows_isolate_error_incidents():
    lines = [f"2026-01-01 10:00:{i:02d} INFO ok {i}" for i in range(30)]
    lines[12:12] = ["2026-01-01 10:00:12 ERROR boom", "Traceback (most recent call last):", '  File "x.py", line 1',
                    "ValueError: bad"]
    chunks = chunk_source(source_from_text("\n".join(lines), "app.log"), ChunkOptions(log_window=10))
    assert all(c.kind == LOG for c in chunks)
    err = [c for c in chunks if c.meta["errors"]]
    assert len(err) == 1 and "ValueError: bad" in err[0].text and "ERROR boom" in err[0].text
    assert err[0].end_line - err[0].start_line <= 5


def test_tool_outputs_and_traces():
    tool = source_from_text(json.dumps({"tool": "pytest", "args": {"k": "x"}, "output": "1 failed"}), "out.json")
    assert tool.kind == TOOL
    c = chunk_source(tool)[0]
    assert c.text.startswith('$ pytest {"k": "x"}') and c.meta["errors"] == 1
    events = [
        {"v": 1, "run_id": "r", "seq": 0, "ts": 0, "type": "run_start", "data": {"goal": "g"}},
        {"v": 1, "run_id": "r", "seq": 1, "ts": 0, "type": "tool_call", "span_id": "s", "data": {"tool": "ls", "args": {}}},
        {"v": 1, "run_id": "r", "seq": 2, "ts": 0, "type": "tool_result", "span_id": "s", "data": {"ok": False, "error": "nope"}},
        {"v": 1, "run_id": "r", "seq": 3, "ts": 0, "type": "mystery", "data": {}},
        {"v": 1, "run_id": "r", "seq": 4, "ts": 0, "type": "run_end", "data": {"status": "failure"}},
    ]
    tr = source_from_text("\n".join(json.dumps(e) for e in events), "run.jsonl")
    assert tr.kind == TRACE
    chunks = chunk_source(tr)
    assert [c.id for c in chunks] == ["run.jsonl#seq-0-0", "run.jsonl#seq-1-2", "run.jsonl#seq-3-3", "run.jsonl#seq-4-4"]
    assert chunks[1].uses == ["ls"] and chunks[1].meta["errors"] == 1 and "FAILED error: nope" in chunks[1].text
    assert "mystery" in chunks[2].text  # unknown event types are kept, not rejected


def test_detect_kind_and_directory_loading(project_dir):
    from pathlib import Path

    assert detect_kind(Path("a.py"), "")[0] == CODE
    assert detect_kind(Path("a.md"), "")[0] == DOC
    assert detect_kind(Path("a.log"), "")[0] == LOG
    assert detect_kind(Path("data.json"), '{"a": 1}')[0] == CODE
    sources = load_sources([project_dir])
    kinds = {s.path: s.kind for s in sources}
    assert kinds["billing/tax.py"] == CODE and kinds["history/chat.json"] == CHAT
    assert kinds["traces/run1.jsonl"] == TRACE and kinds["outputs/pytest.json"] == TOOL
    assert kinds["logs/app.log"] == LOG and kinds["docs/README.md"] == DOC


def test_missing_source_raises(workdir):
    import pytest

    with pytest.raises(FileNotFoundError):
        load_sources([workdir / "nope"])


def test_truncated_irontrace_and_utf8_bom_handled_gracefully(workdir):
    events = [
        {"v": 1, "run_id": "r1", "seq": 0, "ts": 1.0, "type": "run_start", "data": {"goal": "g"}},
        {"v": 1, "run_id": "r1", "seq": 1, "ts": 1.1, "type": "tool_call", "span_id": "s1", "data": {"tool": "run", "args": {}}},
    ]
    truncated = "\ufeff" + "\n".join(json.dumps(e) for e in events) + '\n{"v":1,"run_id":"r1","seq":2,"trun'
    f = workdir / "crashed.jsonl"
    f.write_bytes(truncated.encode("utf-8"))
    sources = load_sources([f], base=workdir)
    assert len(sources) == 1 and sources[0].kind == TRACE
    chunks = chunk_source(sources[0])
    assert [c.id for c in chunks] == ["crashed.jsonl#seq-0-0", "crashed.jsonl#seq-1-1"]
    mem = source_from_text(truncated, "mem.jsonl")
    assert mem.kind == TRACE and len(chunk_source(mem)) == 2


def test_python_chunking_edge_cases():
    # Empty python file yields no chunks
    assert chunk_source(source_from_text("   \n\n", "empty.py")) == []
    # Line-1 comment before def is attached; function-local imports do not leak to sibling functions
    code = "# top helper\ndef alpha():\n    import json\n    return json.dumps({})\n\n\ndef beta(json_data):\n    return json_data\n"
    chunks = chunk_source(source_from_text(code, "m.py"))
    alpha = next(c for c in chunks if c.symbol == "alpha")
    beta = next(c for c in chunks if c.symbol == "beta")
    assert alpha.start_line == 1 and alpha.text.startswith("# top helper")
    assert beta.meta["imports"] == []
    # Large class without methods stays a whole class chunk
    big_attrs = "class Config:\n" + "\n".join(f"    KEY_{i} = 'value_{i}_long_constant'" for i in range(40)) + "\n"
    cls_chunks = chunk_source(source_from_text(big_attrs, "cfg.py"), ChunkOptions(max_tokens=30))
    assert len(cls_chunks) == 1 and cls_chunks[0].meta["role"] == "class"


def test_brace_depths_with_multiline_escaped_string():
    js = 'const s = "line1 \\\nline2";\n\nexport function greet() {\n  return s;\n}\n'
    depths = _brace_depths(js)
    assert len(depths) == len(js.split("\n"))
    chunks = chunk_source(source_from_text(js, "a.js"))
    assert any(c.symbol == "greet" for c in chunks)


def test_trace_missing_seq_and_null_tool():
    raw = '\n'.join([
        json.dumps({"v": 1, "run_id": "r", "seq": 0, "type": "run_start", "data": {"goal": "x"}}),
        json.dumps({"v": 1, "run_id": "r", "seq": None, "type": "tool_call", "data": {"tool": None}}),
    ])
    src = source_from_text(raw, "weird.jsonl", kind=TRACE)
    chunks = chunk_source(src)
    assert chunks and all("None" not in c.uses for c in chunks)
