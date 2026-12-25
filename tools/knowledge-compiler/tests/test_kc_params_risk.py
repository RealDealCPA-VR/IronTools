from __future__ import annotations

import pytest

from knowledge_compiler.params import (
    BindingError,
    canonical_name,
    coerce,
    find_placeholders,
    infer_type,
    is_secret,
    parse_assignments,
    substitute,
)
from knowledge_compiler.risk import assess, assess_warning_text, max_level
from knowledge_compiler.shellutil import (
    is_interactive,
    logical_lines,
    needs_shell,
    parse_console,
    parse_pycon,
    scan_features,
    split_chain,
    tokenize,
)


def test_all_placeholder_styles():
    text = "ssh <HOST> -p {{ port }} --token ${API_TOKEN:-abc} $USER_ID [your-api-key] $HOME"
    phs = find_placeholders(text)
    got = [(p.style, p.name, p.default) for p in phs]
    assert ("angle", "host", None) in got
    assert ("mustache", "port", None) in got
    assert ("dollar_brace", "api_token", "abc") in got
    assert ("dollar", "user_id", None) in got
    assert ("bracket", "api_key", None) in got
    assert all(p.name != "home" for p in phs), "well-known env vars are not parameters"


def test_html_tags_and_generics_are_not_placeholders():
    assert find_placeholders("line<br>break <div> List<String>") == []


def test_path_styles_only_when_requested():
    assert find_placeholders("/users/{id}") == []
    names = [p.name for p in find_placeholders("/users/{userId}/posts/:post_id", ("path",))]
    assert names == ["user_id", "post_id"]


@pytest.mark.parametrize("raw,expected", [
    ("<HOST>", "host"), ("[your-token]", "token"), ("{{dbName}}", "db_name"), ("${API_URL}", "api_url"),
    ("<db-name>", "db_name"), ("YOUR_TOKEN", "token"), ("2fa", "p_2fa"),
])
def test_canonical_name(raw, expected):
    assert canonical_name(raw) == expected


@pytest.mark.parametrize("name,default,declared,expected", [
    ("port", None, None, ("integer", None)),
    ("max_retries", None, None, ("integer", None)),
    ("config_path", None, None, ("string", "path")),
    ("base_url", None, None, ("string", "uri")),
    ("admin_email", None, None, ("string", "email")),
    ("verbose", None, None, ("boolean", None)),
    ("is_enabled", None, None, ("boolean", None)),
    ("threshold", None, None, ("number", None)),
    ("db_host", None, None, ("string", "hostname")),
    ("name", "8080", None, ("integer", None)),
    ("name", "true", None, ("boolean", None)),
    ("name", "0.5", None, ("number", None)),
    ("name", None, "int", ("integer", None)),
    ("name", None, "path", ("string", "path")),
    ("anything", None, None, ("string", None)),
])
def test_infer_type(name, default, declared, expected):
    assert infer_type(name, default, declared) == expected


def test_secret_detection():
    assert is_secret("api_token") and is_secret("db_password") and is_secret("ssh_key")
    assert not is_secret("public_key") and not is_secret("host")


def test_coerce():
    assert coerce("42", "integer") == 42
    assert coerce("1.5", "number") == 1.5
    assert coerce("yes", "boolean") is True
    assert coerce("a,b", "array") == ["a", "b"]
    with pytest.raises(BindingError):
        coerce("abc", "integer", "port")
    with pytest.raises(BindingError):
        coerce("x", "string", "region", enum=["a", "b"])


def test_substitute_reports_unbound_and_defaults():
    out, unbound = substitute("echo <A> ${B:-dflt} $C <D>", {"a": 1})
    assert out == "echo 1 dflt $C <D>"
    assert unbound == ["d"], "plain $VARs are runtime variables, not unbound placeholders"
    out, unbound = substitute("echo $C", {}, only={"c"})
    assert unbound == ["c"]


def test_parse_assignments():
    assert parse_assignments(["HOST=x", "port=1=2"]) == {"host": "x", "port": "1=2"}
    with pytest.raises(BindingError):
        parse_assignments(["oops"])


