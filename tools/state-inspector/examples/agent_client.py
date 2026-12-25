"""Minimal agent-side client: spawn the inspector's JSON-RPC server and ask it questions.

Run from the tool directory:  python examples/agent_client.py
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent / "src"


class InspectorClient:
    def __init__(self, *server_args: str) -> None:
        import os

        existing = os.environ.get("PYTHONPATH", "")
        pythonpath = f"{SRC}{os.pathsep}{existing}" if existing else str(SRC)
        env = {**os.environ, "PYTHONPATH": pythonpath}
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "state_inspector", "serve", *server_args],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env,
        )
        self._id = 0

    def request(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        msg = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}}
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("inspector server closed stdout unexpectedly")
        return json.loads(line)

    def call(self, tool: str, **arguments) -> dict:
        resp = self.request("tools/call", {"name": tool, "arguments": arguments})
        if "error" in resp:
            raise RuntimeError(resp["error"]["message"])
        return json.loads(resp["result"]["content"][0]["text"])

    def close(self) -> None:
        try:
            self.request("shutdown")
        except Exception:
            pass
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            if self.proc.stdout:
                self.proc.stdout.close()
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)


def main() -> None:
    client = InspectorClient("--snapshot", str(HERE / "snapshots" / "after.json"))
    client.request("initialize", {"protocolVersion": "2024-11-05"})
    tools = client.request("tools/list")["result"]["tools"]
    print(f"{len(tools)} tools available: {', '.join(t['name'] for t in tools)}")
    print("who owns :6379 ->", client.call("port_owner", port=6379)["owners"][0]["process"])
    print("redis-server running ->", client.call("service_status", name="redis-server")["running"])
    print("Django ->", {k: v for k, v in client.call("package_info", name="django").items() if k in ("version", "satisfied")})
    print("dirty files ->", client.call("query", expr="git.unstaged")["result"])
    client.close()


if __name__ == "__main__":
    main()
