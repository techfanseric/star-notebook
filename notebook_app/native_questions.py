"""Answer questions entered in native Karakeep text bookmarks.

The worker deliberately talks only to Karakeep's public REST API.  A question is
opted in by starting the text with ``问 Magpie：`` or with a first line exactly
equal to ``问 Magpie``.  The original text remains untouched and the answer is
created as a second native text bookmark.

This module can run independently of the regular refresh worker::

    NOTEBOOK_DATA=/state python -u -m notebook_app.native_questions

It keeps a small queue in a per-profile SQLite file.  That queue is what makes a
lost POST response safe to retry without asking the model again.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from . import local, magpie

PROFILES = ("personal", "demo")
ANSWER_MARKER = "# Magpie 回答"
SOURCE_HEADING = "### 参考来源"
DEFAULT_INTERVAL = 5.0
PAGE_SIZE = 50
MAX_PAGES = 5
MAX_QUESTION_LENGTH = 500
MAX_ANSWER_LENGTH = 12000


def parse_question(text: Any) -> str | None:
    """Return an opted-in question, or ``None`` for an ordinary text note.

    We accept the full-width punctuation used in the UI and an ASCII colon for
    keyboard convenience.  A bare ``问 Magpie`` is intentionally ignored because
    it has no question to answer.
    """

    if not isinstance(text, str):
        return None
    if ANSWER_MARKER in text:
        # A generated answer remains in the same bookmark.  It must never be
        # treated as a second question, even if the worker is restarted.
        return None
    first, separator, rest = text.partition("\n")
    first = first.strip()
    if first.startswith(("问 Magpie：", "问 Magpie:")):
        question = first.split("：", 1)[1] if "：" in first else first.split(":", 1)[1]
        question = question.strip()
    elif first == "问 Magpie":
        question = rest.strip() if separator else ""
    else:
        return None
    if not question or len(question) > MAX_QUESTION_LENGTH:
        return None
    return question


def _fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _now() -> float:
    return time.time()


def _ensure_schema(db: sqlite3.Connection) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS native_questions (
            bookmark_id TEXT PRIMARY KEY,
            fingerprint TEXT NOT NULL,
            original_text TEXT NOT NULL,
            question TEXT NOT NULL,
            response TEXT,
            answer_id TEXT,
            marker TEXT,
            status TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at REAL NOT NULL DEFAULT 0,
            error TEXT,
            updated_at REAL NOT NULL
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS native_questions_cursor (
            singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
            bookmark_id TEXT,
            updated_at REAL NOT NULL
        )
        """
    )
    # Keep an older queue database readable after the answer-bookmark protocol
    # changed from updating the question note to creating a sibling bookmark.
    columns = {row[1] for row in db.execute("PRAGMA table_info(native_questions)")}
    for name, definition in (("answer_id", "TEXT"), ("marker", "TEXT")):
        if name not in columns:
            db.execute(f"ALTER TABLE native_questions ADD COLUMN {name} {definition}")


def _content_text(bookmark: dict[str, Any]) -> str | None:
    content = bookmark.get("content")
    if not isinstance(content, dict) or content.get("type") != "text":
        return None
    text = content.get("text")
    return text if isinstance(text, str) else None


def _valid_url(raw: Any) -> str | None:
    if not isinstance(raw, str) or len(raw) > 2048:
        return None
    value = raw.strip()
    if not value or any(ord(ch) < 32 or ch.isspace() for ch in value):
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return None
        if parsed.username or parsed.password or parsed.port == 0:
            return None
    except ValueError:
        return None
    return value


def _source_label(source: dict[str, Any], url: str) -> str:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    parts = [part for part in parsed.path.split("/") if part]
    if host in ("github.com", "www.github.com") and len(parts) >= 2:
        owner, repo = parts[0], parts[1].removesuffix(".git")
        if re.fullmatch(r"[A-Za-z0-9_.-]+", owner) and re.fullmatch(
            r"[A-Za-z0-9_.-]+", repo
        ):
            return f"{owner}/{repo}"
    title = source.get("title")
    if isinstance(title, str) and title.strip():
        return re.sub(r"[\r\n]+", " ", title.strip())[:180]
    return host[:180] or "来源"