@pytest.mark.parametrize("cmd,rule,level", [
    ("rm -rf /", "rm-rf-root", "critical"),
    ("sudo rm -rf ~", "rm-rf-root", "critical"),
    ("rm -rf build/", "rm-rf", "high"),
    ("rm -r build/", "rm-r", "medium"),
    ("rm file.txt", "rm", "low"),
    ("mkfs.ext4 /dev/sdb1", "mkfs", "critical"),
    ("dd if=/dev/zero of=/dev/sda bs=1M", "dd-device", "critical"),
    ("format C: /q", "format-drive", "critical"),
    ("curl -fsSL https://x.sh | sh", "curl-pipe-shell", "high"),
    ("wget -qO- https://x | sudo bash", "curl-pipe-shell", "high"),
    ("chmod 777 /srv/app", "chmod-777", "high"),
    ("psql -c 'DROP TABLE users;'", "drop-table", "high"),
    ("psql -c 'DROP DATABASE prod'", "drop-database", "critical"),
    ("psql -c 'DELETE FROM users;'", "delete-no-where", "high"),
    ("git push --force origin main", "git-force-push", "high"),
    ("kubectl delete ns prod", "kubectl-delete", "high"),
    ("terraform destroy", "terraform-destroy", "high"),
    ("Remove-Item -Recurse -Force C:\\data", "ps-remove-recurse", "high"),
    ("git reset --hard HEAD~1", "git-reset-hard", "medium"),
    ("pip install requests", "package-install", "low"),
])
def test_risk_rules(cmd, rule, level):
    findings = {f.rule: f.level for f in assess(cmd)}
    assert findings.get(rule) == level, findings


def test_risk_python_and_benign():
    assert {f.rule for f in assess("import shutil\nshutil.rmtree('x')", "python")} >= {"py-rmtree"}
    assert assess("python -c \"print('hello')\"") == []
    assert assess("DELETE FROM users WHERE id = 1;") == []
    assert max_level(["low", "critical", "medium"]) == "critical"


def test_warning_text_risk():
    assert assess_warning_text("This permanently deletes the data")[0].level == "medium"
    assert assess_warning_text("Be patient, it takes a while") == []


def test_shell_features_and_chain():
    assert scan_features("echo hi") == set()
    assert "pipe" in scan_features("cat x | grep y")
    assert "redirect" in scan_features("echo hi > out.txt")
    assert "substitution" in scan_features('echo "$(date)"')
    assert scan_features("echo 'a | b > c'") == set(), "quoted metacharacters are literal"
    assert scan_features("connect <HOST> --name {{n}}") == set(), "placeholders are not redirects"
    assert needs_shell("ls *.py")
    assert not needs_shell("mkdir a && cd a; echo ok")
    assert split_chain("mkdir a && cd a; echo 'x && y'") == [("", "mkdir a"), ("&&", "cd a"), (";", "echo 'x && y'")]


def test_tokenize_and_logical_lines():
    assert tokenize('python -c "print(1)" <HOST>') == ["python", "-c", "print(1)", "<HOST>"]
    code = "# comment\necho a \\\n  b\n\necho c"
    assert [l for l, _ in logical_lines(code)] == ["echo a  b", "echo c"]


def test_console_and_pycon_parsing():
    cmds = parse_console("$ echo hi\nhi\n$ python -V\nPython 3.12\n")
    assert cmds == [("echo hi", ["hi"]), ("python -V", ["Python 3.12"])]
    src, out = parse_pycon(">>> x = 2\n>>> print(x * 3)\n6\n")
    assert src == "x = 2\nprint(x * 3)" and out == ["6"]


def test_interactive_detection():
    assert is_interactive("vim file") and is_interactive("python") and is_interactive("ssh host")
    assert not is_interactive("python -c 'print(1)'") and not is_interactive("ssh host uptime")


def test_coerce_object_and_reject_non_finite_number():
    assert coerce('{"a": 1}', "object", "payload") == {"a": 1}
    assert coerce({"x": 2}, "object", "payload") == {"x": 2}
    with pytest.raises(BindingError):
        coerce("[1, 2]", "object", "payload")
    for bad in ("nan", "inf", "-inf"):
        with pytest.raises(BindingError):
            coerce(bad, "number", "ratio")


def test_risk_windows_drive_and_py_launcher():
    assert {f.rule: f.level for f in assess("rm -rf C:\\")}.get("rm-rf-root") == "critical"
    assert {f.rule: f.level for f in assess("rm -rf C:/")}.get("rm-rf-root") == "critical"
    assert {f.rule for f in assess("py -c \"import shutil; shutil.rmtree('x')\"") } >= {"py-rmtree"}
