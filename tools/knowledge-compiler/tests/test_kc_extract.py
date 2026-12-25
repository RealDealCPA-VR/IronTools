from __future__ import annotations

from pathlib import Path

import pytest

from knowledge_compiler import compile_paths, compile_text, load
from knowledge_compiler.model import Bundle

EX = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture(scope="module")
def bundle() -> Bundle:
    return compile_paths([EX])


def test_example_bundle_inventory(bundle):
    ids = {p.id for p in bundle.procedures}
    assert ids == {"health_check_service", "rotate_api_key", "bootstrap_workspace", "purge_old_log_files",
                   "back_up_database", "verify_release_candidate"}
    kinds = {t.name: t.kind for t in bundle.tools}
    assert kinds["list_items"] == "http" and kinds["get_item"] == "http" and kinds["create_item"] == "http"
    assert kinds["delete_item"] == "http" and kinds["service_health"] == "http"
    assert kinds["invctl_export"] == "cli" and kinds["invctl_import"] == "cli" and kinds["invctl_purge"] == "cli"
    assert sum(1 for t in bundle.tools if t.kind == "procedure") == len(bundle.procedures)
    assert len(bundle.sources) == 4 and all(len(s["sha256"]) == 64 for s in bundle.sources)


def test_parameters_from_table_with_types_and_defaults(bundle):
    p = bundle.procedure("health_check_service")
    port = p.param("port")
    assert port.type == "integer" and port.default == 8080 and not port.required
    assert port.description == "TCP port the service listens on" and port.placeholders == ["<PORT>"]
    svc = p.param("service_name")
    assert svc.required and svc.documented


def test_expectations_from_text_blocks_and_exit_codes(bundle):
    p = bundle.procedure("health_check_service")
    s1, s2, s3 = p.steps
    assert [(e.kind, e.value) for e in s1.expectations] == [("contains", "python 3")]
    assert s2.commands[0].expect[0].kind == "lines"
    assert s2.commands[0].expect[0].value == ["http://localhost:<PORT>/health/<SERVICE_NAME>"]
    assert [(e.kind, e.value) for e in s3.expectations] == [("exit_code", 0)]


def test_file_write_capture_console_and_enum(bundle):
    p = bundle.procedure("rotate_api_key")
    assert p.steps[0].commands[0].kind == "write_file" and p.steps[0].commands[0].path == "config/service.ini"
    assert p.steps[1].captures == "new_key"
    assert "new_key" in p.variables and p.param("new_key") is None
    console = p.steps[3].commands[0]
    assert console.lang == "console" and console.expect[0].value == ["1"]
    assert p.param("region").enum == ["us-east", "eu-west", "ap-south"]
    assert p.warnings and "invalidates the old key" in p.warnings[0]


def test_step_subsections_and_preconditions(bundle):
    p = bundle.procedure("bootstrap_workspace")
    assert [s.text for s in p.steps] == ["Create the workspace directory", "Write the settings", "Validate the settings"]
    assert p.steps[1].commands[0].kind == "write_file" and p.steps[1].commands[0].path == "settings.json"
    assert p.steps[2].commands[0].kind == "python"
    assert p.param("owner") is not None
    cmds = [pc.command for pc in p.preconditions if pc.kind == "command"]
    assert "python" in cmds


def test_risk_and_manual_steps(bundle):
    purge = bundle.procedure("purge_old_log_files")
    assert purge.risk == "high" and purge.steps[0].risk == "high"
    backup = bundle.procedure("back_up_database")
    assert backup.steps[0].manual
    assert any(pc.command == "pg_dump" for pc in backup.preconditions)
    assert backup.param("db_port").type == "integer"


def test_rst_procedure(bundle):
    p = bundle.procedure("verify_release_candidate")
    assert len(p.steps) == 2 and p.steps[1].commands[0].kind == "python"
    assert p.steps[0].expectations[0].value == "version <VERSION>"
    assert p.warnings