def _plain_answer(raw: Any) -> str:
    """Make model output safe plain Markdown text.

    Model-provided links are removed.  Only links built from the server-returned
    source records are emitted by :func:`render_reply`.
    """

    if not isinstance(raw, str):
        raise TypeError("Magpie 返回的数据格式异常。")
    text = raw.strip()
    if not text:
        raise ValueError("Magpie 未返回回答正文。")
    text = re.sub(r"\[([^\]]{1,500})\]\([^)]{0,4096}\)", r"\1", text)
    text = re.sub(r"https?://[^\s)\]>]+", "", text)
    # Escape Markdown link and HTML delimiters while leaving normal Chinese
    # punctuation and line breaks readable in Karakeep's native preview.
    text = (
        text.replace("\\", "\\\\")
        .replace("[", r"\[")
        .replace("]", r"\]")
        .replace("<", r"\<")
        .replace(">", r"\>")
    )
    return text[:MAX_ANSWER_LENGTH]


def _is_refusal(answer: str) -> bool:
    lowered = answer.replace(" ", "")[:240]
    return any(
        marker in lowered
        for marker in ("无法回答", "资料不足", "信息不足", "无法确定", "不能确定", "无法确认", "不知道")
    )


def render_reply(original_text: str, result: dict[str, Any]) -> str:
    """Render an answer-bookmark body with the original question quoted."""

    answer = _plain_answer(result.get("answer"))
    question = parse_question(original_text) or original_text.strip()
    # Quote each line so arbitrary user Markdown cannot turn the answer heading
    # or source list into part of the answer-bookmark structure.
    quoted_question = "\n".join("> " + line for line in question.splitlines())
    lines = [ANSWER_MARKER, "", "**原问题**", quoted_question, "", "**结论**", answer]
    seen: set[str] = set()
    repo_lines: list[str] = []
    source_lines: list[str] = []
    evidence_lines: list[str] = []
    sources = result.get("sources")
    if isinstance(sources, list) and not _is_refusal(answer):
        for source in sources:
            if not isinstance(source, dict):
                continue
            url = _valid_url(source.get("url"))
            if not url or url in seen:
                continue
            seen.add(url)
            label = _source_label(source, url)
            # The label comes from a server-side source title or a GitHub path.
            label = label.replace("[", r"\[").replace("]", r"\]")
            line = f"- [{label}]({url})"
            if urlsplit(url).hostname and urlsplit(url).hostname.lower() in (
                "github.com",
                "www.github.com",
            ) and "/" in urlsplit(url).path.strip("/"):
                repo_lines.append(line)
            else:
                source_lines.append(line)
            excerpt = source.get("excerpt")
            if isinstance(excerpt, str) and excerpt.strip():
                safe_excerpt = _plain_answer(excerpt).replace("\n", " ")[:320]
                evidence_lines.append(f"- {label}：{safe_excerpt}")
    if repo_lines:
        lines.extend(["", "**推荐仓库**", "", *repo_lines])
    if source_lines or evidence_lines:
        lines.extend(["", SOURCE_HEADING, "", *source_lines, *evidence_lines])
    return "\n".join(lines) + "\n"


def answer_title(question: str) -> str:
    """Use a recognizable, bounded title for the sibling native bookmark."""

    clean = " ".join(question.split())
    return ("Magpie 回答 · " + clean[:160]).rstrip()


def _answer_marker(bookmark_id: str, fingerprint: str) -> str:
    return "star-notebook-native-question-" + bookmark_id + "-" + fingerprint[:16]


def _list_page(client: Any, cursor: str | None = None) -> dict[str, Any]:
    query = f"limit={PAGE_SIZE}&includeContent=true&sortOrder=desc"
    if cursor:
        # API cursor values are opaque but URL-safe in Karakeep 0.35.0.  Use the
        # existing client request path to avoid introducing a second transport.
        from urllib.parse import quote

        query += "&cursor=" + quote(cursor, safe="")
    page = client.request("GET", "/bookmarks?" + query)
    if not isinstance(page, dict) or not isinstance(page.get("bookmarks"), list):
        raise TypeError("Karakeep 返回的书签列表格式异常。")
    return page


