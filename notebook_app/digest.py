"""Track selected GitHub projects and render evidence-linked updates locally."""

import base64
import difflib
import hashlib
import html
import json
import re
import ssl
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

API = "https://api.github.com"
SLUG = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+")


def _slug(value):
    if not SLUG.fullmatch(value) or value.split("/")[-1] in {".", ".."}:
        raise ValueError("仓库名应使用 OWNER/REPO 格式")
    return value


def _api_url(url):
    if urlsplit(url).scheme != "https" or urlsplit(url).netloc != "api.github.com":
        raise ValueError("GitHub API 返回了非官方请求地址")
    return url


class _Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, _api_url(newurl))


class GitHub:
    def __init__(self, token=None):
        self.token = token
        context = ssl.create_default_context()
        if not context.get_ca_certs() and Path("/etc/ssl/cert.pem").is_file():
            context.load_verify_locations("/etc/ssl/cert.pem")
        self.opener = build_opener(_Redirect(), HTTPSHandler(context=context))

    def get(self, path_or_url, *, missing=False):
        url = _api_url(
            API + path_or_url if path_or_url.startswith("/") else path_or_url
        )
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "star-notebook/1",
        }
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        try:
            with self.opener.open(
                Request(url, headers=headers), timeout=20
            ) as response:
                link = re.search(
                    r'<([^>]+)>;\s*rel="next"', response.headers.get("Link", "")
                )
                return json.load(response), _api_url(link[1]) if link else None
        except HTTPError as exc:
            if exc.code == 404 and missing:
                return None, None
            when = exc.headers.get("X-RateLimit-Reset")
            hint = ""
            if (
                exc.headers.get("X-RateLimit-Remaining") == "0"
                and when
                and when.isdecimal()
            ):
                hint = (
                    "，额度重置时间 "
                    + datetime.fromtimestamp(int(when), UTC).isoformat()
                )
            raise RuntimeError(
                f"GitHub 请求失败 HTTP {exc.code}（{urlsplit(url).path}）{hint}"
            ) from None
        except (URLError, TimeoutError) as exc:
            raise RuntimeError(f"无法连接 GitHub（{urlsplit(url).path}）") from exc

    def repository(self, identifier):
        path = (
            f"/repositories/{identifier}"
            if isinstance(identifier, int)
            else "/repos/" + _slug(identifier)
        )
        return self.get(path)[0]

    def snapshot(self, repo):
        slug = _slug(repo["full_name"])
        path = f"/repos/{slug}"
        releases = {}
        url = f"{path}/releases?per_page=100"
        seen = set()
        while url:
            if url in seen:
                raise RuntimeError("GitHub Release 分页链接重复，本轮未写入")
            seen.add(url)
            page, url = self.get(url)
            for item in page:
                if item["draft"] or item["prerelease"] or not item["published_at"]:
                    continue
                body = item.get("body") or ""
                tag = item["tag_name"]
                fingerprint = hashlib.sha256((tag + "\0" + body).encode()).hexdigest()
                releases[str(item["id"])] = (
                    fingerprint,
                    tag,
                    _release_excerpt(body),
                    item["html_url"],
                    item["published_at"],
                )
        doc, _ = self.get(path + "/readme", missing=True)
        readme = None
        if doc:
            if doc.get("encoding") != "base64" or ("content" not in doc):
                raise RuntimeError(f"{slug} 的 README 超出内容接口范围，本轮未写入")
            text = base64.b64decode(doc["content"]).decode("utf-8", errors="replace")
            readme = (doc["sha"], text, doc["html_url"], doc["git_url"])
        return releases, readme


def _excerpt(line):
    line = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", line)
    line = re.sub(r"https?://\S+", "", line)
    line = re.sub(r"<[^>]+>", "", line)
    line = line.replace("**", "").replace("`", "")
    text = " ".join(line.strip(" \t\r\n#*`->").split())
    return text if len(text) <= 180 else text[:179] + "…"


def _release_excerpt(body):
    lines = [s.strip() for s in body.splitlines() if s.strip()]
    bullets = [s for s in lines if re.match(r"^(?:[-*+]\s|\d+[.)]\s)", s)]
    snippets = [
        _excerpt(s) for s in (bullets or lines) if not s.startswith(("<!--", "!["))
    ]
    snippets = [s for s in snippets if any(c.isalnum() for c in s)]
    snippets = snippets[:3]
    if not snippets:
        return "本次发行未提供可摘录的说明。"
    # Describe the topics actually visible in the quoted notes, without assuming
    # the effect of a change or sending private release notes to an external LLM.
    topics = {
        "检索": r"\b(search|retrieval|embeddings?)\b|检索|搜索",
        "同步": r"\b(sync|synchronization)\b|同步",
        "备份与恢复": r"\b(backup|restore)\b|备份|恢复",
        "界面与显示": r"\b(web app|dark mode|interface|theme|layout)\b|界面|主题",
        "性能": r"\b(performance|latency|throughput)\b|性能|延迟",
        "安全与权限": r"\b(security|vulnerabilit(?:y|ies)|permissions?|auth(?:entication|orization)?)\b|安全|权限",
        "部署与升级": r"\b(docker|upgrade|migration)\b|升级|迁移",
    }
    text = " ".join(snippets)
    matched = [
        label
        for label, pattern in topics.items()
        if re.search(pattern, text, re.IGNORECASE)
    ]
    prefix = "本次发行提及" + "、".join(matched) + "。" if matched else ""
    return prefix + "发行说明摘录 · " + " / ".join(snippets)


