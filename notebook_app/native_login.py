"""Single-use browser handoff to Karakeep's native Better Auth session."""

from __future__ import annotations

import http.client
import json
import os
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import local
from .guide_auth import sign_ticket, valid_ticket

TICKET_AGE = 90


class NativeLoginError(RuntimeError):
    """Raised when the local Karakeep login cannot be completed."""


class TicketStore:
    """Keep issued native tickets single-use for the lifetime of the guide."""

    def __init__(self):
        self._lock = threading.Lock()
        self._used = {}

    def issue(self, key, now=None):
        now = time.time() if now is None else now
        expires = int(now) + TICKET_AGE
        return sign_ticket(key, "native-login", expires)

    def consume(self, token, key, now=None):
        now = time.time() if now is None else now
        if not valid_ticket(token, key, "native-login", now=now):
            return False
        with self._lock:
            self._used = {
                value: expiry for value, expiry in self._used.items() if expiry > now
            }
            if token in self._used:
                return False
            expires = int(token.split(".", 1)[0])
            self._used[token] = expires
            return True


def _url_from_env(name, default):
    value = os.environ.get(name, default).rstrip("/")
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise NativeLoginError("本机收藏库地址配置有误。")
    return value


def public_web_url():
    return _url_from_env("NOTEBOOK_PUBLIC_URL", "http://127.0.0.1:13871")


def internal_web_url():
    return _url_from_env("NOTEBOOK_INTERNAL_URL", public_web_url())


def _connection(parsed):
    if parsed.scheme == "https":
        return http.client.HTTPSConnection(parsed.hostname, parsed.port, timeout=8)
    return http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=8)


def _credentials(path=None):
    path = Path(path or (local.DATA / "personal" / "login.json"))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as error:
        raise NativeLoginError("个人收藏库登录信息不可用。") from error
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("email"), str)
        or not isinstance(data.get("password"), str)
        or not data["email"]
        or not data["password"]
    ):
        raise NativeLoginError("个人收藏库登录信息不可用。")
    return {"email": data["email"], "password": data["password"], "rememberMe": True}


def sign_in(*, credentials_path=None, internal_url=None, public_origin=None):
    """Sign in server-side and return only the native Set-Cookie headers."""
    internal_url = internal_url or internal_web_url()
    public_origin = public_origin or public_web_url()
    parsed = urlsplit(internal_url)
    if parsed.path or parsed.query or parsed.fragment:
        raise NativeLoginError("本机收藏库地址配置有误。")
    connection = _connection(parsed)
    try:
        body = json.dumps(_credentials(credentials_path), separators=(",", ":"))
        connection.request(
            "POST",
            "/api/auth/sign-in/email",
            body,
            {
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Origin": public_origin,
            },
        )
        reply = connection.getresponse()
        cookies = [
            value for key, value in reply.getheaders() if key.lower() == "set-cookie"
        ]
        reply.read()
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise NativeLoginError("收藏库登录服务暂时无法连接。") from error
    finally:
        connection.close()
    if reply.status != 200 or not cookies:
        raise NativeLoginError("个人收藏库登录失败。")
    return cookies
