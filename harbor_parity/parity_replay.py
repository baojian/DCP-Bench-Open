"""Local, unbilled Chat Completions fixture for exercising the real terminal agent."""
import base64
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
from threading import Thread
import time


@contextmanager
def replay_endpoint(model: Path, exchange_log: Path, instruction: str):
    payload = base64.b64encode(model.read_bytes()).decode("ascii")
    exchanges = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            messages = request["messages"]
            content = [m["content"] for m in messages if isinstance(m.get("content"), str)]
            exchanges.append({
                "time_unix": time.time(), "path": self.path, "model": request["model"],
                "temperature": request.get("temperature"), "thinking": request.get("thinking"),
                "reasoning": request.get("reasoning"), "provider": request.get("provider"),
                "message_count": len(messages),
                "contains_public_instruction": any(instruction.strip() in text for text in content),
                "messages_sha256": hashlib.sha256(json.dumps(messages, sort_keys=True).encode()).hexdigest(),
            })
            exchange_log.write_text(json.dumps(exchanges, indent=2) + "\n")
            # Terminus requests a separate confirmation after the first completion.
            commands = []
            if len(exchanges) == 1:
                commands = [{"keystrokes": f"printf %s '{payload}' | base64 -d > /workspace/model.py\n",
                             "duration": 0.5}]
            answer = {"analysis": "Local replay of a saved benchmark control.",
                      "plan": "Write the supplied file and finish.", "commands": commands,
                      "task_complete": True}
            body = json.dumps({"id": f"local-replay-{len(exchanges)}", "object": "chat.completion",
                               "created": int(time.time()), "model": "local-saved-model-replay",
                               "choices": [{"index": 0, "message": {"role": "assistant",
                                            "content": json.dumps(answer)}, "finish_reason": "stop"}],
                               "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1"
        finally:
            server.shutdown()
            thread.join()
