"""Keep Karakeep's native UI while adding an ephemeral Magpie search result.

The gateway is deliberately small.  Karakeep continues to own the page, its
session, and its normal tRPC search.  Requests to ``searchBookmarks`` are
forwarded unchanged, then a short-lived text-bookmark-shaped result is
prepended to the response for a natural-language query.  The result is never
written to Karakeep, so searches do not add question or answer bookmarks to
the collection.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import threading
import time
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import magpie

UPSTREAM_HOST = os.environ.get("KARAKEEP_UPSTREAM_HOST", "web")
UPSTREAM_PORT = int(os.environ.get("KARAKEEP_UPSTREAM_PORT", "3000"))
MAX_QUERY_LENGTH = 500
CACHE_TTL = int(os.environ.get("NATIVE_SEARCH_CACHE_TTL", "300"))
MAX_CACHE_ENTRIES = 32
_CJK = re.compile(r"[\u3400-\u9fff]")


class AnswerCache:
    """Bounded, thread-safe cache to avoid duplicate model calls on rerenders."""

    def __init__(self, ttl=CACHE_TTL, max_entries=MAX_CACHE_ENTRIES):
        self.ttl = ttl
        self.max_entries = max_entries
        self._entries = OrderedDict()
        self._lock = threading.Lock()

    def get_or_create(self, query, create):
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(query)
            if entry and entry[0] > now:
                self._entries.move_to_end(query)
                return entry[1]
        value = create()
        with self._lock:
            self._entries[query] = (time.monotonic() + self.ttl, value)
            self._entries.move_to_end(query)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)
        return value

    def bookmark(self, bookmark_id):
        """Return a cached virtual bookmark by its deterministic id."""
        with self._lock:
            for query, (_, answer) in self._entries.items():
                bookmark = virtual_bookmark(query, answer)
                if bookmark["id"] == bookmark_id:
                    self._entries.move_to_end(query)
                    return bookmark
        return None


def search_query(path):
    """Extract the query text from Karakeep's batched tRPC input."""
    query = parse_qs(urlsplit(path).query, keep_blank_values=False)
    raw = query.get("input", [""])[0]
    if not raw:
        return ""
    try:
        payload = json.loads(raw)
        if isinstance(payload, list):
            payload = payload[0] if payload else {}
        value = payload.get("0", {}).get("json", {}) if isinstance(payload, dict) else {}
        if not value and isinstance(payload, dict):
            value = payload.get("json", {})
        text = value.get("text", "")
    except (TypeError, ValueError, AttributeError):
        return ""
    return text.strip() if isinstance(text, str) else ""


def input_value(path):
    """Decode the JSON input used by a single tRPC query."""
    query = parse_qs(urlsplit(path).query, keep_blank_values=False)
    raw = query.get("input", [""])[0]
    try:
        payload = json.loads(raw)
        if isinstance(payload, list):
            payload = payload[0] if payload else {}
        if not isinstance(payload, dict):
            return {}
        value = payload.get("0", {}).get("json", {})
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError, AttributeError):
        return {}


def is_natural_language(text):
    """Avoid model calls for ordinary one-word keyword searches."""
    if not text or len(text) > MAX_QUERY_LENGTH:
        return False
    return bool(_CJK.search(text) or "?" in text or "？" in text or len(text) >= 19)


def _answer_text(answer):
    lines = ["# Star Notebook AI 回答", "", "**问题**", f"> {answer['question']}", ""]
    text = str(answer.get("answer") or "没有找到可回答的资料。").strip()
    lines.extend(["**答案**", text])
    sources = answer.get("sources") or []
    if sources:
        lines.extend(["", "**相关仓库**"])
        for source in sources[:3]:
            title = str(source.get("title") or "项目")
            url = str(source.get("url") or "")
            lines.append(f"- [{title}]({url})" if url else f"- {title}")
        lines.extend(["", "来源来自当前 Stars，答案由 Magpie 生成。"])
    return "\n".join(lines)


def virtual_bookmark(question, answer, user_id=""):
    """Build the subset of Karakeep's bookmark shape rendered by its cards."""
    digest = hashlib.sha256(question.encode("utf-8")).hexdigest()[:24]
    now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    return {
        "id": "star-notebook-ai-" + digest,
        "firstCreatedAt": now,
        "createdAt": now,
        "modifiedAt": now,
        "title": "Star Notebook AI · " + question[:100],
        "archived": False,
        "favourited": False,
        "taggingStatus": "success",
        "summarizationStatus": None,
        "embeddingStatus": "success",
        "note": "ephemeral search answer",
        "summary": None,
        "source": "star-notebook-native-search",
        "userId": user_id,
        "tags": [],
        "content": {"type": "text", "text": _answer_text(answer), "sourceUrl": None},
        "assets": [],
    }