def _recent_bookmarks(client: Any, checkpoint: str | None) -> list[dict[str, Any]]:
    """Read a bounded recent window and stop once the previous cursor is seen."""

    found_checkpoint = checkpoint is None
    rows: list[dict[str, Any]] = []
    cursor = None
    seen_cursors: set[str] = set()
    for _ in range(MAX_PAGES):
        page = _list_page(client, cursor)
        for bookmark in page["bookmarks"]:
            if not isinstance(bookmark, dict):
                continue
            ident = bookmark.get("id")
            if ident == checkpoint:
                found_checkpoint = True
            rows.append(bookmark)
        if found_checkpoint:
            break
        next_cursor = page.get("nextCursor")
        if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    return rows


def _get_bookmark(client: Any, ident: str) -> dict[str, Any] | None:
    try:
        result = client.request("GET", "/bookmarks/" + ident)
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    return result if isinstance(result, dict) else None


def _set_row(db: sqlite3.Connection, ident: str, **values: Any) -> None:
    if not values:
        return
    assignments = ", ".join(f"{key}=?" for key in values)
    params = [*values.values(), ident]
    with db:
        db.execute(f"UPDATE native_questions SET {assignments} WHERE bookmark_id=?", params)


def _backoff(attempts: int) -> float:
    return min(300.0, 2.0 ** min(max(attempts, 1), 8))


def _find_answer(client: Any, marker: str, expected: str) -> dict[str, Any] | None:
    """Recover an answer POST whose response was lost, using its private note."""

    cursor = None
    seen: set[str] = set()
    for _ in range(3):
        page = _list_page(client, cursor)
        for bookmark in page["bookmarks"]:
            if not isinstance(bookmark, dict) or marker not in str(bookmark.get("note") or ""):
                continue
            if _content_text(bookmark) == expected:
                return bookmark
        next_cursor = page.get("nextCursor")
        if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen:
            break
        seen.add(next_cursor)
        cursor = next_cursor
    return None


def _create_answer(
    client: Any,
    question: str,
    marker: str,
    response: str,
) -> dict[str, Any] | None:
    recovered = _find_answer(client, marker, response)
    if recovered is not None:
        return recovered
    payload = {
        "type": "text",
        "title": answer_title(question)[:200],
        "text": response,
        "source": "api",
        "note": "Star Notebook Magpie 回答 · " + marker,
    }
    created = client.request("POST", "/bookmarks", payload)
    if isinstance(created, dict) and isinstance(created.get("id"), str):
        return created
    # A successful API may return an unusual body.  A marker lookup still lets
    # the next retry recover without another create call.
    return _find_answer(client, marker, response)


