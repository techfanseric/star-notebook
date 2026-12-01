"""Publish the latest update digest as one searchable, editable Karakeep text bookmark."""

from urllib.error import HTTPError
from urllib.parse import urlencode
from uuid import uuid4

from .digest import ensure_schema, render_digest

TITLE = "关注项目更新摘要 · Star Notebook"
WINDOW = 50


def _recover_bookmark(client, marker):
    # Search indexing is asynchronous. The canonical bookmark list is safe to query
    # immediately after an interrupted POST, even if Meilisearch hasn't seen it.
    cursor = None
    seen = set()
    while True:
        query = {"limit": 100}
        if cursor:
            query["cursor"] = cursor
        page = client.request("GET", "/bookmarks?" + urlencode(query))
        for bookmark in page["bookmarks"]:
            if (
                marker in (bookmark.get("note") or "")
                and bookmark["content"]["type"] == "text"
            ):
                return bookmark
        cursor = page.get("nextCursor")
        if not cursor:
            return None
        if cursor in seen:
            raise RuntimeError("书签列表分页重复，无法确认摘要记录。")
        seen.add(cursor)


def publish(db, client):
    """Publish up to 50 events, including read items, without changing read state."""
    ensure_schema(db)
    if db.execute("SELECT 1 FROM digest_events LIMIT 1").fetchone() is None:
        return "当前没有可发布的新记录，保留原摘要。"
    db.execute("""CREATE TABLE IF NOT EXISTS digest_publication(
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), marker TEXT NOT NULL,
        bookmark_id TEXT)""")
    # Save the recovery marker before sending any mutation. A successful remote
    # create with a dropped response is then discoverable on the next attempt.
    with db:
        db.execute(
            "INSERT OR IGNORE INTO digest_publication VALUES(1,?,NULL)",
            ("star-notebook-publication-" + uuid4().hex,),
        )
    with db:
        db.execute("BEGIN IMMEDIATE")
        marker, ident = db.execute(
            "SELECT marker,bookmark_id FROM digest_publication WHERE singleton=1"
        ).fetchone()
        content = render_digest(db, include_read=True, limit=WINDOW)
        bookmark = None
        if ident:
            try:
                bookmark = client.request("GET", "/bookmarks/" + ident)
            except HTTPError as exc:
                if exc.code != 404:
                    raise
        if bookmark is None:
            bookmark = _recover_bookmark(client, marker)
        if bookmark is None:
            bookmark = client.request(
                "POST",
                "/bookmarks",
                {
                    "type": "text",
                    "title": TITLE,
                    "text": content,
                    "source": "api",
                    "note": "由 Star Notebook 自动更新。发布记录 " + marker,
                },
            )
        elif bookmark["content"].get("text") != content:
            # Preserve any annotations, user-edited title and tags.
            client.request("PATCH", "/bookmarks/" + bookmark["id"], {"text": content})
        db.execute(
            "UPDATE digest_publication SET bookmark_id=? WHERE singleton=1",
            (bookmark["id"],),
        )
    return f"Karakeep 摘要书签 {bookmark['id']}"
