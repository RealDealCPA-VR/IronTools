from __future__ import annotations

import pytest

from environment_cloner.diffing import PatchError, apply_unified, parse_unified, unified_text


def write(p, text):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(text.encode())


OLD = "".join(f"line {i}\n" for i in range(1, 21))


def test_roundtrip_add_modify_delete(tmp_path):
    write(tmp_path / "a.txt", OLD)
    write(tmp_path / "gone.txt", "bye\n")
    new = OLD.replace("line 5\n", "line five\n").replace("line 18\n", "")
    patch = (unified_text("a.txt", OLD.encode(), new.encode())
             + unified_text("new/file.txt", None, b"hello\nworld\n")
             + unified_text("gone.txt", b"bye\n", None))
    fps = parse_unified(patch)
    assert [(f.old_path, f.new_path) for f in fps] == [("a.txt", "a.txt"), (None, "new/file.txt"), ("gone.txt", None)]
    dry = apply_unified(patch, tmp_path)
    assert dry["ok"] and dry["files"] == ["a.txt", "gone.txt", "new/file.txt"]
    assert (tmp_path / "gone.txt").exists()
    res = apply_unified(patch, tmp_path, dry_run=False)
    assert res["ok"]
    assert (tmp_path / "a.txt").read_bytes().decode() == new
    assert (tmp_path / "new" / "file.txt").read_text() == "hello\nworld\n"
    assert not (tmp_path / "gone.txt").exists()


def test_hunk_applies_with_offset(tmp_path):
    new = OLD.replace("line 10\n", "line ten\n")
    patch = unified_text("a.txt", OLD.encode(), new.encode())
    shifted = "header 1\nheader 2\nheader 3\n" + OLD
    write(tmp_path / "a.txt", shifted)
    res = apply_unified(patch, tmp_path, dry_run=False)
    assert res["ok"]
    assert (tmp_path / "a.txt").read_text() == "header 1\nheader 2\nheader 3\n" + new


def test_preserves_crlf(tmp_path):
    new = OLD.replace("line 3\n", "line three\n")
    patch = unified_text("a.txt", OLD.encode(), new.encode())
    write(tmp_path / "a.txt", OLD.replace("\n", "\r\n"))
    assert apply_unified(patch, tmp_path, dry_run=False)["ok"]
    assert (tmp_path / "a.txt").read_bytes() == new.replace("\n", "\r\n").encode()


def test_no_newline_at_eof(tmp_path):
    patch = unified_text("n.txt", b"a\nb", b"a\nc")
    write(tmp_path / "n.txt", "a\nb")
    assert apply_unified(patch, tmp_path, dry_run=False)["ok"]
    assert (tmp_path / "n.txt").read_bytes() == b"a\nc"


def test_all_or_nothing_on_conflict(tmp_path):
    write(tmp_path / "a.txt", OLD)
    write(tmp_path / "b.txt", "completely different\n")
    patch = (unified_text("a.txt", OLD.encode(), OLD.replace("line 1\n", "LINE 1\n").encode())
             + unified_text("b.txt", b"original\n", b"changed\n"))
    res = apply_unified(patch, tmp_path, dry_run=False)
    assert not res["ok"] and res["errors"][0]["path"] == "b.txt"
    assert (tmp_path / "a.txt").read_text() == OLD  # first file untouched too


def test_errors(tmp_path):
    write(tmp_path / "exists.txt", "x\n")
    res = apply_unified(unified_text("exists.txt", None, b"y\n"), tmp_path)
    assert res["errors"][0]["reason"] == "file to create already exists"
    res = apply_unified(unified_text("missing.txt", b"x\n", b"y\n"), tmp_path)
    assert res["errors"][0]["reason"] == "file to patch does not exist"
    res = apply_unified(unified_text("missing.txt", b"x\n", None), tmp_path)
    assert res["errors"][0]["reason"] == "file to delete does not exist"
    res = apply_unified(unified_text("bin.dat", b"\x00\x01", b"\x00\x02"), tmp_path)
    assert "binary" in res["errors"][0]["reason"]
    evil = "--- a/../evil.txt\n+++ b/../evil.txt\n@@ -0,0 +1 @@\n+pwned\n"
    with pytest.raises(PatchError):
        apply_unified(evil, tmp_path, dry_run=False)
    assert not (tmp_path.parent / "evil.txt").exists()


def test_plain_diff_u_format(tmp_path):
    write(tmp_path / "f.txt", "one\ntwo\nthree\n")
    plain = "--- f.txt\t2024-01-01\n+++ f.txt\t2024-01-02\n@@ -1,3 +1,3 @@\n one\n-two\n+TWO\n three\n"
    res = apply_unified(plain, tmp_path, dry_run=False)
    assert res["ok"], res
    assert (tmp_path / "f.txt").read_text() == "one\nTWO\nthree\n"


def test_unified_edge_cases_spaces_no_eof_nl_and_delete_conflict(tmp_path):
    # binary file with space in name is detected (not silently skipped)
    bin_patch = unified_text("my dir/blob file.bin", b"\x00\x01", b"\x00\x02")
    res = apply_unified(bin_patch, tmp_path)
    assert not res["ok"] and res["errors"][0]["path"] == "my dir/blob file.bin"
    # editing top of a file without trailing newline preserves absence of trailing newline
    no_nl = OLD.rstrip("\n")
    edited = no_nl.replace("line 2\n", "line TWO\n")
    p = unified_text("no_nl.txt", no_nl.encode(), edited.encode())
    write(tmp_path / "no_nl.txt", no_nl)
    assert apply_unified(p, tmp_path, dry_run=False)["ok"]
    assert (tmp_path / "no_nl.txt").read_bytes() == edited.encode()
    # deletion patch refuses to delete when file content diverged
    del_patch = unified_text("gone.txt", b"original\n", None)
    write(tmp_path / "gone.txt", "modified upstream\n")
    res = apply_unified(del_patch, tmp_path, dry_run=False)
    assert not res["ok"] and (tmp_path / "gone.txt").exists()
