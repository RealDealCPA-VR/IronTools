"""Validation, rendering and sandboxed execution.

Every command that these tests could execute is harmless even if a safety check regressed:
risky-looking commands operate only on non-existent, sandbox-relative paths or just print text.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from knowledge_compiler import compile_paths, compile_text, render_procedure, run_procedure, validate_bundle
from knowledge_compiler.executor import RunOptions, TraceWriter, check_expectation
from knowledge_compiler.model import Expectation
from knowledge_compiler.params import BindingError
from knowledge_compiler.render import bind_parameters

EX = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture(scope="module")
def bundle():
    return compile_paths([EX])


def codes(report, target=None):
    return {i.code for i in report.issues if target is None or i.target == target}


# ----------------------------------------------------------------------------- validation

def test_example_validation_has_no_errors(bundle):
    rep = validate_bundle(bundle)
    assert rep.ok(), rep.format_text()
    assert "KC120" in codes(rep, "purge_old_log_files")
    assert "KC111" in codes(rep, "back_up_database")
    assert "KC142" in codes(rep, "back_up_database")
    assert "KC141" in codes(rep, "back_up_database")
    assert not rep.ok(strict=True)


def test_validation_with_bindings(bundle):
    rep = validate_bundle(bundle, bindings={}, only="health_check_service")
    assert "KC101" in codes(rep)
    rep = validate_bundle(bundle, bindings={"service_name": "x", "port": "notanint"}, only="health_check_service")
    assert "KC104" in codes(rep)
    rep = validate_bundle(bundle, bindings={"service_name": "x"}, only="health_check_service")
    assert rep.ok()


# Static-analysis fixture: validated only, never executed.
BAD = """# Broken

| Parameter | Description |
|---|---|
| `<UNUSED>` | never used |

1. Bad quoting:

   ```bash
   echo "unterminated
   ```

2. Bad python:

   ```python
   def f(:
   ```

3. Uses a variable produced later and one never produced:

   ```bash
   echo $LATER $NEVER
   ```

4. Produce it and print a statement the risk engine rates critical:

   ```bash
   export LATER=1
   echo "DROP DATABASE demo"
   ```

5. Open an editor:

   ```bash
   vim notes.txt
   ```

6. Create a file `../escape.txt` with:

   ```text
   hi
   ```

7. Regex check. Output should match the regex `([`.

   ```bash
   echo x
   ```
