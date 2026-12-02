"""Read-only visitor access to the native dashboard using the demo identity."""

import http.client
import json
import os
import re
import threading
import time
from collections import deque
from http.server import ThreadingHTTPServer
from urllib.parse import urlsplit

from . import local, native_login
from .native_gateway import GatewayHandler

PUBLIC = os.environ["FRIEND_ORIGIN"]
READS = {
    "bookmarks.getBookmarks",
    "bookmarks.getBookmark",
    "bookmarks.searchBookmarks",
    "bookmarks.getBookmarkReadableContent",
    "bookmarks.getReadingProgress",
    "lists.list",
    "lists.stats",
    "lists.getPendingInvitations",
    "tags.list",
    "feeds.list",
    "users.settings",
    "users.whoami",
}
STATIC = re.compile(r"/(?:_next/static|icons|locales)/[\w./@-]+")
PREVIEW = re.compile(r"/dashboard/preview/[a-z0-9]+")
ASSET = re.compile(r"/api/assets/[a-zA-Z0-9-]+")
history = deque()
lock = threading.Lock()
cookie = ""
expires = 0


def demo_cookie():
    global cookie, expires
    with lock:
        if time.monotonic() >= expires:
            cookies = native_login.sign_in(
                credentials_path=local.DATA / "demo/login.json",
                public_origin=native_login.public_web_url(),
            )
            cookie = "; ".join(value.split(";", 1)[0] for value in cookies)
            expires = time.monotonic() + 3600
        return cookie


def allowed(path):
    if ".." in path or "%" in path or "//" in path:
        return False
    if path.startswith("/api/trpc/"):
        return set(path.removeprefix("/api/trpc/").split(",")) <= READS
    return (
        path
        in {
            "/dashboard/bookmarks",
            "/dashboard/search",
            "/favicon.ico",
            "/manifest.json",
            "/favicon.svg",
            "/manifest.webmanifest",
            "/_notebook/search.js",
            "/_notebook/search.css",
        }
        or STATIC.fullmatch(path)
        or PREVIEW.fullmatch(path)
        or ASSET.fullmatch(path)
    )


class FriendHandler(GatewayHandler):
    def _forward(self):
        headers = {
            key: self.headers[key]
            for key in (
                "RSC",
                "Next-Router-State-Tree",
                "Next-Router-Prefetch",
                "Accept",
            )
            if key in self.headers
        }
        headers["Cookie"] = demo_cookie()
        connection = http.client.HTTPConnection("web", 3000, timeout=45)
        try:
            connection.request("GET", self.path, headers=headers)
            reply = connection.getresponse()
            headers = [
                (k, v)
                for k, v in reply.getheaders()
                if k.lower() not in {"set-cookie", "access-control-allow-origin"}
            ]
            return reply.status, reply.reason, headers, reply.read()
        finally:
            connection.close()

    def _session_scope(self):
        return "demo"

    def handle_request(self):
        path = urlsplit(self.path).path
        if self.command == "GET" and path == "/":
            return self._send(302, "Found", [("Location", "/dashboard/bookmarks")], b"")
        if self.command == "POST" and path == "/_notebook/answer":
            if self.headers.get("Origin") != PUBLIC:
                return self.send_error(403)
            with lock:
                now = time.monotonic()
                while history and now - history[0] > 60:
                    history.popleft()
                if len(history) >= 12:
                    return self.send_error(429)
                history.append(now)
            # The base handler expects a loopback-origin submission.
            self.headers.replace_header("Origin", "http://" + self.headers["Host"])
            return self._answer_stream()
        if self.command == "GET" and path == "/api/auth/get-session":
            # Forward only the public identity needed by the avatar, never the session token.
            status, _, _, raw = self._forward()
            payload = (json.loads(raw) or {}) if status == 200 else {}
            user = payload.get("user")
            expiry = (payload.get("session") or {}).get("expiresAt")
            data = (
                {
                    "user": {k: user.get(k) for k in ("id", "name", "email", "image")},
                    "session": {"expiresAt": expiry},
                }
                if user and expiry
                else None
            )
            return self._send(
                200,
                "OK",
                [("Content-Type", "application/json"), ("Cache-Control", "no-store")],
                json.dumps(data).encode(),
            )
        if self.command == "GET" and allowed(path):
            return super().handle_request()
        self.send_error(403)

    do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = handle_request


if __name__ == "__main__":
    with ThreadingHTTPServer(("0.0.0.0", 8080), FriendHandler) as server:
        server.serve_forever()
