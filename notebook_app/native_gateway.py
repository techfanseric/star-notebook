"""Serve Karakeep and stream the personal library answer alongside native search."""

import http.client
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from . import local, magpie

UPSTREAM_HOST = os.environ.get("KARAKEEP_UPSTREAM_HOST", "web")
UPSTREAM_PORT = int(os.environ.get("KARAKEEP_UPSTREAM_PORT", "3000"))
ASSETS = {
    "/_notebook/search.js": ("search.js", "text/javascript"),
    "/_notebook/search.css": ("search.css", "text/css"),
}
SEARCH_UI = (
    b'<link rel="stylesheet" href="/_notebook/search.css">'
    b'<script defer src="/_notebook/search.js"></script>'
)


class GatewayHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def _forward(self):
        body = b""
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length:
            body = self.rfile.read(length)
        headers = {
            key: value
            for key, value in self.headers.items()
            if key.lower()
            not in {"host", "connection", "content-length", "accept-encoding"}
        }
        headers["Host"] = f"{UPSTREAM_HOST}:{UPSTREAM_PORT}"
        connection = http.client.HTTPConnection(
            UPSTREAM_HOST, UPSTREAM_PORT, timeout=90
        )
        try:
            connection.request(self.command, self.path, body=body, headers=headers)
            response = connection.getresponse()
            data = response.read()
            return response.status, response.reason, response.getheaders(), data
        finally:
            connection.close()

    def _send(self, status, reason, headers, body):
        self.send_response(status, reason)
        skip = {
            "connection",
            "keep-alive",
            "transfer-encoding",
            "content-length",
            "content-encoding",
        }
        for key, value in headers:
            if key.lower() not in skip:
                self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _session_scope(self):
        # Match a real signed-in Karakeep account to its local catalogue.
        connection = http.client.HTTPConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=5)
        try:
            connection.request(
                "GET",
                "/api/auth/get-session",
                headers={"Cookie": self.headers.get("Cookie", "")},
            )
            reply = connection.getresponse()
            session = json.loads(reply.read()) if reply.status == 200 else None
        finally:
            connection.close()
        if not session or not session.get("user"):
            return None
        for scope in ("personal", "demo"):
            path = local.DATA / scope / "login.json"
            if (
                path.exists()
                and json.loads(path.read_text())["email"] == session["user"]["email"]
            ):
                return scope
        return None

    def _answer_stream(self):
        if self.headers.get("Origin") != "http://" + self.headers.get("Host", ""):
            return self.send_error(403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096:
                raise ValueError
            query = json.loads(self.rfile.read(length)).get("query")
            if not isinstance(query, str) or not 0 < len(query.strip()) <= 500:
                raise ValueError
        except (ValueError, AttributeError):
            return self.send_error(400)
        scope = self._session_scope()
        if not scope:
            return self.send_error(403)
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        def emit(**event):
            self.wfile.write((json.dumps(event, ensure_ascii=False) + "\n").encode())
            self.wfile.flush()

        try:
            result = magpie.answer(
                scope, "search", query, None, progress=lambda label: emit(step=label)
            )
            emit(result=result)
        except (ConnectionResetError, BrokenPipeError):
            return
        except (ValueError, RuntimeError) as exc:
            emit(error=str(exc))
        except Exception:  # noqa: BLE001 - terminate the stream without disclosing backend errors
            emit(error="本次回答中断，请重试。")

    def handle_request(self):
        path = urlsplit(self.path).path
        try:
            if self.command == "POST" and path == "/_notebook/answer":
                return self._answer_stream()
            if self.command == "GET" and path in ASSETS:
                name, mime = ASSETS[path]
                return self._send(
                    200,
                    "OK",
                    [
                        ("Content-Type", mime + "; charset=utf-8"),
                        ("Cache-Control", "no-cache"),
                    ],
                    Path(__file__).with_name(name).read_bytes(),
                )
            status, reason, headers, body = self._forward()
            if (
                status == 200
                and path.startswith("/dashboard")
                and any(
                    k.lower() == "content-type" and "text/html" in v for k, v in headers
                )
            ):
                body = body.replace(b"</head>", SEARCH_UI + b"</head>", 1)
            self._send(status, reason, headers, body)
        except (BrokenPipeError, ConnectionResetError):
            return
        except (OSError, http.client.HTTPException):
            self.send_error(502, "Karakeep unavailable")

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_request


def main():
    bind = os.environ.get("GATEWAY_BIND", "0.0.0.0")
    port = int(os.environ.get("GATEWAY_PORT", "8080"))
    with ThreadingHTTPServer((bind, port), GatewayHandler) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
