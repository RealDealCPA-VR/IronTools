from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


def run(*args, db: Path, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env.pop("CODE_INDEXER_DB", None)
    proc = subprocess.run([sys.executable, "-m", "code_indexer", *args, "--db", str(db)], capture_output=True,
                          text=True, env=env, cwd=cwd, timeout=60)
    if check and proc.returncode != 0:
        raise AssertionError(f"exit {proc.returncode}\nstdout:{proc.stdout}\nstderr:{proc.stderr}")
    return proc


@pytest.fixture
def db(workdir):
    path = workdir / "cli.db"
    run("index", str(EXAMPLES / "inventory_py"), str(EXAMPLES / "storefront_ts"), db=path)
    return path


def jrun(*args, db):
    return json.loads(run(*args, "--json", db=db).stdout)


def test_index_text_and_incremental_json(workdir):
    path = workdir / "x.db"
    out = run("index", str(EXAMPLES / "inventory_py"), db=path).stdout
    assert "indexed inventory_py" in out and "+7 added" in out
    again = jrun("index", str(EXAMPLES / "inventory_py"), db=path)
    assert again["unchanged"] == 7 and again["added"] == 0


def test_index_named_repo_and_remove(workdir):
    path = workdir / "x.db"
    run("index", f"shop={EXAMPLES / 'storefront_ts'}", db=path)
    st = jrun("stats", db=path)
    assert [r["name"] for r in st["repos"]] == ["shop"]
    out = run("index", "--remove", "shop", db=path).stdout
    assert "removed shop" in out
    assert jrun("stats", db=path)["repos"] == []


def test_search_text_and_json(db):
    out = run("search", "shopping", "basket", "total", "-n", "3", db=db).stdout
    assert " 1. " in out and "storefront_ts:src/" in out and "|" in out
    hits = jrun("search", "coupon", "--snippet", "0", db=db)
    assert hits[0]["qualname"] == "applyCoupon" and hits[0]["snippet"] == []
    hits = jrun("search", "total", "--repo", "inventory_py", "--kind", "function", db=db)
    assert hits and all(h["repo"] == "inventory_py" and h["kind"] == "function" for h in hits)
    miss = run("search", "qqqzzz", "--alpha", "0", db=db, check=False)
    assert miss.returncode == 1 and "no results" in miss.stdout


def test_def_refs_callers_callees(db):
    out = run("def", "InventoryStore", db=db).stdout
    assert "inventory_py:inventory/storage.py:11" in out and "subclasses: AuditedStore" in out
    refs = jrun("refs", "round_cents", db=db)
    (key, items), = refs.items()
    assert key.startswith("round_cents@") and len(items) == 3
    callers = jrun("callers", "round_cents", "--depth", "3", db=db)
    assert {c["display"] for c in callers} >= {"compute_order_total", "checkout"}
    out = run("callees", "checkout", "--unresolved", db=db).stdout
    assert "compute_order_total" in out and "(unresolved" in out


def test_deps_path_impact(db):
    deps = jrun("deps", "scripts.report", "--external", db=db)
    assert {m["module"] for m in deps["modules"]} >= {"inventory.service", "inventory.util"}
    out = run("deps", "src/pricing", "--reverse", db=db).stdout
    assert "dependents of src/pricing" in out and "src/cart" in out
    assert run("path", "src/api", "src/pricing", db=db).stdout.strip() == "src/api -> src/cart -> src/pricing"
    nopath = run("path", "src/pricing", "src/api", db=db, check=False)
    assert nopath.returncode == 1 and "no import path" in nopath.stdout
    impact = jrun("impact", "calculateCartTotal", db=db)
    assert [s["display"] for s in impact["symbols"]] == ["Cart.total", "quickCheckout"]
    out = run("impact", "src/pricing", "--module", db=db).stdout
    assert "modules affected" in out and "src/wishlist" in out


def test_cycles_and_dead_with_fail_flags(db):
    out = run("cycles", db=db).stdout
    assert "inventory.models -> inventory.pricing -> inventory.models" in out
    assert "src/cart -> src/discounts -> src/cart" in out
    assert run("cycles", "--fail", db=db, check=False).returncode == 1
    dead = jrun("dead", db=db)
    assert sorted(d["qualname"] for d in dead) == ["_legacy_price", "_unused_helper", "unusedHelper"]
    assert run("dead", "--fail", db=db, check=False).returncode == 1


def test_stats_and_export(db, workdir):
    out = run("stats", db=db).stdout
    assert "repo inventory_py" in out and "cross-repo edges: 0" in out
    dot = run("export", "--kind", "modules", "--format", "dot", db=db).stdout
    assert dot.startswith("digraph")
    target = workdir / "calls.mmd"
    run("export", "--kind", "calls", "--format", "mermaid", "--focus", "Cart.total", "-d", "1", "-o", str(target), db=db)
    text = target.read_text(encoding="utf-8")
    assert text.startswith("graph LR") and "calculateCartTotal" in text
    data = json.loads(run("export", "--kind", "classes", "--format", "json", db=db).stdout)
    assert len(data["edges"]) == 2


def test_errors_exit_2(workdir):
    missing = run("stats", db=workdir / "missing.db", check=False)
    assert missing.returncode == 2 and "index not found" in missing.stderr
    path = workdir / "y.db"
    run("index", str(EXAMPLES / "inventory_py"), db=path)
    bad = run("def", "no_such_symbol_here", db=path, check=False)
    assert bad.returncode == 2 and "no symbol matches" in bad.stderr
    bad_root = run("index", str(workdir / "nope"), db=path, check=False)
    assert bad_root.returncode == 2


def test_db_from_environment(workdir):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    env["CODE_INDEXER_DB"] = str(workdir / "env.db")
    proc = subprocess.run([sys.executable, "-m", "code_indexer", "index", str(EXAMPLES / "storefront_ts"), "--json"],
                          capture_output=True, text=True, env=env, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert (workdir / "env.db").is_file()


def test_version_and_help():
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
    out = subprocess.run([sys.executable, "-m", "code_indexer", "--help"], capture_output=True, text=True, env=env,
                         timeout=60).stdout
    assert "irontools-code-indexer" in out
    for cmd in ("index", "search", "def", "refs", "callers", "callees", "deps", "path", "impact", "cycles", "dead",
                "stats", "export"):
        assert cmd in out
    ver = subprocess.run([sys.executable, "-m", "code_indexer", "--version"], capture_output=True, text=True, env=env,
                         timeout=60).stdout
    assert "0.1.0" in ver


def test_cli_export_json_and_remove_json(workdir):
    path = workdir / "j.db"
    run("index", f"shop={EXAMPLES / 'storefront_ts'}", db=path)
    exported = jrun("export", "--kind", "modules", db=path)
    assert exported["kind"] == "modules" and exported["nodes"] and exported["edges"]

    rem = jrun("index", "--remove", "shop", "--remove", "missing_repo", db=path)
    assert rem == {"removed": ["shop"], "not_found": ["missing_repo"]}

    run("index", f"shop={EXAMPLES / 'storefront_ts'}", db=path)
    combo = jrun("index", "--remove", "shop", str(EXAMPLES / "inventory_py"), db=path)
    assert combo["removed_repos"] == ["shop"] and combo["repos"] == ["inventory_py"]


def test_cli_hardening_corrupt_db_nested_db_bad_flags_and_cp1252_unicode(workdir):
    from code_indexer import CodeIndex

    # Corrupt DB returns exit 2 cleanly (no raw traceback)
    bad = workdir / "corrupt.db"
    bad.write_text("not a sqlite file", encoding="utf-8")
    proc = run("stats", db=bad, check=False)
    assert proc.returncode == 2 and "database error" in proc.stderr and "Traceback" not in proc.stderr

    # Auto-create nested DB parent directory
    nested = workdir / "sub" / "dir" / "idx.db"
    run("index", str(EXAMPLES / "inventory_py"), db=nested)
    assert nested.is_file()

    # Invalid flag bounds return exit 2
    assert run("search", "item", "--alpha", "2.0", db=nested, check=False).returncode == 2
    assert run("callers", "round_cents", "--depth", "-1", db=nested, check=False).returncode == 2

    # Spaces in path + Unicode under CP1252 env
    space_repo = workdir / "my repo with spaces"
    space_repo.mkdir()
    (space_repo / "café.py").write_text('def café_price(x: float) -> float:\n    """Compute café — € price."""\n    return x\n',
                                         encoding="utf-8")
    sp_db = workdir / "space dir" / "my index.db"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONIOENCODING"] = "cp1252"
    p_idx = subprocess.run([sys.executable, "-m", "code_indexer", "index", str(space_repo), "--db", str(sp_db)],
                           capture_output=True, env=env, timeout=60)
    assert p_idx.returncode == 0, p_idx.stderr.decode("utf-8", errors="replace")
    p_search = subprocess.run([sys.executable, "-m", "code_indexer", "search", "café", "--db", str(sp_db)],
                              capture_output=True, env=env, timeout=60)
    assert p_search.returncode == 0
    assert "café_price" in p_search.stdout.decode("utf-8", errors="replace")

    # Read-only CLI commands preserve custom embedder vectors
    class CustomEmb:
        name, dim = "custom-8", 8

        def embed(self, texts):
            return [[0.5] * 8 for _ in texts]

    cdb = workdir / "custom.db"
    with CodeIndex(cdb, embedder=CustomEmb()) as idx:
        idx.index([space_repo])
    st = jrun("stats", db=cdb)
    assert st["embedder"] == "custom-8"
    with CodeIndex(cdb, read_only=True) as ro:
        assert ro.conn.execute("SELECT count(*) FROM embedding").fetchone()[0] > 0
