from __future__ import annotations

from knowledge_compiler.doctree import Admonition, CodeBlock, ListBlock, Paragraph, Quote, Table
from knowledge_compiler.parsers import detect_format, parse_text

MD = """\
# Title

Intro paragraph
spanning two lines.

## Install

1. First step:

   ```bash
   pip install thing
   ```

2. Second step with `inline` code.
   - nested bullet
3. Third

| Name | Value |
|------|-------|
| a    | 1     |
| b \\| c | 2 |

> **Warning:** careful
> second line

> [!NOTE]
> GitHub style note

!!! danger "Heads up"
    MkDocs admonition body

Setext Heading
--------------

~~~python
print("tilde fence")
~~~

    indented code
"""


def test_markdown_sections_and_tree():
    doc = parse_text(MD, "markdown", "x.md")
    titles = [s.title for s in doc.sections()]
    assert titles == ["", "Title", "Install", "Setext Heading"]
    install = [s for s in doc.sections() if s.title == "Install"][0]
    assert install.level == 2
    assert install.path() == ["Title", "Install"]
    assert doc.title == "Title"


def test_markdown_lists_with_nested_code():
    doc = parse_text(MD)
    install = [s for s in doc.sections() if s.title == "Install"][0]
    lists = [b for b in install.blocks if isinstance(b, ListBlock)]
    assert lists and lists[0].ordered
    items = lists[0].items
    assert [i.number for i in items] == [1, 2, 3]
    code = [b for b in items[0].blocks if isinstance(b, CodeBlock)]
    assert code[0].lang == "bash" and code[0].code == "pip install thing"
    nested = [b for b in items[1].blocks if isinstance(b, ListBlock)]
    assert nested and not nested[0].ordered and nested[0].items[0].text == "nested bullet"


def test_markdown_table_and_escaped_pipe():
    doc = parse_text(MD)
    install = [s for s in doc.sections() if s.title == "Install"][0]
    table = [b for b in install.blocks if isinstance(b, Table)][0]
    assert table.headers == ["Name", "Value"]
    assert table.rows[1][0] == "b | c"
    assert table.records()[0] == {"name": "a", "value": "1"}


def test_markdown_admonitions():
    doc = parse_text(MD)
    install = [s for s in doc.sections() if s.title == "Install"][0]
    adm = [b for b in install.blocks if isinstance(b, Admonition)]
    kinds = [a.kind for a in adm]
    assert kinds == ["warning", "note", "danger"]
    assert "careful" in adm[0].text and "second line" in adm[0].text
    assert "GitHub style note" in adm[1].text
    assert "MkDocs admonition body" in adm[2].text and "Heads up" in adm[2].text


def test_markdown_fences_and_indented_code():
    doc = parse_text(MD)
    sec = [s for s in doc.sections() if s.title == "Setext Heading"][0]
    codes = [b for b in sec.blocks if isinstance(b, CodeBlock)]
    assert codes[0].lang == "python" and "tilde fence" in codes[0].code
    assert codes[1].lang == "" and codes[1].code == "indented code"


def test_heading_inside_fence_is_not_a_heading():
    doc = parse_text("# A\n\n```bash\n# not a heading\necho hi\n```\n")
    assert [s.title for s in doc.sections() if s.level] == ["A"]


def test_paragraph_warning_prefix_and_plain_note_sentence():
    doc = parse_text("# A\n\nWarning: this deletes data.\n\nNote that this is prose.\n")
    sec = doc.root.children[0]
    assert isinstance(sec.blocks[0], Admonition) and sec.blocks[0].kind == "warning"
    assert isinstance(sec.blocks[1], Paragraph)


def test_plain_quote():
    doc = parse_text("# A\n\n> just a quote\n")
    assert isinstance(doc.root.children[0].blocks[0], Quote)


RST = """\
=====
Guide
=====

Setup
=====

.. note:: Read this first.

#. Run the tool:

   .. code-block:: bash

      tool --version

#. Then check ``output``::

      literal block

=====  =====
Name   Value
=====  =====
a      1
b      2
=====  =====

Sub
---

.. warning::

   Dangerous stuff.
"""


def test_rst_parser():
    doc = parse_text(RST, "rst", "g.rst")
    titles = [(s.title, s.level) for s in doc.sections() if s.level]
    assert titles == [("Guide", 1), ("Setup", 2), ("Sub", 3)]
    setup = [s for s in doc.sections() if s.title == "Setup"][0]
    assert isinstance(setup.blocks[0], Admonition) and setup.blocks[0].kind == "note"
    lst = [b for b in setup.blocks if isinstance(b, ListBlock)][0]
    assert lst.ordered and len(lst.items) == 2
    code = [b for b in lst.items[0].blocks if isinstance(b, CodeBlock)][0]
    assert code.lang == "bash" and code.code == "tool --version"
    assert "`output`" in lst.items[1].text
    lit = [b for b in lst.items[1].blocks if isinstance(b, CodeBlock)]
    assert lit and lit[0].code == "literal block"
    table = [b for b in setup.blocks if isinstance(b, Table)][0]
    assert table.headers == ["Name", "Value"] and table.rows == [["a", "1"], ["b", "2"]]
    sub = [s for s in doc.sections() if s.title == "Sub"][0]
    assert isinstance(sub.blocks[0], Admonition) and sub.blocks[0].kind == "warning"


TXT = """\
DEPLOYMENT

Steps:
1. Check python
   $ python --version
2. Done
"""


def test_text_parser_headings_steps_and_prompts():
    doc = parse_text(TXT, "text", "d.txt")
    assert doc.format == "text"
    titles = [s.title for s in doc.sections() if s.level]
    assert "Deployment" in titles and "Steps" in titles
    steps = [s for s in doc.sections() if s.title == "Steps"][0]
    lst = [b for b in steps.blocks if isinstance(b, ListBlock)][0]
    code = [b for b in lst.items[0].blocks if isinstance(b, CodeBlock)][0]
    assert code.lang == "console" and "$ python --version" in code.code


def test_detect_format():
    assert detect_format("a.md") == "markdown"
    assert detect_format("a.rst") == "rst"
    assert detect_format("a.txt") == "text"


def test_utf8_bom_and_indent_with_internal_tabs():
    from knowledge_compiler.parsers import _indent

    doc = parse_text("\ufeff# Heading\n\n1. Step\n", "markdown", "bom.md")
    assert doc.title == "Heading"
    assert _indent("    foo\t\tbar") == 4
    assert _indent("\tfoo\tbar") == 4
    # ragged RST grid table does not crash
    ragged = "+---+---+\n| a | b |\n+===+===+\n| 1 |\n+---+---+\n"
    rst_doc = parse_text(ragged, "rst", "t.rst")
    assert any(isinstance(b, Table) for b in rst_doc.root.blocks)
