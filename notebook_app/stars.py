"""Synchronize GitHub Stars into the Karakeep library bound to this profile.

Within one profile, GitHub accounts share the bookmark for a stable repository ID,
while keeping independent Star membership and timestamps. If someone deletes that
bookmark while a repository remains starred, the next sync restores the link and
repoints the accounts' mappings. Karakeep owns note content; text from a deleted
bookmark can only be recovered from a Karakeep backup. Unstar before deleting the
link to stop restoring it (including any other account that still stars it).
"""

import json
import re
import sqlite3
import ssl
from functools import lru_cache
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from urllib.request import Request, urlopen

API = "https://api.github.com"
API_VERSION = "2026-03-10"
PAGE_SIZE = 100


def ensure_schema(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS stars (
        account TEXT NOT NULL, repo_id INTEGER NOT NULL, full_name TEXT NOT NULL,
        bookmark_id TEXT NOT NULL, active INTEGER NOT NULL,
        default_branch TEXT NOT NULL, url TEXT NOT NULL, starred_at TEXT NOT NULL,
        private INTEGER NOT NULL, PRIMARY KEY(account, repo_id))""")
    db.execute("CREATE INDEX IF NOT EXISTS stars_repo_id ON stars(repo_id)")
    db.execute("CREATE INDEX IF NOT EXISTS stars_bookmark_id ON stars(bookmark_id)")
    # Descriptions are local search metadata.  Older profiles predate this
    # column, so add it in place without touching Karakeep bookmark content.
    columns = {row[1] for row in db.execute("PRAGMA table_info(stars)")}
    if "description" not in columns:
        db.execute("ALTER TABLE stars ADD COLUMN description TEXT NOT NULL DEFAULT ''")
    db.execute("""CREATE TABLE IF NOT EXISTS star_pages (
        account TEXT NOT NULL, mode TEXT NOT NULL, page INTEGER NOT NULL,
        etag TEXT NOT NULL, next_page INTEGER, items TEXT NOT NULL,
        PRIMARY KEY(account, mode, page))""")
    db.execute("""CREATE TABLE IF NOT EXISTS star_scans (
        account TEXT PRIMARY KEY, revision INTEGER NOT NULL)""")


@lru_cache(maxsize=1)
def _tls_context():
    context = ssl.create_default_context()
    if not context.get_ca_certs() and Path("/etc/ssl/cert.pem").is_file():
        context.load_verify_locations("/etc/ssl/cert.pem")
    return context


def _github(path, token, *, media="application/vnd.github+json", etag=None):
    headers = {
        "User-Agent": "star-notebook",
        "Accept": media,
        "X-GitHub-Api-Version": API_VERSION,
    }
    if etag:
        headers["If-None-Match"] = etag
    req = Request(API + path, headers=headers)
    if token:
        req.add_unredirected_header("Authorization", "Bearer " + token)
    try:
        with urlopen(req, timeout=25, context=_tls_context()) as response:
            return response.status, response.headers, json.load(response)
    except HTTPError as error:
        with error:
            if error.code in {304, 404}:
                return error.code, error.headers, None
            reset = error.headers.get("x-ratelimit-reset")
            detail = (
                f" (rate limit reset at UNIX time {reset})"
                if reset and error.code in {403, 429}
                else ""
            )
            raise RuntimeError(f"GitHub {path}: HTTP {error.code}{detail}") from error


def _next_page(link, current):
    for target, rel in re.findall(r'<([^>]+)>\s*;\s*rel="([^"]+)"', link):
        if rel != "next":
            continue
        # GitHub may canonicalize /users/NAME/starred to /user/ID/starred.
        # Use only its page number; requests always go to our known endpoint.
        url = urlsplit(target)
        raw = parse_qs(url.query).get("page", [""])[0]
        if (
            url.scheme != "https"
            or url.hostname != "api.github.com"
            or not raw.isdigit()
            or int(raw) != current + 1
        ):
            raise RuntimeError("Unexpected GitHub pagination response")
        return int(raw)
    return None


def _compact(edge):
    repo = edge["repo"]
    if not isinstance(repo["id"], int) or not isinstance(repo["private"], bool):
        raise TypeError("GitHub returned invalid repository metadata")
    name = repo["full_name"]
    url = repo["html_url"]
    if (
        not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", name)
        or url != f"https://github.com/{name}"
    ):
        raise ValueError("GitHub returned an unexpected repository URL")
    return {
        "repo_id": repo["id"],
        "full_name": name,
        "url": url,
        "private": repo["private"],
        "default_branch": repo["default_branch"],
        "starred_at": edge["starred_at"],
        "description": repo.get("description") if isinstance(repo.get("description"), str) else "",
    }


def _read_pages(db, account, token, mode):
    endpoint = "/user/starred" if token else f"/users/{account}/starred"
    pages = []
    items = {}
    hits = 0
    page = 1
    while page is not None:
        cached = db.execute(
            "SELECT etag,next_page,items FROM star_pages WHERE account=? AND mode=? AND page=?",
            (account, mode, page),
        ).fetchone()
        params = urlencode(
            {
                "page": page,
                "per_page": PAGE_SIZE,
                "sort": "created",
                "direction": "desc",
            }
        )
        # A cached page created before descriptions were retained cannot be
        # used for local repository search.  Re-fetch it once without ETag.
        stale_cache = False
        if cached:
            try:
                stale_cache = any("description" not in item for item in json.loads(cached[2]))
            except (TypeError, ValueError, RecursionError):
                stale_cache = True
        status, headers, entries = _github(
            endpoint + "?" + params,
            token,
            media="application/vnd.github.star+json",
            etag=cached[0] if cached and not stale_cache else None,
        )
        if status == 304 and cached:
            etag, following, encoded = cached
            batch = json.loads(encoded)
            hits += 1
        elif status == 200 and isinstance(entries, list):
            batch = [_compact(edge) for edge in entries]
            following = _next_page(headers.get("Link", ""), page)
            etag = headers.get("ETag", "")
        else:
            raise RuntimeError(
                f"Could not complete GitHub Stars listing (HTTP {status})"
            )
        for item in batch:
            if item["repo_id"] in items:
                raise RuntimeError(
                    "Stars changed during pagination; retry the complete sync"
                )
            items[item["repo_id"]] = item
        pages.append(
            (
                account,
                mode,
                page,
                etag,
                following,
                json.dumps(batch, separators=(",", ":")),
            )
        )
        page = following
    return items, pages, hits


def _revision(db, account):
    row = db.execute(
        "SELECT revision FROM star_scans WHERE account=?", (account,)
    ).fetchone()
    return row[0] if row else 0


def _live_links(client, wanted):
    """Resolve saved IDs in batches. Do not infer a deletion from a partial listing."""
    live = {}
    cursor = None
    seen = set()
    while len(live) < len(wanted):
        params = {"limit": 100, "includeContent": "false"}
        if cursor:
            params["cursor"] = cursor
        page = client.request("GET", "/bookmarks?" + urlencode(params))
        for row in page["bookmarks"]:
            if row["id"] in wanted and row["content"]["type"] == "link":
                live[row["id"]] = row["content"]["url"]
        cursor = page["nextCursor"]
        if cursor is None:
            break
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise RuntimeError("Invalid Karakeep bookmark cursor; sync will retry")
        seen.add(cursor)
    return live


def sync(
    db: sqlite3.Connection, client, username: str, token: str | None = None
) -> dict:
    """Reconcile a complete snapshot. Use one state database per Karakeep user."""
    account = username.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,99}", account):
        raise ValueError("Provide a GitHub login, e.g. octocat")
    if db.in_transaction:
        raise RuntimeError("Stars sync requires an idle SQLite connection")
    if token:
        status, _, identity = _github("/user", token)
        if status != 200 or identity["login"].lower() != account:
            raise ValueError(
                "GitHub token must belong to the requested account; omit it for public-only sync"
            )
    mode = "authenticated" if token else "public"
    ensure_schema(db)
    revision = _revision(db, account)
    items, pages, hits = _read_pages(db, account, token, mode)
    stats = {
        "account": account,
        "fetched": len(items),
        "pages": len(pages),
        "cached_pages": hits,
        "linked": 0,
        "restored": 0,
        "renamed": 0,
        "reactivated": 0,
        "unstarred": 0,
        "unconfirmed": 0,
    }
    # Serialize reconciliation across processes. A superseded snapshot must never overwrite a newer one.
    db.execute("BEGIN IMMEDIATE")
    try:
        if revision != _revision(db, account):
            raise RuntimeError(
                "A concurrent sync completed; retry with a fresh Stars listing"
            )
        existing = {
            r[0]: r
            for r in db.execute(
                "SELECT repo_id,bookmark_id,url,active,private FROM stars WHERE account=?",
                (account,),
            )
        }
        mappings = {}
        for repo_id, bookmark_id, url in db.execute(
            "SELECT DISTINCT repo_id,bookmark_id,url FROM stars ORDER BY bookmark_id"
        ):
            if repo_id in items:
                mappings.setdefault(repo_id, {})[bookmark_id] = url
        live = _live_links(
            client,
            {bookmark_id for group in mappings.values() for bookmark_id in group},
        )
        # Move known links first: a different repository may now own the vacated URL.
        ordered = sorted(
            items.values(), key=lambda item: item["repo_id"] not in mappings
        )
        for item in ordered:
            repo_id = item["repo_id"]
            previous = existing.get(repo_id)
            known = mappings.get(repo_id, {})
            # Prefer this account's existing item, then another account's surviving copy.
            bookmark_id = next((key for key in known if key in live), None)
            if previous and previous[1] in live:
                bookmark_id = previous[1]
            renamed = bookmark_id is not None and known[bookmark_id] != item["url"]
            if renamed and live[bookmark_id] != item["url"]:
                try:
                    client.request(
                        "PATCH",
                        "/bookmarks/" + quote(bookmark_id, safe=""),
                        {"url": item["url"]},
                    )
                except HTTPError as exc:
                    if exc.code != 404:
                        raise
                    exc.close()
                    # The user deleted it between our list and update requests.
                    bookmark_id = None
            if bookmark_id is None:
                created = client.request(
                    "POST",
                    "/bookmarks",
                    {
                        "type": "link",
                        "source": "import",
                        "url": item["url"],
                        "title": item["full_name"],
                    },
                )
                bookmark_id = created["id"]
                if not isinstance(bookmark_id, str) or not bookmark_id:
                    raise RuntimeError("Karakeep returned an invalid bookmark ID")
                if db.execute(
                    "SELECT 1 FROM stars WHERE bookmark_id=? AND repo_id!=?",
                    (bookmark_id, repo_id),
                ).fetchone():
                    raise RuntimeError(
                        f"Bookmark URL reused by a different repository: {item['url']}; reconcile the old bookmark before retrying"
                    )
                stats["restored" if known else "linked"] += 1
            if renamed:
                stats["renamed"] += 1
            if previous and not previous[3]:
                stats["reactivated"] += 1
            # A repository's identity, URL and bookmark ID belong to this whole library.
            # Other accounts retain their own membership, visibility observation and star date.
            if known:
                db.execute(
                    "UPDATE stars SET bookmark_id=?,full_name=?,url=?,default_branch=? WHERE repo_id=?",
                    (
                        bookmark_id,
                        item["full_name"],
                        item["url"],
                        item["default_branch"],
                        repo_id,
                    ),
                )
            db.execute(
                """INSERT INTO stars(account,repo_id,full_name,bookmark_id,active,default_branch,url,starred_at,private,description)
                          VALUES(:account,:repo_id,:full_name,:bookmark_id,1,:default_branch,:url,:starred_at,:private,:description)
                          ON CONFLICT(account,repo_id) DO UPDATE SET full_name=excluded.full_name,bookmark_id=excluded.bookmark_id,active=1,
                          default_branch=excluded.default_branch,url=excluded.url,starred_at=excluded.starred_at,private=excluded.private,description=excluded.description""",
                {**item, "account": account, "bookmark_id": bookmark_id},
            )
        for repo_id, (_, _, _, active, private) in existing.items():
            if not active or repo_id in items:
                continue
            # Missing/private repositories may have become inaccessible after a scope or visibility change.
            if private and not token:
                stats["unconfirmed"] += 1
                continue
            status, _, repo = _github(f"/repositories/{repo_id}", token)
            if status == 404:
                stats["unconfirmed"] += 1
                continue
            if status != 200 or repo.get("id") != repo_id:
                raise RuntimeError("Unable to verify visibility of a missing Star")
            db.execute(
                "UPDATE stars SET active=0 WHERE account=? AND repo_id=?",
                (account, repo_id),
            )
            stats["unstarred"] += 1
        db.execute("DELETE FROM star_pages WHERE account=? AND mode=?", (account, mode))
        db.executemany(
            "INSERT INTO star_pages(account,mode,page,etag,next_page,items) VALUES(?,?,?,?,?,?)",
            pages,
        )
        db.execute(
            "INSERT INTO star_scans(account,revision) VALUES(?,?) ON CONFLICT(account) DO UPDATE SET revision=excluded.revision",
            (account, revision + 1),
        )
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return stats