def add_answer(payload, question, answer):
    """Prepend one virtual result to a decoded tRPC response.

    The function tolerates error responses and shape changes in Karakeep.  In
    those cases it returns the original payload so search remains available.
    """
    if not isinstance(payload, list) or not payload:
        return payload
    try:
        data = payload[0]["result"]["data"]["json"]
        bookmarks = data["bookmarks"]
        if not isinstance(bookmarks, list):
            return payload
        user_id = bookmarks[0].get("userId", "") if bookmarks else ""
        answer_bookmark = virtual_bookmark(question, answer, user_id)
        sources = answer.get("sources") or []
        source_urls = {
            str(source.get("url")).rstrip("/").lower()
            for source in sources
            if isinstance(source, dict) and source.get("url")
        }
        source_titles = {
            str(source.get("title")).strip().lower()
            for source in sources
            if isinstance(source, dict) and source.get("title")
        }
        # Karakeep's semantic search can return broad neighbours for a Chinese
        # question. Keep only repository cards that the answer model actually
        # used as evidence, so the native result list stays focused.
        if source_urls or source_titles:
            relevant = []
            for bookmark in bookmarks:
                content = bookmark.get("content") or {}
                url = str(content.get("url") or content.get("sourceUrl") or "").rstrip("/").lower()
                title = str(bookmark.get("title") or content.get("title") or "").strip().lower()
                if url in source_urls or title in source_titles:
                    relevant.append(bookmark)
            bookmarks = relevant
        data["bookmarks"] = [answer_bookmark] + bookmarks
    except (KeyError, IndexError, TypeError):
        return payload
    return payload


def augment_response(body, question, answer):
    """Decode, augment and encode a tRPC JSON response."""
    try:
        payload = json.loads(body)
    except (TypeError, ValueError):
        return body
    result = add_answer(payload, question, answer)
    return json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()


class GatewayHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    cache = AnswerCache()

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
            if key.lower() not in {"host", "connection", "content-length", "accept-encoding"}
        }
        headers["Host"] = f"{UPSTREAM_HOST}:{UPSTREAM_PORT}"
        connection = http.client.HTTPConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=90)
        try:
            connection.request(self.command, self.path, body=body, headers=headers)
            response = connection.getresponse()
            data = response.read()
            return response.status, response.reason, response.getheaders(), data
        finally:
            connection.close()

    def _send(self, status, reason, headers, body):
        self.send_response(status, reason)
        skip = {"connection", "keep-alive", "transfer-encoding", "content-length", "content-encoding"}
        for key, value in headers:
            if key.lower() not in skip:
                self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def handle_request(self):
        try:
            status, reason, headers, body = self._forward()
            path = urlsplit(self.path).path
            if (
                status == 200
                and self.command == "GET"
                and path == "/api/trpc/bookmarks.searchBookmarks"
            ):
                question = search_query(self.path)
                first_page = not input_value(self.path).get("cursor")
                if first_page and is_natural_language(question):
                    try:
                        answer = self.cache.get_or_create(
                            question,
                            lambda: {
                                "question": question,
                                **magpie.answer("personal", "search", question, None),
                            },
                        )
                        body = augment_response(body, question, answer)
                    except (RuntimeError, ValueError, OSError):
                        # A model outage must never break Karakeep's own search.
                        pass
            elif status == 200 and self.command == "GET" and path == "/api/trpc/bookmarks.getBookmark":
                bookmark_id = input_value(self.path).get("bookmarkId")
                if isinstance(bookmark_id, str) and bookmark_id.startswith("star-notebook-ai-"):
                    virtual = self.cache.bookmark(bookmark_id)
                    if virtual is not None:
                        body = json.dumps(
                            [{"result": {"data": {"json": virtual}}}],
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ).encode()
            self._send(status, reason, headers, body)
        except (ConnectionError, TimeoutError, OSError):
            self.send_error(502, "Karakeep unavailable")

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_request


def main():
    bind = os.environ.get("GATEWAY_BIND", "0.0.0.0")
    port = int(os.environ.get("GATEWAY_PORT", "8080"))
    with ThreadingHTTPServer((bind, port), GatewayHandler) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