def _handle_one(
    scope: str,
    db: sqlite3.Connection,
    client: Any,
    bookmark: dict[str, Any],
    answerer: Callable[[str, str, str, str | None], dict[str, Any]],
) -> str:
    ident = bookmark.get("id")
    if not isinstance(ident, str) or not ident:
        return "ignored"
    # The native web editor leaves source unset.  ``web`` is accepted for
    # clients that explicitly identify their native interaction.  API/import
    # records are deliberately excluded so a bulk job cannot trigger AI work.
    if bookmark.get("source") not in (None, "web"):
        return "ignored"
    text = _content_text(bookmark)
    row = db.execute(
        "SELECT fingerprint,original_text,question,response,answer_id,marker,status,attempts,next_attempt_at "
        "FROM native_questions WHERE bookmark_id=?",
        (ident,),
    ).fetchone()
    # A generated response is kept in the queue until its sibling bookmark is
    # confirmed.  It is safe to retry this branch because it never invokes the
    # model again.
    if row and row[6] == "generated" and row[3]:
        original, question, response, answer_id, marker = row[1], row[2], row[3], row[4], row[5]
        attempts, next_at = int(row[7]), float(row[8])
        if next_at > _now():
            return "error"
        if answer_id:
            found = _get_bookmark(client, answer_id)
            if found is not None and _content_text(found) == response:
                _set_row(db, ident, status="done", error=None, next_attempt_at=0, updated_at=_now())
                return "done"
        # Check the question before recovering or creating an answer.  A user
        # edit wins even when a previous POST actually succeeded but its HTTP
        # response was lost.
        latest = _get_bookmark(client, ident)
        latest_text = _content_text(latest or {})
        if latest_text != original:
            _set_row(db, ident, status="stale", error="用户已编辑问题", updated_at=_now())
            return "stale"
        found = _find_answer(client, marker, response) if marker else None
        if found is not None:
            _set_row(
                db,
                ident,
                answer_id=found.get("id"),
                status="done",
                error=None,
                next_attempt_at=0,
                updated_at=_now(),
            )
            return "done"
        try:
            found = _create_answer(client, question, marker, response)
        except Exception as exc:  # noqa: BLE001 - keep the queue retryable for upstream failures.
            _set_row(
                db,
                ident,
                status="generated",
                next_attempt_at=_now() + _backoff(attempts),
                error=str(exc)[:500],
                updated_at=_now(),
            )
            return "error"
        if found is None:
            _set_row(
                db,
                ident,
                status="generated",
                next_attempt_at=_now() + _backoff(attempts),
                error="等待确认答案书签",
                updated_at=_now(),
            )
            return "error"
        _set_row(
            db,
            ident,
            answer_id=found.get("id"),
            status="done",
            error=None,
            next_attempt_at=0,
            updated_at=_now(),
        )
        return "done"
    question = parse_question(text)
    if text is None or question is None:
        return "ignored"
    fingerprint = _fingerprint(text)
    now = _now()
    if row:
        old_fingerprint, original, old_question, response, answer_id, marker, status, attempts, next_at = row
        if status == "done" and old_fingerprint == fingerprint:
            return "done"
        if old_fingerprint != fingerprint or old_question != question:
            # A user edit takes precedence over a pending retry.  Never reuse
            # an answer generated for the previous question.
            _set_row(db, ident, status="stale", error="用户已编辑问题", updated_at=now)
            return "stale"
        if status == "stale" or (status == "error" and next_at > now):
            return status

    attempts = int(row[7]) + 1 if row else 1
    with db:
        db.execute(
            "INSERT INTO native_questions(bookmark_id,fingerprint,original_text,question,response,answer_id,marker,status,attempts,next_attempt_at,error,updated_at) "
            "VALUES(?,?,?,?,NULL,NULL,?,'processing',?,0,NULL,?) "
            "ON CONFLICT(bookmark_id) DO UPDATE SET fingerprint=excluded.fingerprint,original_text=excluded.original_text,question=excluded.question,response=NULL,answer_id=NULL,marker=excluded.marker,status='processing',attempts=excluded.attempts,next_attempt_at=0,error=NULL,updated_at=excluded.updated_at",
            (ident, fingerprint, text, question, _answer_marker(ident, fingerprint), attempts, now),
        )
    try:
        result = answerer(scope, "search", question, None)
        expected = render_reply(text, result)
    except Exception as exc:  # noqa: BLE001 - model and renderer failures are persisted.
        _set_row(
            db,
            ident,
            status="error",
            next_attempt_at=now + _backoff(attempts),
            error=str(exc)[:500],
            updated_at=now,
        )
        return "error"

    marker = _answer_marker(ident, fingerprint)
    # Commit the rendered response before the remote write.  A dropped POST
    # response can therefore be recovered idempotently on the next poll.
    _set_row(
        db,
        ident,
        response=expected,
        marker=marker,
        status="generated",
        next_attempt_at=0,
        error=None,
        updated_at=_now(),
    )
    latest = _get_bookmark(client, ident)
    latest_text = _content_text(latest or {})
    if latest_text != text:
        _set_row(db, ident, status="stale", error="用户已编辑问题", updated_at=_now())
        return "stale"
    try:
        found = _create_answer(client, question, marker, expected)
    except Exception as exc:  # noqa: BLE001 - keep remote POST retries idempotent.
        _set_row(
            db,
            ident,
            status="generated",
            next_attempt_at=_now() + _backoff(attempts),
            error=str(exc)[:500],
            updated_at=_now(),
        )
        return "error"
    if found is None:
        _set_row(
            db,
            ident,
            status="generated",
            next_attempt_at=_now() + _backoff(attempts),
            error="等待确认答案书签",
            updated_at=_now(),
        )
        return "error"
    _set_row(
        db,
        ident,
        answer_id=found.get("id"),
        status="done",
        next_attempt_at=0,
        error=None,
        updated_at=_now(),
    )
    return "done"


