"""Serve the local quick-start page and its narrowly scoped collection actions."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import guide_actions as actions
from . import local, magpie, native_login
from .guide_auth import local_key, sign, valid

ASSETS = {
    "/assist": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
LIBRARY_ACTIONS = {"/api/search", "/api/digest", "/api/magpie/answer"}
PERSONAL_ACTIONS = {"/api/clip", "/api/sync", "/api/watch"}
SESSION_AGE = 30 * 24 * 3600


class RequestError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class SyncJob:
    def __init__(self):
        self.lock = threading.Lock()
        self.job = None

    def snapshot(self):
        with self.lock:
            return self.job

    def start(self, username):
        account = actions.github_account(username)
        with self.lock:
            if self.job and self.job["status"] == "running":
                if self.job["account"] == account:
                    return self.job
                raise RequestError(409, "另一个账号正在同步，完成后可以添加这个账号。")
            self.job = {"status": "running", "account": account}
            threading.Thread(target=self.run, args=(account,), daemon=True).start()
            return self.job

    def run(self, account):
        try:
            result = {"status": "done", **actions.sync(account)}
        except (ValueError, RuntimeError) as error:
            result = {"status": "error", "account": account, "error": str(error)}
        except Exception:  # noqa: BLE001 - always release the job slot, including on unexpected failures.
            result = {
                "status": "error",
                "account": account,
                "error": "同步中断，请稍后再试。",
            }
        with self.lock:
            self.job = result


class GuideServer(ThreadingHTTPServer):
    def __init__(self, address, port):
        super().__init__(address, GuideHandler)
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.sync_job = SyncJob()
        self.native_tickets = native_login.TicketStore()


class GuideHandler(BaseHTTPRequestHandler):
    timeout = 12

    def log_message(self, fmt, *args):
        # Requests can contain collection and account information.
        pass

    def send_payload(self, status, content, kind):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(content)

    def send_json(self, status, data):
        self.send_payload(
            status,
            json.dumps(data, ensure_ascii=False).encode(),
            "application/json; charset=utf-8",
        )

    def send_redirect(self, location):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()

    def native_login(self):
        query = parse_qs(urlsplit(self.path).query, keep_blank_values=False)
        ticket = query.get("ticket", [""])[0]
        if not self.server.native_tickets.consume(ticket, local_key()):
            self.send_redirect(native_login.public_web_url() + "/signin")
            return
        try:
            cookies = native_login.sign_in()
        except native_login.NativeLoginError:
            self.send_redirect(native_login.public_web_url() + "/signin")
            return
        self.send_response(303)
        for cookie in cookies:
            # Better Auth emits host-only cookies. Forwarding the complete
            # attribute string preserves HttpOnly, SameSite and Max-Age.
            self.send_header("Set-Cookie", cookie)
        self.send_header(
            "Location", native_login.public_web_url() + "/dashboard/search?mode=hybrid"
        )
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()

    def body(self):
        if self.headers.get_content_type() != "application/json":
            raise RequestError(415, "请通过本机收藏入口提交。")
        length = self.headers.get("Content-Length", "")
        if not re.fullmatch(r"[0-9]{1,6}", length) or int(length) > 16384:
            raise RequestError(413, "输入过长，请缩短后重试。")
        try:
            data = json.loads(self.rfile.read(int(length)))
        except (ValueError, RecursionError):
            raise RequestError(400, "输入格式有误，请刷新页面重试。") from None
        if not isinstance(data, dict):
            raise RequestError(400, "输入格式有误，请刷新页面重试。")
        return data

    def dispatch(self):
        host = self.headers.get("Host", "")
        if host not in self.server.hosts:
            raise RequestError(403, "请从本机打开收藏入口。")
        path = urlsplit(self.path).path
        query = parse_qs(urlsplit(self.path).query)
        if self.command == "GET" and path == "/native-login":
            self.native_login()
            return
        if self.command == "GET" and path == "/" and query.get("demo") != ["1"]:
            # Preserve old Finder/bookmark links while making Karakeep the
            # canonical interface. Existing native cookies continue through
            # this redirect, and unauthenticated browsers land at sign-in when
            # Karakeep checks the dashboard.
            self.send_redirect(native_login.public_web_url() + "/dashboard/search?mode=hybrid")
            return
        if self.command == "GET" and (
            path in ASSETS or (path == "/" and query.get("demo") == ["1"])
        ):
            filename, kind = ASSETS.get(
                path, ("index.html", "text/html; charset=utf-8")
            )
            self.send_payload(
                200, (local.ROOT / "onboarding" / filename).read_bytes(), kind
            )
            return
        scheme, _, token = self.headers.get("Authorization", "").partition(" ")
        personal = scheme == "Bearer" and valid(token, local_key(), "session")
        if self.command == "GET" and path == "/api/magpie/models":
            self.send_json(200, magpie.catalog())
            return
        if self.command == "GET" and path == "/api/state":
            self.send_json(
                200,
                dict(
                    actions.state(personal),
                    job=self.server.sync_job.snapshot() if personal else None,
                ),
            )
            return
        if self.command != "POST" or path not in LIBRARY_ACTIONS | PERSONAL_ACTIONS | {
            "/api/unlock"
        }:
            raise RequestError(404, "没有这个页面。")
        if self.headers.get("Origin") != f"http://{host}":
            raise RequestError(403, "请从本机收藏页面提交。")
        data = self.body()
        if path == "/api/unlock":
            key = local_key()
            if not valid(data.get("key"), key, "launch"):
                raise RequestError(403, "请在 Finder 中重新双击「打开我的收藏.app」。")
            self.send_json(
                200, {"session": sign(key, "session", int(time.time()) + SESSION_AGE)}
            )
            return
        scope = data.get("scope") if path in LIBRARY_ACTIONS else "personal"
        if scope not in ("personal", "demo"):
            raise RequestError(400, "请选择要使用的收藏库。")
        if scope == "personal" and not personal:
            raise RequestError(403, "请双击「打开我的收藏.app」进入个人收藏。")
        if path == "/api/sync":
            self.send_json(
                202, {"job": self.server.sync_job.start(data.get("username"))}
            )
            return
        if path == "/api/search":
            result = actions.search(scope, data.get("query"))
        elif path == "/api/digest":
            result = actions.recent_digest(scope)
        elif path == "/api/magpie/answer":
            result = magpie.answer(
                scope, data.get("kind"), data.get("query"), data.get("model")
            )
        elif path == "/api/watch":
            result = actions.watch(data.get("project"))
        else:
            result = actions.clip(data.get("url"))
        self.send_json(200, result)

    def handle_request(self):
        try:
            self.dispatch()
        except (ConnectionError, TimeoutError):
            return
        except RequestError as error:
            self.send_json(error.status, {"error": str(error)})
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
        except RuntimeError as error:
            self.send_json(503, {"error": str(error)})
        except Exception:  # noqa: BLE001 - keep internal exceptions out of browser responses.
            self.send_json(500, {"error": "收藏服务暂时无法处理，请稍后再试。"})

    do_GET = do_POST = handle_request


if __name__ == "__main__":
    os.umask(0o077)
    bind = os.environ.get("GUIDE_BIND", "127.0.0.1")
    with GuideServer(
        (bind, 8090), int(os.environ.get("GUIDE_PORT", "13872"))
    ) as server:
        server.serve_forever()