"""


def test_validation_catches_problems():
    b = compile_text(BAD)
    rep = validate_bundle(b)
    c = codes(rep)
    for expected in ("KC103", "KC110", "KC112", "KC130", "KC131", "KC120", "KC113", "KC151", "KC144"):
        assert expected in c, (expected, rep.format_text())
    assert not rep.ok()
    crit = [i for i in rep.issues if i.code == "KC120"]
    assert crit[0].severity == "error"
    d = rep.to_dict()
    assert d["ok"] is False and d["counts"]["error"] >= 5


def test_validate_unknown_name(bundle):
    with pytest.raises(KeyError):
        validate_bundle(bundle, only="nope")


# ----------------------------------------------------------------------------- render

def test_render_binds_and_reports_unbound(bundle):
    proc = bundle.procedure("health_check_service")
    r = render_procedure(proc, bind_parameters(proc.parameters, {"service_name": "inv"}))
    assert r.unbound == []
    assert r.steps[1].commands[0].text == "python -c \"print('http://localhost:8080/health/inv')\""
    r2 = render_procedure(proc, {})
    assert r2.unbound == ["service_name"]
    assert "UNBOUND" in r2.to_text()


def test_bind_parameters_errors(bundle):
    proc = bundle.procedure("rotate_api_key")
    with pytest.raises(BindingError):
        bind_parameters(proc.parameters, {"region": "mars", "service_name": "x"})
    with pytest.raises(BindingError):
        bind_parameters(proc.parameters, {"bogus": 1})
    vals = bind_parameters(proc.parameters, {"{{region}}": "eu-west", "SERVICE_NAME": "x"})
    assert vals == {"region": "eu-west", "service_name": "x"}


def test_render_secrets_redacted():
    b = compile_text("# Login\n\n1. Run `echo [your-api-token]`\n")
    proc = b.procedures[0]
    assert proc.param("api_token").secret
    r = render_procedure(proc, {"api_token": "s3cret"})
    assert r.to_dict(params=proc.parameters)["values"]["api_token"] == "***"


# ----------------------------------------------------------------------------- execution

def test_run_examples_pass(bundle, tmp_path):
    log = run_procedure(bundle.procedure("health_check_service"), {"service_name": "inventory"})
    assert log.status == "passed", log.summary()
    assert all(s.status == "passed" for s in log.steps)
    assert not Path(log.sandbox).exists(), "sandbox is cleaned up"
    trace = TraceWriter("t1")
    log = run_procedure(bundle.procedure("rotate_api_key"), {"service_name": "inv", "region": "eu-west"},
                        RunOptions(workdir=str(tmp_path / "w")), trace)
    assert log.ok, log.summary()
    ini = (tmp_path / "w" / "config" / "service.ini").read_text()
    assert "name = inv" in ini and "region = eu-west" in ini and ini.count("key = ") == 1
    key = log.steps[1].captured["new_key"]
    assert len(key) == 16 and f"key = {key}" in ini
    types = [e["type"] for e in trace.events]
    assert types[0] == "run_start" and types[-1] == "run_end" and "tool_call" in types and "tool_result" in types
    assert [e["seq"] for e in trace.events] == list(range(len(trace.events)))


def test_run_bootstrap_cd_and_files(bundle):
    log = run_procedure(bundle.procedure("bootstrap_workspace"), {"owner": "ops"})
    assert log.ok, log.summary()
    assert log.steps[2].assertions[0].passed is True


def test_run_failure_stops_and_reports_assertion(bundle):
    log = run_procedure(bundle.procedure("verify_release_candidate"), {"version": "1.2"})
    assert log.status == "failed"
    assert log.steps[1].status == "failed"


def test_risk_refusal(bundle, tmp_path):
    # the purge step only targets a sandbox-relative path that does not exist
    log = run_procedure(bundle.procedure("purge_old_log_files"), {}, RunOptions(workdir=str(tmp_path)))
    assert log.status == "refused"
    assert log.steps[0].status == "refused" and log.steps[1].status == "skipped"
    assert "allow_risk" in log.steps[0].error


def test_precondition_failure(bundle, monkeypatch):
    # GitHub's Ubuntu runners ship pg_dump, so hide it to keep the test host-independent
    import shutil
    real_which = shutil.which
    monkeypatch.setattr(shutil, "which", lambda cmd, *a, **k: None if cmd == "pg_dump" else real_which(cmd, *a, **k))
    log = run_procedure(bundle.procedure("back_up_database"), {"db_host": "h", "db_port": 1})
    assert log.status == "precondition_failed"
    log = run_procedure(bundle.procedure("back_up_database"), {"db_host": "h", "db_port": 1},
                        RunOptions(check_preconditions=False))
    assert log.status == "failed"
    assert log.steps[0].status == "manual"
    assert "requires a shell" in (log.steps[1].error or "")


def test_missing_parameters_invalid(bundle):
    log = run_procedure(bundle.procedure("health_check_service"), {})
    assert log.status == "invalid" and "service_name" in log.error


def test_rendered_values_raise_risk(tmp_path):
    # The template is benign until the bound value selects a tree-deleting function; even then it
    # would only target a non-existent sandbox-relative directory.
    doc = ("# Tidy\n\n1. Tidy up:\n\n   ```bash\n"
           "   python -c \"import shutil; shutil.<FUNC>('no-such-dir', ignore_errors=True)\"\n   ```\n")
    proc = compile_text(doc).procedures[0]
    assert proc.risk in ("none", "low", "medium")
    log = run_procedure(proc, {"func": "rmtree"}, RunOptions(workdir=str(tmp_path)))
    assert log.status == "refused", log.summary()


def test_values_cannot_inject_arguments():
    doc = ('# Count\n\n1. Count arguments:\n\n   ```bash\n   python -c "import sys; print(len(sys.argv))" <WORDS>\n'
           '   ```\n\n   It should print `2`.\n')
    log = run_procedure(compile_text(doc).procedures[0], {"words": "a b; echo injected && echo again"})
    assert log.ok, log.summary()


def test_timeout():
    doc = '# Slow\n\n1. Sleep:\n\n   ```bash\n   python -c "import time; time.sleep(5)"\n   ```\n'
    log = run_procedure(compile_text(doc).procedures[0], {}, RunOptions(timeout=0.5))
    assert log.status == "failed" and "timeout" in log.steps[0].error


def test_keep_going_and_builtins():
    doc = """# Mixed

