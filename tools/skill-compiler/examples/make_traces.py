"""Generate the example IronTrace runs used by the Skill Compiler examples and tests.

* ``traces/invoice/``: copies of the Flight Recorder sample runs (success, variant, failure)
* ``traces/backup/``: back up a config file; the ``notify`` step only happens when a
  ``channel`` input is given (optional step + learned condition, basename/path joins)
* ``traces/triage/``: label open issues with an LLM classification (for-each over a list
  of dict items, including a run with a single issue)

The files are deterministic; run ``python examples/make_traces.py`` to regenerate them.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent


class TraceWriter:
    """Tiny stand-alone IronTrace writer (keeps this tool independent of the Flight Recorder)."""

    def __init__(self, run_id: str, goal: str, agent: str, inputs: dict[str, Any], start: float) -> None:
        self.run_id = run_id
        self.t = start
        self.seq = 0
        self.calls = 0
        self.lines: list[str] = []
        self.emit("run_start", {"goal": goal, "agent": agent, "inputs": inputs})

    def emit(self, type_: str, data: dict[str, Any], **extra: Any) -> None:
        ev = {"v": 1, "run_id": self.run_id, "seq": self.seq, "ts": round(self.t, 3), "type": type_, **extra,
              "data": data}
        self.lines.append(json.dumps(ev, separators=(",", ":")))
        self.seq += 1
        self.t += 0.01

    def tool(self, name: str, args: dict[str, Any], output: Any, *, ok: bool = True, error: str | None = None,
             latency: float = 5.0) -> Any:
        self.calls += 1
        cid, sid = f"c{self.calls}", f"s{self.calls}"
        self.emit("tool_call", {"tool": name, "args": args, "call_id": cid}, span_id=sid)
        res: dict[str, Any] = {"call_id": cid, "ok": ok, "output": output, "latency_ms": latency}
        if error:
            res["error"] = error
        self.emit("tool_result", res, span_id=sid)
        return output

    def llm(self, prompt: str, response: str, model: str = "small-model") -> str:
        self.emit("llm_call", {"model": model, "prompt": prompt, "response": response,
                               "tokens_in": max(1, len(prompt) // 4), "tokens_out": max(1, len(response) // 4),
                               "latency_ms": 300.0})
        return response

    def decision(self, thought: str) -> None:
        self.emit("decision", {"thought": thought})

    def end(self, status: str, outcome: Any, summary: str | None = None) -> str:
        data: dict[str, Any] = {"status": status, "outcome": outcome}
        if summary:
            data["summary"] = summary
        self.emit("run_end", data)
        return "\n".join(self.lines) + "\n"


# ------------------------------------------------------------------ backup
FILES = {
    "/etc/app/config.yaml": "port: 8080\nworkers: 4\n",
    "/etc/db/postgres.conf": "max_connections = 200\nshared_buffers = 1GB\n",
    "/srv/web/nginx.conf": "worker_processes auto;\nevents { worker_connections 1024; }\n",
}


def backup_run(run_id: str, inputs: dict[str, Any], start: float) -> str:
    w = TraceWriter(run_id, "Back up a configuration file and notify the team", "ops-agent", inputs, start)
    w.decision("Read the source file first so the checksum matches what we copy")
    content = w.tool("read_file", {"path": inputs["src"]}, FILES[inputs["src"]])
    digest = "sha256:" + hashlib.sha256(content.encode()).hexdigest()[:16]
    w.tool("checksum", {"content": content}, digest)
    name = inputs["src"].rsplit("/", 1)[-1]
    written = w.tool("write_file", {"path": f"{inputs['dest_dir']}/{name}", "content": content},
                     {"path": f"{inputs['dest_dir']}/{name}", "bytes": len(content)})
    if inputs.get("channel"):
        w.decision("A channel was given, so tell people where the backup is")
        w.tool("notify", {"channel": inputs["channel"],
                          "message": f"Backed up {inputs['src']} to {written['path']} ({digest})"}, {"delivered": True})
    return w.end("success", {"backup": written["path"], "checksum": digest})


# ------------------------------------------------------------------ triage
ISSUES = {
    "acme/web": [
        {"number": 101, "title": "Crash when saving profile", "body": "Stack trace attached, happens every time."},
        {"number": 102, "title": "Add dark mode", "body": "Would love a dark theme for night use."},
        {"number": 103, "title": "How do I reset my password?", "body": "Cannot find the option."},
    ],
    "acme/api": [
        {"number": 7, "title": "Timeout on /v1/orders", "body": "Requests over 30s fail with 504."},
        {"number": 9, "title": "Support pagination cursors", "body": "Offsets are slow on big tables."},
    ],
    "acme/cli": [
        {"number": 55, "title": "Install fails on Windows", "body": "pip error about long paths."},
    ],
}
LABELS = {101: "bug", 102: "feature", 103: "question", 7: "bug", 9: "feature", 55: "bug"}


def triage_run(run_id: str, repo: str, start: float, *, fail: bool = False) -> str:
    inputs = {"repo": repo}
    w = TraceWriter(run_id, "Label open issues by type and post a summary", "triage-agent", inputs, start)
    issues = w.tool("list_issues", {"repo": repo, "state": "open"}, ISSUES[repo])
    labels = []
    for issue in issues:
        label = w.llm("Classify this GitHub issue as bug, feature or question. Reply with one word.\n"
                      f"Title: {issue['title']}\nBody: {issue['body']}", LABELS[issue["number"]])
        if fail:
            w.tool("add_label", {"repo": repo, "number": issue["number"], "label": label}, None, ok=False,
                   error="PermissionError: token lacks triage scope")
            return w.end("failure", None, "PermissionError: token lacks triage scope")
        w.tool("add_label", {"repo": repo, "number": issue["number"], "label": label}, {"ok": True})
        labels.append(label)
    w.tool("post_summary", {"repo": repo, "text": f"Labelled {len(issues)} issues: " + ", ".join(labels)},
           {"url": f"https://example.invalid/{repo}/summary"})
    return w.end("success", {"labelled": len(issues), "labels": labels})


def main() -> int:
    out = HERE / "traces"
    (out / "backup").mkdir(parents=True, exist_ok=True)
    (out / "triage").mkdir(parents=True, exist_ok=True)
    backups = {
        "backup-app-notify": {"src": "/etc/app/config.yaml", "dest_dir": "/backups/2026-12-01", "channel": "#ops"},
        "backup-db-quiet": {"src": "/etc/db/postgres.conf", "dest_dir": "/backups/2026-12-02"},
        "backup-web-notify": {"src": "/srv/web/nginx.conf", "dest_dir": "/mnt/archive/web", "channel": "#infra"},
    }
    for i, (rid, inputs) in enumerate(backups.items()):
        (out / "backup" / f"{rid}.jsonl").write_text(backup_run(rid, inputs, 1766700000.0 + i * 100),
                                                    encoding="utf-8", newline="\n")
    triage = {"triage-web": ("acme/web", False), "triage-api": ("acme/api", False),
              "triage-cli": ("acme/cli", False), "triage-web-failed": ("acme/web", True)}
    for i, (rid, (repo, fail)) in enumerate(triage.items()):
        (out / "triage" / f"{rid}.jsonl").write_text(triage_run(rid, repo, 1766800000.0 + i * 100, fail=fail),
                                                    encoding="utf-8", newline="\n")
    print(f"wrote {len(backups)} backup and {len(triage)} triage traces under {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
