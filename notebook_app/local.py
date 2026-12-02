"""Profile-local credentials, HTTP access and persistent state."""

import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import sqlite3
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("NOTEBOOK_DATA", ROOT / ".local"))
PUBLIC_STARS_PROFILE = "shared-stars"
HTTP = build_opener(ProxyHandler({}))


def site_url():
    if os.getenv("NOTEBOOK_INTERNAL_URL"):
        return os.environ["NOTEBOOK_INTERNAL_URL"].rstrip("/")
    config = ROOT / ".env"
    port = (
        next(
            (
                s.split("=", 1)[1]
                for s in config.read_text().splitlines()
                if s.startswith("WEB_PORT=")
            ),
            "13871",
        )
        if config.exists()
        else "13871"
    )
    return f"http://127.0.0.1:{int(port)}"


def profile_dir(name):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", name):
        raise ValueError(
            "Profile names use lowercase letters, digits, hyphens and underscores."
        )
    path = DATA / name
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


@contextlib.contextmanager
def exclusive(path, *, wait=True):
    with (path / "operation.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        yield


def save_private(path, data):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def http(method, path, body=None, key=None):
    headers = {"Content-Type": "application/json", "Origin": site_url()}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = Request(
        site_url() + path,
        data=None if body is None else json.dumps(body).encode(),
        headers=headers,
        method=method,
    )
    with HTTP.open(req, timeout=45) as response:
        raw = response.read()
        return json.loads(raw) if raw else None


def bootstrap(name):
    folder = profile_dir(name)
    with exclusive(folder):
        path = folder / "login.json"
        if not path.exists():
            save_private(
                path,
                {
                    "email": f"{name}@star-notebook.local",
                    "password": secrets.token_urlsafe(25),
                },
            )
        login = json.loads(path.read_text())
        for attempt in range(60):
            try:
                http("GET", "/api/health")
                break
            except (URLError, TimeoutError, ConnectionError):
                if attempt == 59:
                    raise
                time.sleep(1)
        if (folder / "keys.json").exists():
            Client(folder).request("GET", "/bookmarks?limit=1")
            return
        try:
            http(
                "POST",
                "/api/auth/sign-up/email",
                dict(login, name="Star Notebook " + name),
            )
        except HTTPError as exc:
            if exc.code not in (400, 409, 422):
                raise
        keys = {}
        for role, scopes in [
            ("reader", ["bookmarks:read", "tags:read", "lists:read"]),
            (
                "writer",
                [
                    "bookmarks:readwrite",
                    "tags:readwrite",
                    "lists:readwrite",
                    "feeds:readwrite",
                ],
            ),
        ]:
            reply = http(
                "POST",
                "/api/trpc/apiKeys.exchange",
                {"json": dict(login, keyName="star-notebook-" + role, scopes=scopes)},
            )
            keys[role] = reply["result"]["data"]["json"]["key"]
        save_private(folder / "keys.json", keys)


class Client:
    def __init__(self, folder):
        path = folder / "keys.json"
        if not path.exists():
            raise ValueError("请先为这个资料库运行 bin/notebook init")
        self.keys = json.loads(path.read_text())

    def request(self, method, path, body=None):
        return http(
            method,
            "/api/v1" + path,
            body,
            self.keys[
                "reader"
                if method == "GET" and not path.startswith("/feeds")
                else "writer"
            ],
        )

    def search(self, q, mode="hybrid", limit=10):
        return self.request(
            "GET",
            "/bookmarks/search?"
            + urlencode({"q": q, "searchMode": mode, "limit": limit}),
        )["bookmarks"]


def database(folder):
    db = sqlite3.connect(folder / "state.sqlite3", timeout=45)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("""CREATE TABLE IF NOT EXISTS saved_text (fingerprint TEXT PRIMARY KEY, bookmark_id TEXT NOT NULL);
                        CREATE TABLE IF NOT EXISTS scheduled (account TEXT PRIMARY KEY, needs_token INTEGER NOT NULL DEFAULT 0);
                        CREATE TABLE IF NOT EXISTS audio (url TEXT PRIMARY KEY,title TEXT NOT NULL,minutes INTEGER NOT NULL,topic TEXT NOT NULL);""")
    if "needs_token" not in {
        col[1] for col in db.execute("PRAGMA table_info(scheduled)")
    }:
        db.execute(
            "ALTER TABLE scheduled ADD COLUMN needs_token INTEGER NOT NULL DEFAULT 0"
        )
    return db


def public_url(raw):
    url = urlsplit(raw)
    if (
        url.scheme not in ("http", "https")
        or not url.hostname
        or url.username
        or url.password
    ):
        raise ValueError("需要一个 http(s) 来源链接")
    return raw


def recover_text(client, title, url, text):
    # A previous write may have succeeded remotely before its ID was recorded locally.
    seen = set()
    query = {"limit": 100, "includeContent": "true"}
    while True:
        page = client.request("GET", "/bookmarks?" + urlencode(query))
        for entry in page["bookmarks"]:
            content = entry["content"]
            if (
                content["type"] == "text"
                and entry.get("title") == title
                and content.get("sourceUrl") == url
                and content.get("text") == text
            ):
                return entry["id"]
        cursor = page.get("nextCursor")
        if not cursor:
            return None
        if cursor in seen:
            raise RuntimeError("书签分页重复，已停止恢复。")
        seen.add(cursor)
        query["cursor"] = cursor


def save_link(client, url, title=None):
    public_url(url)
    payload = {"type": "link", "url": url, "source": "api"}
    if title is not None:
        payload["title"] = title
    return client.request("POST", "/bookmarks", payload)["id"]


def save_item(db, client, title, url, text=None):
    if not text:
        if not url:
            raise ValueError("请提供内容或网页链接")
        return save_link(client, url, title)
    if url:
        public_url(url)
    fingerprint = hashlib.sha256(
        json.dumps([title, url, text], ensure_ascii=False).encode()
    ).hexdigest()
    existing = db.execute(
        "SELECT bookmark_id FROM saved_text WHERE fingerprint=?", (fingerprint,)
    ).fetchone()
    if existing and existing[0]:
        try:
            client.request("GET", "/bookmarks/" + existing[0])
            return existing[0]
        except HTTPError as error:
            if error.code != 404:
                raise
    payload = {"type": "text", "title": title, "text": text, "source": "api"}
    if url:
        payload["sourceUrl"] = url
    with db:
        db.execute("INSERT OR REPLACE INTO saved_text VALUES (?,?)", (fingerprint, ""))
    ident = recover_text(client, title, url, text) if existing else None
    if ident is None:
        ident = client.request("POST", "/bookmarks", payload)["id"]
    with db:
        db.execute(
            "UPDATE saved_text SET bookmark_id=? WHERE fingerprint=?",
            (ident, fingerprint),
        )
    return ident