1. Fail:

   ```bash
   python -c "import sys; sys.exit(3)"
   ```

2. Needs a shell for the redirect:

   ```bash
   mkdir -p a/b && cd a
   echo hello > ignored.txt
   ```

3. More builtins. It should print `hi there`.

   ```bash
   touch x.txt; echo hi there
   pwd
   ```
"""
    proc = compile_text(doc).procedures[0]
    log = run_procedure(proc, {}, RunOptions(stop_on_failure=False))
    st = [s.status for s in log.steps]
    assert st == ["failed", "failed", "passed"], log.summary()
    assert "requires a shell" in log.steps[1].error
    log2 = run_procedure(proc, {})
    assert [s.status for s in log2.steps] == ["failed", "skipped", "skipped"]


def test_cd_cannot_escape_sandbox():
    doc = "# Escape\n\n1. Leave:\n\n   ```bash\n   cd ..\n   ```\n"
    log = run_procedure(compile_text(doc).procedures[0], {})
    assert log.status == "failed" and "escapes the sandbox" in log.steps[0].error


def test_env_allowlist(monkeypatch):
    monkeypatch.setenv("KC_TEST_VALUE", "visible")
    doc = ('# Env\n\n1. Show:\n\n   ```bash\n   python -c "import os; print(os.environ.get(\'KC_TEST_VALUE\', \'absent\'))"\n'
           '   ```\n\n   It should print `absent`.\n')
    proc = compile_text(doc).procedures[0]
    assert run_procedure(proc, {}).ok
    log = run_procedure(proc, {}, RunOptions(env_allow=("KC_TEST_VALUE",)))
    assert not log.ok


def test_allow_shell_runs_pipes_when_a_shell_exists():
    if not (shutil.which("bash") or shutil.which("sh")):
        pytest.skip("no POSIX shell")
    doc = ('# Pipe\n\n1. Pipe:\n\n   ```bash\n   python -c "print(\'a b\')" | python -c "import sys; '
           'print(len(sys.stdin.read().split()))"\n   ```\n\n   It should print `2`.\n')
    proc = compile_text(doc).procedures[0]
    assert not run_procedure(proc, {}).ok
    log = run_procedure(proc, {}, RunOptions(allow_shell=True))
    assert log.ok, log.summary()


def test_check_expectation_kinds():
    assert check_expectation(Expectation("contains", "x <N>"), "x 5", "", 0, {"n": 5}).passed
    assert check_expectation(Expectation("regex", r"^v\d+$"), "v12\n", "", 0, {}).passed
    assert check_expectation(Expectation("lines", ["a ... c", "total: <SIZE>"]), "a b c\ntotal: 99\n", "", 0, {}).passed
    assert not check_expectation(Expectation("lines", ["missing"]), "a\n", "", 0, {}).passed
    assert check_expectation(Expectation("exit_code", 2), "", "", 2, {}).passed
    assert check_expectation(Expectation("manual", "look"), "", "", 0, {}).passed is None


def test_runlog_json(bundle):
    log = run_procedure(bundle.procedure("health_check_service"), {"service_name": "x"})
    data = json.loads(log.to_json())
    assert data["status"] == "passed" and data["params"]["service_name"] == "x"
    assert data["steps"][0]["commands"][0]["argv"][0] == sys.executable
