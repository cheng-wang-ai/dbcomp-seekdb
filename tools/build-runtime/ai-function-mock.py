#!/usr/bin/env python3
"""Small deterministic HTTP service for the repository's AI function mysqltest."""

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def embedding(dimension):
    return [0.0] * dimension


def response_for(path, body):
    if path.endswith("/chat/completions"):
        return {"choices": [{"message": {"content": "mock completion"}}]}
    if path.endswith("/embeddings"):
        inputs = body.get("input", [])
        if not isinstance(inputs, list):
            inputs = [inputs]
        dimension = int(body.get("dimensions", 768))
        return {
            "data": [
                {"index": index, "embedding": embedding(dimension)}
                for index, _ in enumerate(inputs)
            ]
        }
    if path.endswith("/rerank"):
        documents = body.get("documents", [])
        return {
            "results": [
                {"index": index, "relevance_score": 1.0 / (index + 1)}
                for index, _ in enumerate(documents)
            ]
        }
    if path.endswith("/api/generate"):
        return {"response": "mock completion"}
    if path.endswith("/api/embed"):
        inputs = body.get("input", [])
        if not isinstance(inputs, list):
            inputs = [inputs]
        return {"embeddings": [embedding(8) for _ in inputs]}
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--log", type=Path, required=True)
    args = parser.parse_args()
    args.log.parent.mkdir(parents=True, exist_ok=True)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, _format, *_args):
            return

        def do_GET(self):
            payload = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self):
            size = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(size)
            try:
                body = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                body = {}
            with args.log.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"path": self.path, "body": body}, ensure_ascii=False) + "\n")
            result = response_for(self.path, body)
            status = 200 if result is not None else 404
            payload = json.dumps(result or {"error": "unknown path"}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    ThreadingHTTPServer(("0.0.0.0", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