def test_http_tools(bundle):
    li = bundle.tool("list_items")
    assert li.http["method"] == "GET" and li.http["path"] == "/items"
    assert li.http["base_url"] == "http://localhost:8080/api/v1" and li.http["auth"] == "bearer"
    params = {p.name: p for p in li.parameters}
    assert params["limit"].type == "integer" and params["limit"].default == 20 and params["limit"].location == "query"
    assert params["category"].enum == ["tools", "parts", "misc"]
    assert params["in_stock"].type == "boolean"
    assert params["api_token"].secret and params["api_token"].location == "header"
    gi = bundle.tool("get_item")
    assert {p.name: p.location for p in gi.parameters}["item_id"] == "path"
    ci = bundle.tool("create_item")
    cp = {p.name: p for p in ci.parameters}
    assert cp["name"].required and cp["name"].location == "body"
    assert cp["quantity"].default == 0 and not cp["quantity"].required
    assert cp["unit_price"].type == "number"
    schema = ci.input_schema()
    assert set(schema["required"]) == {"name", "category"}
    assert bundle.tool("delete_item").risk == "medium"


def test_cli_tools(bundle):
    ex = bundle.tool("invctl_export")
    assert ex.cli["program"] == "invctl" and ex.cli["subcommand"] == ["export"]
    params = {p.name: p for p in ex.parameters}
    assert params["format"].enum == ["csv", "json"] and params["format"].default == "csv"
    assert params["limit"].type == "integer" and params["limit"].default == 100
    assert params["dry_run"].type == "boolean"
    assert params["output"].required and ex.cli["positionals"] == ["output"]
    imp = {p.name: p for p in bundle.tool("invctl_import").parameters}
    assert imp["force"].type == "boolean" and imp["batch_size"].type == "integer" and imp["batch_size"].default == 50
    assert imp["file"].required
    pur = bundle.tool("invctl_purge")
    pp = {p.name: p for p in pur.parameters}
    assert set(pp) == {"category", "yes"} and pp["category"].required and pp["category"].enum == ["tools", "parts", "misc"]


def test_inline_commands_and_text_expectations():
    doc = """# Do it

1. Run `python -c "print(42)"`. It should print `42`.
2. Then type `echo done` and check that the command exits with code 0.
3. Log in to the dashboard.
"""
    b = compile_text(doc)
    p = b.procedure("do_it")
    assert p.steps[0].commands[0].code == 'python -c "print(42)"'
    assert p.steps[0].expectations[0].value == "42"
    assert p.steps[1].commands[0].code == "echo done"
    assert p.steps[1].expectations[0].kind == "exit_code"
    assert p.steps[2].manual


def test_interleaved_unindented_code_blocks_attach_to_steps():
    doc = """# Setup

1. Install:

```bash
pip install thing
```

2. Verify:

```bash
python -c "import thing"
```
"""
    p = compile_text(doc).procedures[0]
    assert len(p.steps) == 2
    assert p.steps[0].commands[0].code == "pip install thing"
    assert p.steps[1].commands[0].code.startswith("python")


def test_shell_assignment_variables_are_not_parameters():
    doc = """# Vars

1. Set the name:

   ```bash
   export TARGET=world
   GREETING=$(python -c "print('hi')")
   ```

2. Use them:

   ```bash
   echo $GREETING $TARGET <SUFFIX>
   ```
"""
    p = compile_text(doc).procedures[0]
    assert set(p.variables) == {"target", "greeting"}
    assert [x.name for x in p.parameters] == ["suffix"]


def test_unordered_list_procedure_and_dedup_ids():
    doc = """# Ops

## Restart

- Stop: `python -c "print('stop')"`
- Start: `python -c "print('start')"`

## Restart
1. Run `echo again`
"""
    b = compile_text(doc)
    ids = [p.id for p in b.procedures]
    assert ids == ["restart", "restart_2"]
    assert b.procedures[0].confidence == 0.6


def test_no_procedure_from_plain_prose():
    assert compile_text("# About\n\nThis service stores items.\n\n- fast\n- simple\n").procedures == []


def test_bundle_roundtrip_and_load(tmp_path, bundle):
    out = tmp_path / "b.kc.json"
    bundle.save(out)
    again = load(out)
    assert [p.hash for p in again.procedures] == [p.hash for p in bundle.procedures]
    assert [t.to_dict() for t in again.tools] == [t.to_dict() for t in bundle.tools]


def test_hash_ignores_line_numbers():
    a = compile_text("# T\n\n1. Run `echo hi`\n").procedures[0]
    b = compile_text("\n\n\n# T\n\n1. Run `echo hi`\n").procedures[0]
    assert a.line != b.line and a.hash == b.hash