def _readme_diff(before, after):
    old, new = before.splitlines(), after.splitlines()
    added = removed = 0
    examples = []
    # Linear-memory grouped changes, including deletions and formatting-only edits.
    for op, a, b, c, d in difflib.SequenceMatcher(None, old, new).get_opcodes():
        if op == "equal":
            continue
        added += d - c
        removed += b - a
        for sign, lines in [("新增", new[c:d]), ("移除", old[a:b])]:
            if len(examples) < 3:
                sample = next((s for ln in lines if (s := _excerpt(ln))), "")
                if sample:
                    examples.append(f"{sign}「{sample}」")
    total = f"相较上次快照，增加 {added} 行、移除 {removed} 行。"
    return (
        total + " ".join(examples)
        if added or removed
        else "文件哈希已变化，可读文本行相同。"
    )


def ensure_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS digest_projects(
            id INTEGER PRIMARY KEY, slug TEXT NOT NULL COLLATE NOCASE, enabled INTEGER NOT NULL,
            revision INTEGER NOT NULL, readme_sha TEXT, readme_body TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS digest_releases(
            repo_id INTEGER NOT NULL, release_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
            PRIMARY KEY(repo_id,release_id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS digest_events(
            id INTEGER PRIMARY KEY, repo_id INTEGER NOT NULL, kind TEXT NOT NULL,
            title TEXT NOT NULL, detail TEXT NOT NULL, url TEXT NOT NULL, evidence TEXT,
            happened_at TEXT NOT NULL, is_read INTEGER NOT NULL DEFAULT 0)""")
    db.execute(
        "CREATE INDEX IF NOT EXISTS digest_unread ON digest_events(repo_id,is_read,happened_at)"
    )


def _event(db, repo_id, kind, title, detail, url, evidence, date):
    db.execute(
        "INSERT INTO digest_events(repo_id,kind,title,detail,url,evidence,happened_at) VALUES(?,?,?,?,?,?,?)",
        (repo_id, kind, title, detail, url, evidence, date),
    )


def _refresh_one(db, api, repo, state, history=False):
    rid, slug = repo["id"], _slug(repo["full_name"])
    releases, readme = api.snapshot(repo)
    sha, body, source, evidence = readme or (None, "", None, None)
    is_new = state is None
    now = datetime.now(UTC).isoformat(timespec="seconds")
    with db:
        if is_new:
            write = db.execute(
                "INSERT OR IGNORE INTO digest_projects VALUES(?,?,1,1,?,?)",
                (rid, slug, sha, body),
            )
        else:
            write = db.execute(
                "UPDATE digest_projects SET slug=?, enabled=1,revision=revision+1,readme_sha=?,readme_body=? WHERE id=? AND revision=?",
                (slug, sha, body, rid, state[0]),
            )
        if not write.rowcount:
            raise RuntimeError(f"{slug} 在本轮请求期间已被修改，请重新刷新")
        previous = dict(
            db.execute(
                "SELECT release_id,fingerprint FROM digest_releases WHERE repo_id=?",
                (rid,),
            )
        )
        recent = (
            sorted(releases, key=lambda key: releases[key][4], reverse=True)[:3]
            if history
            else []
        )
        count = 0
        for key, (fingerprint, tag, detail, url, published) in releases.items():
            if previous.get(key) == fingerprint:
                continue
            if not is_new or key in recent:
                title = ("修订发行说明 " if key in previous else "发布 ") + tag
                _event(
                    db,
                    rid,
                    "Release",
                    title,
                    detail,
                    url,
                    None,
                    now if key in previous else published,
                )
                count += 1
            db.execute(
                "INSERT INTO digest_releases VALUES(?,?,?) ON CONFLICT(repo_id,release_id) DO UPDATE SET fingerprint=excluded.fingerprint",
                (rid, key, fingerprint),
            )
        if not is_new and sha != state[1]:
            title = "README 内容更新" if sha else "README 已移除"
            _event(
                db,
                rid,
                "README",
                title,
                _readme_diff(state[2] or "", body),
                source or repo["html_url"],
                evidence,
                now,
            )
            count += 1
    return count


def _state(db, rid):
    return db.execute(
        "SELECT revision,readme_sha,readme_body,enabled FROM digest_projects WHERE id=?",
        (rid,),
    ).fetchone()


def watch(db, slug, token=None, history=False, *, api=None):
    ensure_schema(db)
    api = api or GitHub(token)
    repo = api.repository(_slug(slug))
    state = _state(db, repo["id"])
    if state and state[3]:
        return f"已在关注 {repo['full_name']}。运行 refresh 检查更新。"
    updates = _refresh_one(db, api, repo, state, history)
    return f"已关注 {repo['full_name']}。已保存基线，新增摘要 {updates} 条。"


def _projects(db, slug, enabled_only=False):
    sql = "SELECT id,slug FROM digest_projects WHERE 1=1"
    params = []
    if slug:
        sql += " AND slug=?"
        params.append(_slug(slug))
    if enabled_only:
        sql += " AND enabled=1"
    return list(db.execute(sql + " ORDER BY slug", params))


def refresh(db, slug=None, token=None, *, api=None):
    ensure_schema(db)
    api = api or GitHub(token)
    projects = _projects(db, slug, True)
    if slug and not projects:
        raise ValueError(f"找不到正在关注的仓库 {slug}")
    failures, done = [], []
    for rid, saved_slug in projects:
        state = _state(db, rid)
        if not state[3]:
            continue
        try:
            repo = api.repository(rid)
            count = _refresh_one(db, api, repo, state)
            done.append(f"{repo['full_name']} · 新增 {count} 条摘要")
        except (RuntimeError, ValueError) as exc:
            failures.append(f"{saved_slug} · {exc}")
    if failures:
        raise RuntimeError("\n".join(done + failures))
    return "\n".join(done) or "暂无关注项目。使用 watch OWNER/REPO 添加。"


def _safe(text):
    return re.sub(
        r"([\\`*_\[\]()!#|])", r"\\\1", html.escape(" ".join(text.split()), quote=False)
    )


def _source(address):
    url = urlsplit(address)
    if url.scheme != "https" or url.netloc not in {"github.com", "api.github.com"}:
        return ""
    return (
        address.replace("(", "%28")
        .replace(")", "%29")
        .replace(" ", "%20")
        .replace("\n", "")
    )


def render_digest(db, slug=None, include_read=False, mark_read=False, limit=20):
    ensure_schema(db)
    if not 1 <= limit <= 500:
        raise ValueError("limit 应为 1 至 500")
    where, params = [], []
    if slug:
        if not _projects(db, slug):
            raise ValueError(f"未订阅仓库 {slug}")
        where.append("p.slug=?")
        params.append(slug)
    if not include_read:
        where.append("e.is_read=0")
    sql = """SELECT e.id,p.slug,e.title,e.detail,e.url,e.evidence,e.happened_at FROM digest_events e
             JOIN digest_projects p ON p.id=e.repo_id"""
    if where:
        sql += " WHERE " + " AND ".join(where)
    rows = list(
        db.execute(
            sql + " ORDER BY e.happened_at DESC,e.id DESC LIMIT ?", (*params, limit)
        )
    )
    if not rows:
        return "暂无项目更新。" if include_read else "暂无未读更新。"
    lines = ["# 项目更新摘要", ""]
    for _, project, title, detail, url, evidence, date in rows:
        lines.append(f"- **{_safe(project)} · {_safe(title)}**（{date[:10]}）  ")
        refs = f"[原文]({_source(url)})"
        if evidence:
            refs += f" · [内容版本]({_source(evidence)})"
        lines.append(f"  {_safe(detail)} {refs}")
    if mark_read:
        with db:
            db.executemany(
                "UPDATE digest_events SET is_read=1 WHERE id=?",
                ((row[0],) for row in rows),
            )
    return "\n".join(lines)


def add_commands(subparsers):
    p = subparsers.add_parser("watch", help="关注一个 GitHub 项目")
    p.add_argument("repo", metavar="OWNER/REPO")
    p.add_argument(
        "--history", action="store_true", help="首次关注时将最近三条正式发行加入摘要"
    )
    p = subparsers.add_parser("unwatch", help="停止跟踪，保留已存摘要")
    p.add_argument("repo", metavar="OWNER/REPO")
    p = subparsers.add_parser("refresh", help="刷新关注项目的更新")
    p.add_argument("repo", nargs="?", metavar="OWNER/REPO")
    p = subparsers.add_parser("digest", help="查看带来源的更新摘要")
    p.add_argument("repo", nargs="?", metavar="OWNER/REPO")
    p.add_argument(
        "--all", dest="include_read", action="store_true", help="包含已读摘要"
    )
    p.add_argument("--mark-read", action="store_true", help="将本次显示的摘要标为已读")
    p.add_argument("--limit", type=int, default=20)


def run_command(args, db, token=None):
    if args.command == "watch":
        return watch(db, args.repo, token, args.history)
    if args.command == "refresh":
        return refresh(db, args.repo, token)
    if args.command == "digest":
        return render_digest(
            db, args.repo, args.include_read, args.mark_read, args.limit
        )
    if args.command == "unwatch":
        ensure_schema(db)
        with db:
            row = db.execute(
                "UPDATE digest_projects SET enabled=0,revision=revision+1 WHERE enabled=1 AND slug=?",
                (_slug(args.repo),),
            )
            if not row.rowcount:
                raise ValueError(f"找不到正在关注的仓库 {args.repo}")
        return f"已停止跟踪 {args.repo}，保留历史摘要。"
    raise ValueError("未知的摘要命令")
