"""Route native host-role SDK requests through per-role DeepSeek ledgers."""

from collections import Counter
import json
from contextlib import contextmanager
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import secrets
from threading import Thread


@contextmanager
def role_relay(providers, episode):
    """The native child receives loopback credentials scoped to this episode."""
    keys = {role: secrets.token_urlsafe(32) for role in providers}
    successful = Counter()
    attempts = Counter()
    failures = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            role = self.path.split("/")[1]
            if (
                role not in keys
                or self.path != f"/{role}/v1/chat/completions"
                or not compare_digest(self.headers.get("Authorization", ""), "Bearer " + keys[role])
            ):
                self.send_error(403)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 2 * 1024 * 1024:
                    raise ValueError("Invalid chat request size")
                body = json.loads(self.rfile.read(length))
                if body.get("model") != "deepseek-flash" or body.get("stream", False):
                    raise ValueError("Host roles require non-streaming deepseek-flash")
                provider = providers[role]
                arguments = {
                    key: body[key]
                    for key in ("model", "messages", "temperature", "tools", "tool_choice", "response_format")
                    if key in body
                }
                requested = body.get("max_tokens", body.get("max_completion_tokens")) or 2048
                arguments["max_tokens"] = min(requested, provider.budget.per_call_output)
                attempts[role] += 1
                response = provider.invoke("chat", arguments, f"{episode}-{role}-{attempts[role]}")
                if response["choices"][0]["finish_reason"] not in ("stop", "tool_calls"):
                    raise ValueError("Incomplete host role reply")
                result = json.dumps(response).encode()
                successful[role] += 1
            except Exception as exc:
                failures.append({"role": role, "error_type": type(exc).__name__})
                self.send_error(502, "Host inference failed")
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(result)))
            self.end_headers()
            self.wfile.write(result)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield (
                {
                    role: {
                        "model_name": "deepseek-flash",
                        "api_key": key,
                        "base_url": f"http://127.0.0.1:{server.server_port}/{role}/v1",
                        "temperature": 0,
                        "num_retries": 0,
                    }
                    for role, key in keys.items()
                },
                successful,
                failures,
            )
        finally:
            server.shutdown()
            thread.join()
