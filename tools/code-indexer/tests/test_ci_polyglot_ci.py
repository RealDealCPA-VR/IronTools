"""Tests for .gitignore support, Go/Rust/Java/C# polyglot parsing, SQLite WAL, and CI formats."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from code_indexer import (
    REPORT_FORMATS,
    CodeIndex,
    GitIgnoreMatcher,
    Graph,
    Searcher,
    format_cycles,
    format_dead,
    parse_csharp,
    parse_go,
    parse_java,
    parse_polyglot,
    parse_rust,
    tree_sitter_available,
)
from code_indexer.indexer import iter_source_files, lang_for

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


def _cli(*args: str, db: Path, check: bool = True, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env.pop("CODE_INDEXER_DB", None)
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(
        [sys.executable, "-m", "code_indexer", *args, "--db", str(db)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=60,
    )
    if check and proc.returncode != 0:
        raise AssertionError(f"exit {proc.returncode}\nstdout:{proc.stdout}\nstderr:{proc.stderr}")
    return proc


# ========================================================================================
# 1. .gitignore awareness
# ========================================================================================

def test_gitignore_matcher_edge_cases(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / "dist").mkdir(parents=True)
    (repo / "sub" / "nested").mkdir(parents=True)
    (repo / ".git" / "info").mkdir(parents=True)

    (repo / ".gitignore").write_text(
        "\n".join([
            "# top comment",
            "*.gen.py",
            "!important.gen.py",
            "dist/",
            "/root_only.py",
            "**/scratch/**",
            "trailing_space.py   ",
            r"\#hashfile.py",
            "",
        ]),
        encoding="utf-8",
    )
    (repo / "sub" / ".gitignore").write_text(
        "\n".join([
            "!sub_keep.gen.py",
            "local_only.py",
        ]),
        encoding="utf-8",
    )
    (repo / ".git" / "info" / "exclude").write_text("secret_info.py\n", encoding="utf-8")

    m = GitIgnoreMatcher(repo)
    assert m.is_ignored("auto.gen.py", is_dir=False) is True
    assert m.is_ignored("important.gen.py", is_dir=False) is False
    assert m.is_ignored("dist", is_dir=True) is True
    assert m.is_ignored("dist/bundle.js", is_dir=False) is True
    assert m.is_ignored("dist", is_dir=False) is False  # dir-only rule
    assert m.is_ignored("root_only.py", is_dir=False) is True
    assert m.is_ignored("sub/root_only.py", is_dir=False) is False  # rooted at /
    assert m.is_ignored("a/scratch/x.py", is_dir=False) is True
    assert m.is_ignored("trailing_space.py", is_dir=False) is True
    assert m.is_ignored("#hashfile.py", is_dir=False) is True
    assert m.is_ignored("secret_info.py", is_dir=False) is True
    # Nested .gitignore rules
    assert m.is_ignored("sub/other.gen.py", is_dir=False) is True
    assert m.is_ignored("sub/sub_keep.gen.py", is_dir=False) is False
    assert m.is_ignored("sub/local_only.py", is_dir=False) is True
    assert m.is_ignored("local_only.py", is_dir=False) is False


def test_indexer_respects_gitignore_and_no_gitignore_flag(make_repo, workdir):
    root = make_repo("gi_repo", {
        ".gitignore": "# generated code\ngenerated/\n*.gen.py\n!important.gen.py\n/top_skip.py\n",
        "keep.py": "def keep():\n    return 1\n",
        "skip.gen.py": "def skip_gen():\n    return 2\n",
        "important.gen.py": "def important_gen():\n    return 3\n",
        "top_skip.py": "def top_skip():\n    return 4\n",
        "generated/auto.py": "def auto_gen():\n    return 5\n",
        "sub/.gitignore": "local_skip.py\n!nested_keep.gen.py\n",
        "sub/top_skip.py": "def sub_top_keep():\n    return 6\n",
        "sub/local_skip.py": "def local_skip():\n    return 7\n",
        "sub/nested_keep.gen.py": "def nested_keep():\n    return 8\n",
    })

    # Respects .gitignore by default
    rels = [p.relative_to(root).as_posix() for p in iter_source_files(root)]
    assert rels == ["important.gen.py", "keep.py", "sub/nested_keep.gen.py", "sub/top_skip.py"]

    # respect_gitignore=False includes all
    all_rels = [p.relative_to(root).as_posix() for p in iter_source_files(root, respect_gitignore=False)]
    assert "generated/auto.py" in all_rels
    assert "skip.gen.py" in all_rels
    assert "top_skip.py" in all_rels
    assert "sub/local_skip.py" in all_rels

    # CLI default vs --no-gitignore
    db1 = workdir / "gi_default.db"
    _cli("index", str(root), db=db1)
    with CodeIndex(db1, read_only=True) as idx:
        paths = sorted(r[0] for r in idx.conn.execute("SELECT path FROM file"))
    assert paths == ["important.gen.py", "keep.py", "sub/nested_keep.gen.py", "sub/top_skip.py"]

    db2 = workdir / "gi_off.db"
    _cli("index", str(root), "--no-gitignore", db=db2)
    with CodeIndex(db2, read_only=True) as idx:
        paths_off = sorted(r[0] for r in idx.conn.execute("SELECT path FROM file"))
    assert "generated/auto.py" in paths_off and "skip.gen.py" in paths_off and "sub/local_skip.py" in paths_off


# ========================================================================================
# 2. Polyglot parsers: Go, Rust, Java, C#
# ========================================================================================

def test_go_parser_symbols_comments_strings_and_calls():
    src = '''package store

import (
    "fmt"
    p "github.com/acme/shop/pricing"
    _ "net/http/pprof"
)

// Fake comment: func NotAFunc() { fakeCall() }
/* Block comment:
   type FakeStruct struct {}
   func AlsoFake() {}
*/

// BaseStore holds common storage metadata.
type BaseStore struct {
    ID string `json:"id"`
}

// InventoryStore manages items.
type InventoryStore struct {
    BaseStore
    Note string
}

type Pricer interface {
    Price(code string) int
}

type Money int64

// AddItem inserts an item and logs the raw template.
func (s *InventoryStore) AddItem(code string, qty int) int {
    raw := `func InsideRawString() { rawFakeCall() }`
    quoted := "func InsideQuoted() { quotedFakeCall() }"
    _ = raw + quoted
    fmt.Println(code)
    return s.helper(qty) + p.RoundCents(qty)
}

func (s *InventoryStore) helper(n int) int {
    return n * 2
}

func MapSlice[T any](items []T) int {
    return len(items)
}
'''
    fi = parse_go(src, "pkg/store/store.go")
    assert fi.lang == "go"
    assert fi.module == "pkg/store"
    assert [i.module for i in fi.imports] == ["fmt", "github.com/acme/shop/pricing", "net/http/pprof"]
    assert {i.module: i.alias for i in fi.imports} == {
        "fmt": "fmt",
        "github.com/acme/shop/pricing": "p",
        "net/http/pprof": None,
    }

    by_qual = {s.qualname: s for s in fi.symbols if s.kind != "module"}
    assert set(by_qual) == {
        "BaseStore", "InventoryStore", "Pricer", "Pricer.Price", "Money",
        "InventoryStore.AddItem", "InventoryStore.helper", "MapSlice",
    }
    assert by_qual["InventoryStore"].kind == "struct"
    assert by_qual["InventoryStore"].bases == ["BaseStore"]
    assert by_qual["Pricer"].kind == "interface"
    assert by_qual["Pricer.Price"].parent == "Pricer"
    assert by_qual["InventoryStore.AddItem"].exported is True
    assert by_qual["InventoryStore.helper"].exported is False
    assert "AddItem inserts an item" in by_qual["InventoryStore.AddItem"].docstring

    # No false positives from comments or strings
    assert "NotAFunc" not in by_qual
    assert "FakeStruct" not in by_qual
    assert "InsideRawString" not in by_qual
    assert "InsideQuoted" not in by_qual

    call_names = {(r.scope, r.name) for r in fi.refs if r.kind == "call"}
    assert ("InventoryStore.AddItem", "self.helper") in call_names
    assert ("InventoryStore.AddItem", "p.RoundCents") in call_names
    assert ("InventoryStore.AddItem", "fmt.Println") in call_names
    assert not any("Fake" in r.name or "fake" in r.name for r in fi.refs)


def test_rust_parser_lifetimes_raw_strings_nested_comments_and_impls():
    src = r'''//! Cart module
use crate::pricing::{apply_discount, round_cents as rc};
use std::collections::HashMap;
mod helper;

/* outer comment
   /* nested comment: fn fake_nested() { nope(); } */
   struct StillComment {}
*/

/// Trait for priceable items.
pub trait Priceable: Clone {
    fn total(&self) -> i64;
}

#[derive(Debug, Clone)]
pub struct Cart<'a> {
    pub label: &'a str,
    pub total_cents: i64,
}

pub enum Currency {
    Usd,
    Eur,
}

impl<'a> Cart<'a> {
    pub fn new(label: &'a str) -> Self {
        let ch = 'x';
        let esc = '\'';
        let raw = r#"fn fake_in_raw() { bogus_call(); }"#;
        let _ = (ch, esc, raw);
        Self { label, total_cents: 0 }
    }

    pub async fn checkout(&self, coupon: &'a str) -> i64 {
        let sub = self.subtotal();
        let d = apply_discount(sub, coupon);
        rc(d)
    }

    fn subtotal(&self) -> i64 {
        self.total_cents
    }
}

impl<'a> Priceable for Cart<'a> {
    fn total(&self) -> i64 {
        self.subtotal()
    }
}

pub fn quick_cart<'a>(label: &'a str) -> Cart<'a> {
    Cart::new(label)
}
'''
    fi = parse_rust(src, "src/cart.rs")
    assert fi.lang == "rust"
    assert fi.module == "cart"
    imp_tuples = {(i.module, i.name, i.alias, i.kind) for i in fi.imports}
    assert ("pricing", "apply_discount", "apply_discount", "rust_use") in imp_tuples
    assert ("pricing", "round_cents", "rc", "rust_use") in imp_tuples
    assert ("cart.helper", None, "helper", "rust_mod") in imp_tuples

    by_qual = {s.qualname: s for s in fi.symbols if s.kind != "module"}
    assert "Priceable" in by_qual and by_qual["Priceable"].kind == "trait"
    assert "Cart" in by_qual and by_qual["Cart"].kind == "struct"
    assert "Priceable" in by_qual["Cart"].bases
    assert "Currency" in by_qual and by_qual["Currency"].kind == "enum"
    assert by_qual["Cart.checkout"].is_async is True
    assert by_qual["Cart.checkout"].exported is True
    assert by_qual["Cart.subtotal"].exported is False
    assert "derive(Debug, Clone)" in by_qual["Cart"].decorators[0]

    # Zero false positives from nested block comments or raw strings
    assert "fake_nested" not in by_qual
    assert "StillComment" not in by_qual
    assert "fake_in_raw" not in by_qual

    calls = {(r.scope, r.name) for r in fi.refs if r.kind == "call"}
    assert ("Cart.checkout", "self.subtotal") in calls
    assert ("Cart.checkout", "apply_discount") in calls
    assert ("Cart.checkout", "rc") in calls
    assert ("quick_cart", "Cart.new") in calls
    assert not any("bogus" in r.name or "nope" in r.name for r in fi.refs)


def test_java_parser_classes_annotations_textblocks_and_calls():
    src = '''package com.acme.shop;

import com.acme.pricing.Calculator;
import static com.acme.pricing.MathUtil.roundCents;

/** Service handling order checkouts. */
@Service("orders")
public class OrderService extends BaseService implements Auditable {
    private final Calculator calc;

    public OrderService(Calculator calc) {
        this.calc = calc;
    }

    @Override
    public int checkout(int amount) {
        String block = """
            public void fakeMethod() { fakeCall(); }
            """;
        // private void commentedOut() { badCall(); }
        Calculator local = new Calculator();
        int subtotal = local.compute(amount);
        int saved = super.audit(subtotal);
        return roundCents(this.finalizeTotal(saved));
    }

    private int finalizeTotal(int v) {
        return v;
    }

    public static class InnerSummary {
        public String describe() {
            return "ok";
        }
    }
}
'''
    fi = parse_java(src, "src/com/acme/shop/OrderService.java")
    assert fi.lang == "java"
    assert fi.module == "com.acme.shop.OrderService"
    assert {(i.module, i.name, i.kind) for i in fi.imports} == {
        ("com.acme.pricing", "Calculator", "java_import"),
        ("com.acme.pricing.MathUtil", "roundCents", "java_static"),
    }

    by_qual = {s.qualname: s for s in fi.symbols if s.kind != "module"}
    assert "OrderService" in by_qual
    assert by_qual["OrderService"].bases == ["BaseService", "Auditable"]
    assert by_qual["OrderService"].decorators == ["Service('orders')"]
    assert "OrderService.checkout" in by_qual
    assert by_qual["OrderService.checkout"].exported is True
    assert by_qual["OrderService.finalizeTotal"].exported is False
    assert "OrderService.InnerSummary.describe" in by_qual
    assert "OrderService.fakeMethod" not in by_qual
    assert "OrderService.commentedOut" not in by_qual

    calls = {(r.scope, r.kind, r.name) for r in fi.refs}
    assert ("OrderService.checkout", "new", "Calculator") in calls
    assert ("OrderService.checkout", "call", "Calculator.compute") in calls
    assert ("OrderService.checkout", "call", "super.audit") in calls
    assert ("OrderService.checkout", "call", "self.finalizeTotal") in calls
    assert ("OrderService.checkout", "call", "roundCents") in calls
    assert not any("fake" in r.name or "badCall" in r.name for r in fi.refs)


def test_csharp_parser_namespaces_verbatim_strings_async_and_expr_bodies():
    src = '''#region Imports
using System;
using Acme.Pricing;
using Calc = Acme.Pricing.Calculator;
#endregion

namespace Acme.Shop;

/// Checkout service for Acme Shop.
[ApiController]
public class CheckoutService : BaseService, ICheckout
{
    public async Task<int> ProcessAsync(int amount)
    {
        var verb = @"public void FakeInVerbatim() { ""FakeCall()""; }";
        var raw = """
            public class FakeRawClass { void Nope() {} }
            """;
        var calc = new Calculator();
        var sub = calc.Compute(amount);
        base.Record(sub);
        return this.Normalize(sub);
    }

    private int Normalize(int x) => Math.Max(0, x);
}

public record Money(int Cents, string Currency);
'''
    fi = parse_csharp(src, "Shop/CheckoutService.cs")
    assert fi.lang == "csharp"
    assert fi.module == "Acme.Shop.CheckoutService"
    assert {(i.module, i.name, i.alias, i.kind) for i in fi.imports} >= {
        ("Acme.Pricing", "*", None, "csharp_using"),
        ("Acme.Pricing", "Calculator", "Calc", "csharp_using_alias"),
    }

    by_qual = {s.qualname: s for s in fi.symbols if s.kind != "module"}
    assert "CheckoutService" in by_qual
    assert by_qual["CheckoutService"].bases == ["BaseService", "ICheckout"]
    assert by_qual["CheckoutService"].decorators == ["ApiController"]
    assert by_qual["CheckoutService.ProcessAsync"].is_async is True
    assert by_qual["CheckoutService.ProcessAsync"].exported is True
    assert by_qual["CheckoutService.Normalize"].exported is False
    assert "Money" in by_qual
    assert "FakeRawClass" not in by_qual
    assert "CheckoutService.FakeInVerbatim" not in by_qual

    calls = {(r.scope, r.kind, r.name) for r in fi.refs}
    assert ("CheckoutService.ProcessAsync", "new", "Calculator") in calls
    assert ("CheckoutService.ProcessAsync", "call", "Calculator.Compute") in calls
    assert ("CheckoutService.ProcessAsync", "call", "super.Record") in calls
    assert ("CheckoutService.ProcessAsync", "call", "self.Normalize") in calls
    assert ("CheckoutService.Normalize", "call", "Math.Max") in calls
    assert not any("Fake" in r.name or "Nope" in r.name for r in fi.refs)


def test_polyglot_unicode_malformed_and_lazy_tree_sitter_fallback():
    # Unicode files
    go_u = 'package café\n// Compute café — € total.\nfunc CaféPrice(x int) int { return x }\n'
    rs_u = '/// Compute café — € total.\npub fn café_price(x: i64) -> i64 { x }\n'
    java_u = 'package demo;\npublic class Café { public int prix() { return 1; } }\n'
    cs_u = 'namespace Demo;\npublic class Café { public int Prix() => 1; }\n'
    assert any(s.name == "CaféPrice" for s in parse_go(go_u, "café.go").symbols)
    assert any(s.name == "café_price" for s in parse_rust(rs_u, "café.rs").symbols)
    assert any(s.name == "Café" for s in parse_java(java_u, "Café.java").symbols)
    assert any(s.name == "Café" for s in parse_csharp(cs_u, "Café.cs").symbols)

    # Malformed / truncated / empty inputs never crash
    for ext, broken in [
        (".go", "package x\nfunc Broken(a int {\n  s := `unterminated raw\n"),
        (".rs", "pub fn broken<'a>(x: &'a str {\n  let s = r###\"unterminated\n"),
        (".java", "public class Broken {\n  public void m( { String s = \"\"\"unterminated"),
        (".cs", "namespace X { public class Broken { void M() { var s = @\"unterminated"),
        (".go", ""),
        (".rs", ""),
        (".java", ""),
        (".cs", ""),
    ]:
        fi = parse_polyglot(broken, f"broken{ext}")
        assert fi.lang == lang_for(f"broken{ext}")

    # Optional tree-sitter hook is strictly lazy and falls back cleanly
    assert isinstance(tree_sitter_available(), bool)
    fi_fb = parse_polyglot("package p\nfunc Hello() {}\n", "p.go", use_tree_sitter=True)
    assert any(s.name == "Hello" for s in fi_fb.symbols)


def test_polyglot_full_index_resolution_search_cycles_and_dead(make_repo, workdir):
    go_repo = make_repo("goapp", {
        "pkg/pricing/pricing.go": (
            "package pricing\n\n"
            "func RoundCents(v int) int { return v }\n"
            "func deadGoHelper() int { return 0 }\n"
        ),
        "pkg/api/api.go": (
            "package api\n\n"
            'import "example.com/goapp/pkg/pricing"\n\n'
            "func Checkout(v int) int {\n"
            "    return pricing.RoundCents(v)\n"
            "}\n"
        ),
    })
    rs_repo = make_repo("rsapp", {
        "src/pricing.rs": (
            "pub fn apply_discount(v: i64) -> i64 { v }\n"
            "fn unused_rs_helper() -> i64 { 0 }\n"
        ),
        "src/lib.rs": (
            "mod pricing;\n"
            "use crate::pricing::apply_discount;\n\n"
            "pub fn run_checkout(v: i64) -> i64 {\n"
            "    apply_discount(v)\n"
            "}\n"
        ),
    })
    java_repo = make_repo("javaapp", {
        "src/com/acme/Pricing.java": (
            "package com.acme;\n"
            "public class Pricing {\n"
            "    public int roundCents(int x) { return x; }\n"
            "    private int unusedJavaHelper() { return 0; }\n"
            "}\n"
        ),
        "src/com/acme/Api.java": (
            "package com.acme;\n"
            "public class Api {\n"
            "    public int checkout(Pricing p, int x) {\n"
            "        return p.roundCents(x);\n"
            "    }\n"
            "}\n"
        ),
    })
    cs_repo = make_repo("csapp", {
        "Pricing.cs": (
            "namespace Acme.Pricing;\n"
            "public class Calculator {\n"
            "    public int RoundCents(int x) => x;\n"
            "    private int UnusedCsHelper() => 0;\n"
            "}\n"
        ),
        "Api.cs": (
            "using Acme.Pricing;\n"
            "namespace Acme.Api;\n"
            "public class Handler {\n"
            "    public int Checkout(int x) {\n"
            "        var c = new Calculator();\n"
            "        return c.RoundCents(x);\n"
            "    }\n"
            "}\n"
        ),
    })

    db = workdir / "poly.db"
    with CodeIndex(db) as idx:
        st = idx.index([go_repo, rs_repo, java_repo, cs_repo])
        assert st.added == 8 and st.errors == []
        g = Graph(idx)
        stats = g.stats()
        assert stats["languages"] == {"csharp": 2, "go": 2, "java": 2, "rust": 2}

        # Callers resolved across files in ALL 4 languages!
        go_callers = g.callers([g.find("RoundCents", repo="goapp")[0].id])
        assert [c["display"] for c in go_callers] == ["Checkout"]

        rs_callers = g.callers([g.find("apply_discount", repo="rsapp")[0].id])
        assert [c["display"] for c in rs_callers] == ["run_checkout"]

        java_callers = g.callers([g.find("Pricing.roundCents", repo="javaapp")[0].id])
        assert [c["display"] for c in java_callers] == ["Api.checkout"]

        cs_callers = g.callers([g.find("Calculator.RoundCents", repo="csapp")[0].id])
        assert [c["display"] for c in cs_callers] == ["Handler.Checkout"]

        # Dead code detection picks up unreferenced private functions in all 4 languages
        dead_names = {s.name for s in g.dead()}
        assert {"deadGoHelper", "unused_rs_helper", "unusedJavaHelper", "UnusedCsHelper"} <= dead_names

        # Search filtering by --lang
        assert Searcher(idx).search("RoundCents", lang="go")[0].repo == "goapp"
        assert Searcher(idx).search("apply_discount", lang="rust")[0].repo == "rsapp"
        assert Searcher(idx).search("roundCents", lang="java")[0].repo == "javaapp"
        assert Searcher(idx).search("RoundCents", lang="csharp")[0].repo == "csapp"

    # CLI search with --lang go/rust/java/csharp
    for lang in ("go", "rust", "java", "csharp"):
        out = json.loads(_cli("search", "checkout", "--lang", lang, "--json", db=db).stdout)
        assert len(out) >= 1


# ========================================================================================
# 3. SQLite WAL mode & clean Windows teardown
# ========================================================================================

def test_sqlite_wal_mode_and_windows_clean_close():
    td = Path(tempfile.mkdtemp(prefix="ci-wal-"))
    db = td / "wal.db"
    idx = CodeIndex(db)
    try:
        jm = idx.conn.execute("PRAGMA journal_mode").fetchone()[0]
        sync = idx.conn.execute("PRAGMA synchronous").fetchone()[0]
        assert str(jm).lower() == "wal"
        assert int(sync) == 1  # NORMAL
        idx.index([EXAMPLES / "inventory_py"])
    finally:
        idx.close()

    # Re-open read-only and close cleanly
    with CodeIndex(db, read_only=True) as ro:
        assert Graph(ro).stats()["files"] == 7

    # Strict removal fails on Windows if WAL handles or locks leak
    shutil.rmtree(td, ignore_errors=False)


# ========================================================================================
# 4. CI/CD Formats: text, json, md, sarif, junit, github-summary
# ========================================================================================

@pytest.mark.parametrize("fmt", REPORT_FORMATS)
def test_cycles_and_dead_all_formats_cli_and_empty(workdir, make_repo, fmt):
    # Repo WITH findings (examples)
    db_findings = workdir / "findings.db"
    _cli("index", str(EXAMPLES / "inventory_py"), str(EXAMPLES / "storefront_ts"), db=db_findings)

    p_cyc = _cli("cycles", "--format", fmt, db=db_findings)
    p_dead = _cli("dead", "--format", fmt, db=db_findings)
    assert p_cyc.stdout.strip()
    assert p_dead.stdout.strip()

    # --fail still exits 1 with every format
    assert _cli("cycles", "--format", fmt, "--fail", db=db_findings, check=False).returncode == 1
    assert _cli("dead", "--format", fmt, "--fail", db=db_findings, check=False).returncode == 1

    # Repo WITHOUT findings
    clean = make_repo("clean", {"a.py": "def public_fn():\n    return 1\n"})
    db_clean = workdir / "clean.db"
    _cli("index", str(clean), db=db_clean)
    p_cyc_empty = _cli("cycles", "--format", fmt, "--fail", db=db_clean)
    p_dead_empty = _cli("dead", "--format", fmt, "--fail", db=db_clean)

    if fmt == "sarif":
        for out_str, expected_rule, non_empty in [
            (p_cyc.stdout, "code-indexer/import-cycle", True),
            (p_dead.stdout, "code-indexer/dead-code", True),
            (p_cyc_empty.stdout, "code-indexer/import-cycle", False),
            (p_dead_empty.stdout, "code-indexer/dead-code", False),
        ]:
            doc = json.loads(out_str)
            assert doc["version"] == "2.1.0"
            assert "sarif-2.1.0" in doc["$schema"]
            assert len(doc["runs"]) == 1
            driver = doc["runs"][0]["tool"]["driver"]
            assert driver["name"] == "irontools-code-indexer"
            assert driver["rules"][0]["id"] == expected_rule
            results = doc["runs"][0]["results"]
            if non_empty:
                assert len(results) >= 1
                assert results[0]["ruleId"] == expected_rule
                loc = results[0]["locations"][0]["physicalLocation"]
                assert loc["artifactLocation"]["uri"]
                assert loc["region"]["startLine"] >= 1
            else:
                assert results == []

    elif fmt == "junit":
        for out_str, expect_fail in [
            (p_cyc.stdout, True),
            (p_dead.stdout, True),
            (p_cyc_empty.stdout, False),
            (p_dead_empty.stdout, False),
        ]:
            assert out_str.startswith("<?xml ")
            root = ET.fromstring(out_str)
            assert root.tag == "testsuites"
            suites = root.findall("testsuite")
            assert len(suites) == 1
            tcs = suites[0].findall("testcase")
            assert len(tcs) >= 1
            failures = suites[0].findall(".//failure")
            if expect_fail:
                assert len(failures) >= 1
            else:
                assert failures == []
                assert suites[0].attrib["failures"] == "0"

    elif fmt == "github-summary":
        assert "FAIL" in p_cyc.stdout and "<details" in p_cyc.stdout
        assert "FAIL" in p_dead.stdout and "<details" in p_dead.stdout
        assert "PASS" in p_cyc_empty.stdout
        assert "PASS" in p_dead_empty.stdout

    elif fmt == "md":
        assert "# Import Cycles" in p_cyc.stdout and "|" in p_cyc.stdout
        assert "# Dead-Code Candidates" in p_dead.stdout and "|" in p_dead.stdout
        assert "No import cycles" in p_cyc_empty.stdout
        assert "No dead-code candidates" in p_dead_empty.stdout

    elif fmt == "json":
        assert isinstance(json.loads(p_cyc.stdout), list) and len(json.loads(p_cyc.stdout)) == 2
        assert isinstance(json.loads(p_dead.stdout), list) and len(json.loads(p_dead.stdout)) >= 3
        assert json.loads(p_cyc_empty.stdout) == []
        assert json.loads(p_dead_empty.stdout) == []


def test_json_flag_backwards_compatible_and_cp1252_safe(workdir):
    db = workdir / "compat.db"
    _cli("index", str(EXAMPLES / "inventory_py"), db=db)
    # --json wins over default text format and stays 100% compatible
    cyc_json = json.loads(_cli("cycles", "--json", db=db).stdout)
    assert len(cyc_json) == 1 and "path" in cyc_json[0]
    dead_json = json.loads(_cli("dead", "--json", db=db).stdout)
    assert len(dead_json) >= 2

    # Special XML chars escaped properly in JUnit
    xml_out = format_dead(
        [{"repo": "r<1>", "path": "a&b.py", "module": "m", "line": 3, "end_line": 5,
          "display": "fn<T>", "qualname": "fn<T>", "kind": "function", "location": "r<1>:a&b.py:3"}],
        "junit",
    )
    ET.fromstring(xml_out)

    # CP1252 stdout encoding check on github-summary & sarif
    for fmt in ("sarif", "junit", "github-summary", "md"):
        proc = _cli("cycles", "--format", fmt, db=db, env_extra={"PYTHONIOENCODING": "cp1252"})
        assert proc.returncode == 0
    with pytest.raises(ValueError):
        format_cycles([], "invalid-fmt")
    with pytest.raises(ValueError):
        format_dead([], "invalid-fmt")


# ========================================================================================
# 5. Adversarial regression tests (generics, closures, gitignore char classes, XML ctrl)
# ========================================================================================

def test_rust_generic_impl_and_trait_impl_preserve_type_and_bases():
    src = """
