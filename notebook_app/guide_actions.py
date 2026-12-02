"""Local onboarding actions. Personal operations use the personal profile only."""

import re
import sqlite3
from contextlib import closing
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from . import digest, local, stars
from .publication import publish
from .worker import profile_token


def _folder(scope):
    if scope not in ("demo", "personal", local.PUBLIC_STARS_PROFILE):
        raise ValueError("请选择演示库或我的收藏。")
    folder = local.DATA / scope
    if not (folder / "keys.json").is_file():
        if scope == "demo":
            raise ValueError("这台电脑还没有演示收藏。")
        raise RuntimeError("请在 Finder 中双击「打开我的收藏.app」，再试一次。")
    return folder


def _read_rows(folder, table, query):
    # Opening in read-only mode also lets status and digest read during a Stars sync.
    file = folder / "state.sqlite3"
    if not file.is_file():
        return []
    with closing(sqlite3.connect(file.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone():
            return []
        return db.execute(query).fetchall()


def state(personal):
    accounts = []
    if personal:
        rows = _read_rows(
            _folder("personal"),
            "scheduled",
            "SELECT account FROM scheduled ORDER BY account",
        )
        accounts = [row[0] for row in rows]
    return {
        "personal": personal,
        "demo": (local.DATA / "demo" / "keys.json").is_file(),
        "accounts": accounts,
    }


def _web_link(value):
    if not isinstance(value, str) or len(value) > 8192:
        return ""
    value = value.strip()
    if "\\" in value or any(ch.isspace() or ord(ch) < 32 for ch in value):
        return ""
    try:
        parsed = urlsplit(value)
        if parsed.port == 0:
            return ""
        return local.public_url(value)
    except ValueError:
        return ""


def search(scope, query):
    folder = _folder(scope)
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 500:
        raise ValueError("请输入 1 到 500 个字的搜索词。")
    client = local.Client(folder)
    clean_query = query.strip()
    try:
        bookmarks = client.search(clean_query, mode="hybrid", limit=8)
        # A named repository is a strong signal. Hybrid search can temporarily
        # rank unrelated pending embeddings ahead of it, so promote exact name
        # matches from FTS before sending the shortlist to the answer model.
        named = sorted(
            set(re.findall(r"[A-Za-z][A-Za-z0-9_.-]{3,}", clean_query)),
            key=len,
            reverse=True,
        )
        promoted = []
        seen = set()
        for token in named[:6]:
            for bookmark in client.search(token, mode="fts", limit=8):
                content = bookmark.get("content") or {}
                title = str(bookmark.get("title") or content.get("title") or "")
                url = str(content.get("url") or content.get("sourceUrl") or "")
                haystack = f"{title} {url}".lower()
                if token.lower() in haystack and bookmark.get("id") not in seen:
                    seen.add(bookmark["id"])
                    promoted.append(bookmark)
        bookmarks = promoted + [
            bookmark for bookmark in bookmarks if bookmark.get("id") not in seen
        ]
        bookmarks = bookmarks[:8]
    except (URLError, ConnectionError, TimeoutError) as exc:
        raise RuntimeError("暂时无法检索收藏，请稍后再试。") from exc
    items = []
    for bookmark in bookmarks:
        content = bookmark.get("content") or {}
        url = _web_link(content.get("url") or content.get("sourceUrl"))
        title = (
            bookmark.get("title")
            or content.get("title")
            or urlsplit(url).hostname
            or "文本收藏"
        )
        excerpt = (
            content.get("text")
            or content.get("description")
            or bookmark.get("summary")
            or ""
        )
        items.append(
            {"title": title, "url": url, "excerpt": " ".join(excerpt.split())[:320]}
        )
    return {"items": items}


def recent_digest(scope):
    rows = _read_rows(
        _folder(scope),
        "digest_events",
        """SELECT p.slug,e.title,e.url,e.detail,e.happened_at
           FROM digest_events e JOIN digest_projects p ON p.id=e.repo_id
           ORDER BY e.happened_at DESC,e.id DESC LIMIT 5""",
    )
    return {
        "items": [
            {
                "title": f"{slug} · {title}",
                "url": _web_link(url),
                "excerpt": f"{date[:10]} · {detail}",
            }
            for slug, title, url, detail, date in rows
        ]
    }


def _github_path(value, error):
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError(error)
    account = value.strip().lower()
    if any(ch.isspace() or ord(ch) < 32 for ch in account):
        raise ValueError(error)
    if account.startswith(("github.com/", "www.github.com/")):
        account = "https://" + account
    if "://" in account:
        try:
            url = urlsplit(account)
        except ValueError:
            raise ValueError(error) from None
        if url.scheme not in ("http", "https") or url.netloc not in (
            "github.com",
            "www.github.com",
        ):
            raise ValueError(error)
        account = url.path.removeprefix("/").removesuffix("/")
    return account


def github_account(value):
    error = "请输入 GitHub 用户名或个人主页链接，例如 https://github.com/octocat。"
    if isinstance(value, str) and value.strip().startswith("@"):
        value = value.strip().removeprefix("@")
    account = _github_path(value, error)
    if len(account) > 39 or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", account):
        raise ValueError(error)
    return account


def sync(username):
    account = github_account(username)
    folder = _folder("personal")
    try:
        with local.exclusive(folder, wait=False), closing(local.database(folder)) as db:
            setting = db.execute(
                "SELECT needs_token FROM scheduled WHERE account=?", (account,)
            ).fetchone()
            if setting and setting[0]:
                raise ValueError("此账号已开启授权同步，会按原计划自动更新。")
            result = stars.sync(db, local.Client(folder), account, token=None)
            with db:
                db.execute(
                    "INSERT OR IGNORE INTO scheduled(account,needs_token) VALUES (?,0)",
                    (account,),
                )
    except BlockingIOError as exc:
        raise RuntimeError("收藏库正在更新，请稍后再试。") from exc
    except (HTTPError, URLError, ConnectionError, TimeoutError) as exc:
        raise RuntimeError("同步中断，请检查网络后重试。") from exc
    except RuntimeError as exc:
        if "HTTP 404" in str(exc):
            raise ValueError("找不到这个 GitHub 账号，请检查用户名。") from exc
        if "HTTP 403" in str(exc) or "HTTP 429" in str(exc):
            raise RuntimeError("GitHub 暂时限制了公开访问，请稍后重试。") from exc
        raise RuntimeError("本次 Stars 同步未完成，请稍后重试。") from exc
    return {"account": account, "count": result["fetched"]}


def clip(url):
    address = _web_link(url)
    if not address:
        raise ValueError("请粘贴完整的 http 或 https 网页链接。")
    try:
        local.save_link(local.Client(_folder("personal")), address)
    except (URLError, ConnectionError, TimeoutError) as exc:
        raise RuntimeError("暂时无法保存网页，请稍后重试。") from exc
    return {}


def watch(project):
    error = "请输入项目名或 GitHub 项目主页链接，例如 karakeep-app/karakeep。"
    slug = _github_path(project, error)
    if not digest.SLUG.fullmatch(slug) or slug.rsplit("/", 1)[-1] in (".", ".."):
        raise ValueError(error)
    folder = _folder("personal")
    try:
        with local.exclusive(folder, wait=False), closing(local.database(folder)) as db:
            digest.watch(db, slug, profile_token(folder), history=True)
            publish(db, local.Client(folder))
    except BlockingIOError as exc:
        raise RuntimeError("收藏库正在更新，请稍后再试。") from exc
    except (URLError, ConnectionError, TimeoutError, RuntimeError) as exc:
        if "HTTP 404" in str(exc):
            raise ValueError("找不到这个项目，请检查仓库名和访问权限。") from exc
        if "HTTP 403" in str(exc) or "HTTP 429" in str(exc):
            raise RuntimeError("GitHub 暂时限制了访问，请稍后重试。") from exc
        raise RuntimeError("暂时无法更新项目摘要，请稍后重试。") from exc
    return recent_digest("personal")