def run_once(
    scope: str,
    folder: Path | None = None,
    client: Any | None = None,
    answerer: Callable[[str, str, str, str | None], dict[str, Any]] | None = None,
) -> dict[str, int]:
    """Process one bounded page for ``scope`` and return outcome counts."""

    if scope not in PROFILES:
        raise ValueError("仅支持 personal 或 demo 收藏库。")
    folder = folder or local.profile_dir(scope)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    client = client or local.Client(folder)
    answerer = answerer or magpie.answer
    # Keep this queue separate from the hourly refresh worker's state.sqlite3.
    # Both services may run at once and must not hold each other's transaction
    # while waiting on Magpie or Karakeep.
    with closing(sqlite3.connect(folder / "native_questions.sqlite3", timeout=45)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        _ensure_schema(db)
        checkpoint_row = db.execute(
            "SELECT bookmark_id FROM native_questions_cursor WHERE singleton=1"
        ).fetchone()
        checkpoint = checkpoint_row[0] if checkpoint_row else None
        bookmarks = _recent_bookmarks(client, checkpoint)
        counts = {"done": 0, "error": 0, "stale": 0, "ignored": 0}
        for bookmark in bookmarks:
            ident = bookmark.get("id") if isinstance(bookmark, dict) else None
            if not isinstance(ident, str):
                continue
            try:
                outcome = _handle_one(scope, db, client, bookmark, answerer)
            except (HTTPError, URLError, TimeoutError, ConnectionError) as exc:
                outcome = "error"
                row = db.execute(
                    "SELECT attempts FROM native_questions WHERE bookmark_id=?", (ident,)
                ).fetchone()
                attempts = int(row[0]) if row else 1
                _set_row(
                    db,
                    ident,
                    status="error",
                    next_attempt_at=_now() + _backoff(attempts),
                    error=str(exc)[:500],
                    updated_at=_now(),
                )
            counts[outcome] = counts.get(outcome, 0) + 1
        if bookmarks:
            newest = bookmarks[0].get("id")
            if isinstance(newest, str):
                with db:
                    db.execute(
                        "INSERT INTO native_questions_cursor(singleton,bookmark_id,updated_at) VALUES(1,?,?) "
                        "ON CONFLICT(singleton) DO UPDATE SET bookmark_id=excluded.bookmark_id,updated_at=excluded.updated_at",
                        (newest, _now()),
                    )
        return counts


def _run_forever() -> None:
    interval = max(1.0, float(os.environ.get("NATIVE_QUESTIONS_INTERVAL", DEFAULT_INTERVAL)))
    while True:
        for scope in PROFILES:
            folder = local.DATA / scope
            if not (folder / "keys.json").is_file():
                continue
            try:
                counts = run_once(scope, folder)
                if counts["error"] or counts["stale"]:
                    print(f"{scope}: {counts}", flush=True)
            except Exception as exc:  # noqa: BLE001 - the worker must continue with the other profile.
                print(f"{scope}: native questions unavailable: {exc}", flush=True)
        time.sleep(interval)


def main() -> None:
    parser = argparse.ArgumentParser(description="Answer native Karakeep text questions")
    parser.add_argument("--once", action="store_true", help="process personal and demo once")
    args = parser.parse_args()
    if args.once:
        for scope in PROFILES:
            folder = local.DATA / scope
            if (folder / "keys.json").is_file():
                print(scope, run_once(scope, folder), flush=True)
        return
    _run_forever()


if __name__ == "__main__":
    main()