pub trait Repo<V> {
    fn get(&self) -> V;
}

pub struct Store<T> {
    items: Vec<T>,
}

impl<T> Store<T> {
    pub fn len(&self) -> usize {
        self.items.len()
    }
}

impl<T: Clone> Repo<String> for Store<T> {
    fn get(&self) -> String {
        String::new()
    }
}
"""
    fi = parse_rust(src, "src/store.rs")
    by_qual = {s.qualname: s for s in fi.symbols if s.kind != "module"}
    assert "Store.len" in by_qual and by_qual["Store.len"].parent == "Store"
    assert "Store.get" in by_qual and by_qual["Store.get"].parent == "Store"
    assert "T.len" not in by_qual and "T.get" not in by_qual
    assert "Repo" in by_qual["Store"].bases


def test_go_var_closure_and_anonymous_func_no_bogus_methods():
    src = """package demo

var handler = func(a int) func(b int) {
    type innerLocal struct{}
    return nil
}

func RealFunc() int {
    return 1
}
"""
    fi = parse_go(src, "demo.go")
    by_qual = {s.qualname: s for s in fi.symbols if s.kind != "module"}
    assert "handler" in by_qual and by_qual["handler"].kind == "variable"
    assert "RealFunc" in by_qual and by_qual["RealFunc"].kind == "function"
    assert "int.func" not in by_qual
    assert "innerLocal" not in by_qual


def test_gitignore_char_class_no_slash_malformed_range_and_backslash_parity(tmp_path: Path):
    from code_indexer.gitignore import parse_line

    r_neg = parse_line("foo[!a]bar")
    assert r_neg is not None
    assert r_neg.matches("foobbar", False) is True
    assert r_neg.matches("fooabar", False) is False
    assert r_neg.matches("foo/bar", False) is False  # MUST NOT cross '/'

    r_rng = parse_line("foo[.-0]bar")
    assert r_rng is not None
    assert r_rng.matches("foo.bar", False) is True
    assert r_rng.matches("foo/bar", False) is False  # ASCII 47 '/' excluded

    # Malformed range [z-a] returns None cleanly (never crashes indexing!)
    assert parse_line("[z-a]") is None

    # Backslash parity before trailing '/'
    r_even = parse_line(r"a\\/")
    assert r_even is not None and r_even.dir_only is True
    r_odd = parse_line(r"a\/")
    assert r_odd is not None and r_odd.dir_only is False

    repo = tmp_path / "malformed_gi"
    repo.mkdir()
    (repo / ".gitignore").write_text("[z-a]\nfoo[!a]bar\n", encoding="utf-8")
    m = GitIgnoreMatcher(repo)
    assert m.is_ignored("foo/bar", is_dir=False) is False
    assert m.is_ignored("foobbar", is_dir=False) is True


def test_formats_junit_strips_control_chars_and_md_escapes_backticks_and_angles():
    dead_item = [{
        "repo": "r\x07\x1b[31m",
        "path": "a\x00b.py",
        "module": "m",
        "line": 1,
        "end_line": 2,
        "display": "fn`<T>`",
        "qualname": "fn`<T>`",
        "kind": "function",
        "location": "r:a.py:1",
    }]
    xml_out = format_dead(dead_item, "junit")
    ET.fromstring(xml_out)  # valid XML 1.0 even with control chars!
    assert "\x07" not in xml_out and "\x1b" not in xml_out

    md_out = format_dead(dead_item, "md")
    gh_out = format_dead(dead_item, "github-summary")
    assert "&lt;T&gt;" in md_out and "&lt;T&gt;" in gh_out
    assert "``" not in md_out and "``" not in gh_out
