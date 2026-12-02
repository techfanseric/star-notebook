"""Visitor access to the native dashboard using the public Stars identity."""

import http.client
import json
import os
import re
import threading
import time
from collections import deque
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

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
    "lists.get",
    "lists.getListsOfBookmark",
    "lists.stats",
    "lists.getPendingInvitations",
    "tags.list",
    "tags.get",
    "feeds.list",
    "highlights.getAll",
    "highlights.getForBookmark",
    "highlights.search",
    "users.settings",
    "users.whoami",
}
STATIC = re.compile(r"/(?:_next/static|icons|locales)/[\w./@-]+")
DETAIL = re.compile(r"/dashboard/(?:preview|lists|tags)/[a-z0-9]+")
ASSET = re.compile(r"/api/assets/[a-zA-Z0-9-]+")
BOOKMARK_UPDATE = "/api/trpc/bookmarks.updateBookmark"
BOOKMARK_ID = re.compile(r"[a-zA-Z0-9-]{1,64}")
VISITOR_ASSETS = {
    "/_notebook/friend.css": ("friend.css", "text/css"),
    "/_notebook/friend.js": ("friend.js", "text/javascript"),
}
VISITOR_UI = (
    b'<link rel="stylesheet" href="/_notebook/friend.css">'
    b'<script defer src="/_notebook/friend.js"></script>'
)
history = deque()
lock = threading.Lock()
cookie = ""
expires = 0


def visitor_cookie():
    global cookie, expires
    with lock:
        if time.monotonic() >= expires:
            cookies = native_login.sign_in(
                credentials_path=local.DATA / local.PUBLIC_STARS_PROFILE / "login.json",
                public_origin=native_login.public_web_url(),
            )
            cookie = "; ".join(value.split(";", 1)[0] for value in cookies)
            expires = time.monotonic() + 3600
        return cookie


def allowed(path, query=""):
    if ".." in path or "%" in path or "//" in path:
        return False
    if path.startswith("/api/trpc/"):
        return set(path.removeprefix("/api/trpc/").split(",")) <= READS
    if path == "/_next/image":
        # Karakeep's optimizer serves the bundled placeholder. Keep arbitrary
        # remote image URLs away from this public proxy.
        return parse_qs(query, keep_blank_values=True).get("url") == ["/blur.avif"]
    return (
        path
        in {
            "/dashboard/bookmarks",
            "/dashboard/search",
            "/dashboard/archive",
            "/dashboard/favourites",
            "/dashboard/tags",
            "/dashboard/lists",
            "/dashboard/highlights",
            "/favicon.ico",
            "/manifest.json",
            "/favicon.svg",
            "/manifest.webmanifest",
            "/blur.avif",
            "/_notebook/search.js",
            "/_notebook/search.css",
        }
        or STATIC.fullmatch(path)
        or DETAIL.fullmatch(path)
        or ASSET.fullmatch(path)
    )


def bookmark_update(raw, *, batch):
    """Accept only reversible changes to a demo bookmark's flags."""
    try:
        entry = json.loads(raw)
        if batch:
            if set(entry) != {"0"}:
                return None
            entry = entry["0"]
        if set(entry) != {"json"}:
            return None
        fields = entry["json"]
        bookmark_id = fields["bookmarkId"]
        flags = {k: v for k, v in fields.items() if k != "bookmarkId"}
        if (
            not BOOKMARK_ID.fullmatch(bookmark_id)
            or not flags
            or flags.keys() - {"archived", "favourited"}
            or not all(isinstance(value, bool) for value in flags.values())
        ):
            return None
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None
    payload = {"json": {"bookmarkId": bookmark_id, **flags}}
    return json.dumps({"0": payload} if batch else payload).encode()


class FriendHandler(GatewayHandler):
    def _forward(self, *, path=None, body=None):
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
        headers["Cookie"] = visitor_cookie()
        if body is not None:
            headers["Content-Type"] = "application/json"
            headers["Origin"] = native_login.public_web_url()
        connection = http.client.HTTPConnection("web", 3000, timeout=45)
        try:
            connection.request(self.command, path or self.path, body, headers=headers)
            reply = connection.getresponse()
            headers = [
                (k, v)
                for k, v in reply.getheaders()
                if k.lower() not in {"set-cookie", "access-control-allow-origin"}
            ]
            content = reply.read()
            if urlsplit(self.path).path.startswith(
                "/dashboard/"
            ) and "text/html" in reply.getheader("Content-Type", ""):
                content = content.replace(b"</head>", VISITOR_UI + b"</head>", 1)
            return reply.status, reply.reason, headers, content
        finally:
            connection.close()

    def _session_scope(self):
        return local.PUBLIC_STARS_PROFILE

    def update_bookmark(self, query):
        if self.headers.get("Origin") != PUBLIC or query not in ("", "batch=1"):
            return self.send_error(403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self.send_error(400)
        if not 0 < length <= 2048 or self.headers.get("Transfer-Encoding"):
            return self.send_error(400)
        body = bookmark_update(self.rfile.read(length), batch=bool(query))
        if body is None:
            return self.send_error(403)
        path = BOOKMARK_UPDATE + ("?batch=1" if query else "")
        try:
            self._send(*self._forward(path=path, body=body))
        except (BrokenPipeError, ConnectionResetError):
            return
        except (OSError, http.client.HTTPException):
            self.send_error(502, "Karakeep unavailable")

    def handle_request(self):
        url = urlsplit(self.path)
        path = url.path
        if self.command == "GET" and path == "/":
            return self._send(302, "Found", [("Location", "/dashboard/bookmarks")], b"")
        if self.command == "GET" and path in VISITOR_ASSETS:
            filename, mime = VISITOR_ASSETS[path]
            return self._send(
                200,
                "OK",
                [
                    ("Content-Type", mime + "; charset=utf-8"),
                    ("Cache-Control", "no-cache"),
                ],
                Path(__file__).with_name(filename).read_bytes(),
            )
        if self.command == "POST" and path == BOOKMARK_UPDATE:
            return self.update_bookmark(url.query)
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
        if self.command == "GET" and allowed(path, url.query):
            return super().handle_request()
        self.send_error(403)

    do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = handle_request


if __name__ == "__main__":
    with ThreadingHTTPServer(("0.0.0.0", 8080), FriendHandler) as server:
        server.serve_forever()
