"""A tiny fake Ollama + OpenAI-compatible server for tests (127.0.0.1, random port)."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class FakeLLMServer:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str, Any]] = []
        self.fail_next = 0  # respond 500 to the next N generation calls
        self.delay = 0.0
        self.mode = "ok"  # ok | badjson | jsonlines | error_field | no_choices
        self.reply = "42"
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:  # silence
                pass

            def _send(self, code: int, body: Any, raw: bool = False) -> None:
                data = body.encode() if raw else json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                outer.requests.append(("GET", self.path, dict(self.headers)))
                if self.path == "/api/tags":
                    self._send(200, {"models": [{"name": "llama3.1:8b"}, {"name": "qwen2.5:7b"}]})
                elif self.path == "/v1/models":
                    self._send(200, {"object": "list", "data": [{"id": "local-model"}, {"id": "phi-4"}]})
                else:
                    self._send(404, {"error": "not found"})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length) or b"{}")
                outer.requests.append(("POST", self.path, payload))
                if outer.delay:
                    time.sleep(outer.delay)
                if outer.fail_next > 0:
                    outer.fail_next -= 1
                    self._send(500, {"error": "overloaded"})
                    return
                if outer.mode == "badjson":
                    self._send(200, "this is not json", raw=True)
                    return
                if self.path == "/api/chat":
                    if outer.mode == "jsonlines":
                        lines = [json.dumps({"message": {"role": "assistant", "content": part}, "done": False})
                                 for part in ("4", "2")]
                        lines.append(json.dumps({"done": True, "eval_count": 2, "prompt_eval_count": 9}))
                        self._send(200, "\n".join(lines), raw=True)
                        return
                    if outer.mode == "error_field":
                        self._send(200, {"error": "model not found"})
                        return
                    self._send(200, {"model": payload["model"], "message": {"role": "assistant", "content": outer.reply},
                                     "done": True, "prompt_eval_count": 11, "eval_count": 3,
                                     "eval_duration": 30_000_000})
                elif self.path == "/api/generate":
                    self._send(200, {"model": payload["model"], "response": outer.reply, "done": True,
                                     "prompt_eval_count": 7, "eval_count": 2, "context": [1, 2, 3]})
                elif self.path == "/v1/chat/completions":
                    if outer.mode == "no_choices":
                        self._send(200, {"choices": []})
                        return
                    if outer.mode == "error_field":
                        self._send(200, {"error": {"message": "bad model"}})
                        return
                    self._send(200, {"id": "x", "choices": [{"index": 0, "message": {"role": "assistant",
                                     "content": outer.reply}, "finish_reason": "stop"}],
                                     "usage": {"prompt_tokens": 12, "completion_tokens": 4},
                                     "timings": {"predicted_ms": 40.0}})
                else:
                    self._send(404, {"error": "not found"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> "FakeLLMServer":
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
