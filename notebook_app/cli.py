"""Personal Karakeep workflows for Stars, source-backed retrieval and project updates."""

import argparse
from contextlib import closing
import getpass
import json
import os
import sys
from urllib.error import URLError
from urllib.parse import quote, urlencode

from . import digest, stars
from .local import (
    ROOT,
    Client,
    bootstrap,
    database,
    exclusive,
    profile_dir,
    save_item,
    site_url,
)
from .worker import profile_token


def parser():
    p = argparse.ArgumentParser(description="Star Notebook · 个人收藏与项目更新")
    p.add_argument(
        "--profile",
        default=os.getenv("NOTEBOOK_PROFILE", "personal"),
        help="本地隔离账号，默认 personal",
    )
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="初始化本地账号和访问密钥")
    sub.add_parser("status", help="显示实例、资料库、自动同步和上次刷新状态")
    sub.add_parser("mcp", help="启动官方只读 MCP，供 AI 客户端使用")
    sub.add_parser("set-token", help="为当前资料库保存 GitHub 只读令牌；输入空行可移除")
    s = sub.add_parser("sync", help="将 GitHub Stars 同步到收藏库，默认登记每小时刷新")
    s.add_argument("username")
    s.add_argument(
        "--public", action="store_true", help="仅访问公开 Stars，即使资料库已配置令牌"
    )
    s.add_argument("--once", action="store_true", help="只跑本次，不新增定时任务")
    s = sub.add_parser("unschedule", help="停止该账号的定时 Stars 同步")
    s.add_argument("username")
    s = sub.add_parser("clip", help="保存网页链接或一段带来源的选区")
    s.add_argument("url")
    s.add_argument("--title", required=True)
    s.add_argument("--text", help="原文选区。省略时抓取链接")
    s = sub.add_parser("search", help="检索收藏并显示来源")
    s.add_argument("query")
    s.add_argument("--mode", choices=("fts", "semantic", "hybrid"), default="hybrid")
    s.add_argument("--limit", type=int, default=5)
    s = sub.add_parser("read", help="按书签 ID 读正文或下一段")
    s.add_argument("bookmark_id")
    s.add_argument("--cursor", help="上一次响应给出的 nextCursor")
    digest.add_commands(sub)
    from . import pilots

    pilots.add_commands(sub)
    return p


def search_output(items):
    rows = []
    for item in items:
        data = item.get("content") or {}
        title = item.get("title") or data.get("title") or "收藏"
        src = data.get("url") or data.get("sourceUrl") or ""
        excerpt = " ".join(
            (
                data.get("text") or data.get("description") or item.get("summary") or ""
            ).split()
        )[:240]
        rows.append(
            "\n".join(x for x in (f"{title}  [{item['id']}]", src, excerpt) if x)
        )
    return "\n\n".join(rows) or "没有找到相关收藏。"


def run(args):
    folder = profile_dir(args.profile)
    command = args.command
    if command == "init":
        bootstrap(args.profile)
        return f"{site_url()}  ·  登录信息位于 {folder / 'login.json'}"
    client = Client(folder)
    if command == "mcp":
        os.environ["KARAKEEP_API_ADDR"] = site_url()
        os.environ["KARAKEEP_API_KEY"] = client.keys["reader"]
        entry = ROOT / "mcp/node_modules/@karakeep/mcp/dist/index.js"
        if not entry.is_file():
            raise ValueError("请先运行 bin/mcp-prepare 安装官方 MCP。")
        os.execvp("node", ["node", str(entry)])
    if command == "set-token":
        token = getpass.getpass("GitHub read token (empty clears): ").strip()
        with exclusive(folder):
            file = folder / "github.token"
            if token:
                if "\n" in token:
                    raise ValueError("令牌无效")
                from tempfile import NamedTemporaryFile

                with NamedTemporaryFile("w", dir=folder, delete=False) as temp:
                    temp.write(token)
                os.replace(temp.name, file)
            else:
                file.unlink(missing_ok=True)
        return "已更新当前资料库的 GitHub 凭据。"
    if command == "search":
        if not 1 <= args.limit <= 100:
            raise ValueError("limit 应为 1 至 100")
        return search_output(client.search(args.query, args.mode, args.limit))
    if command == "read":
        suffix = "?" + urlencode({"cursor": args.cursor}) if args.cursor else ""
        data = client.request(
            "GET",
            "/bookmarks/" + quote(args.bookmark_id, safe="") + "/content" + suffix,
        )
        return json.dumps(data, ensure_ascii=False, indent=2)
    with exclusive(folder), closing(database(folder)) as db:
        token = os.getenv("GITHUB_TOKEN") or profile_token(folder)
        if command == "status":
            jobs = [
                a
                for (a,) in db.execute("SELECT account FROM scheduled ORDER BY account")
            ]
            digest.ensure_schema(db)
            watches = [
                s
                for (s,) in db.execute(
                    "SELECT slug FROM digest_projects WHERE enabled=1 ORDER BY slug"
                )
            ]
            history = folder / "last-refresh.json"
            return json.dumps(
                {
                    "url": site_url(),
                    "profile": args.profile,
                    "login_file": str(folder / "login.json"),
                    "scheduled_stars": jobs,
                    "watched": watches,
                    "last_worker_run": json.loads(history.read_text())
                    if history.exists()
                    else None,
                },
                ensure_ascii=False,
                indent=2,
            )
        if command == "sync":
            if args.public:
                token = None
            result = stars.sync(db, client, args.username, token)
            if not args.once:
                if token and token != profile_token(folder):
                    raise ValueError(
                        "本次同步成功。自动同步需要本资料库的凭据，请运行 set-token 后再次 sync；单次可使用 --once。"
                    )
                with db:
                    db.execute(
                        "INSERT INTO scheduled(account,needs_token) VALUES (?,?) ON CONFLICT(account) DO UPDATE SET needs_token=excluded.needs_token",
                        (result["account"], int(bool(token))),
                    )
            return json.dumps(result, ensure_ascii=False, indent=2)
        if command == "unschedule":
            with db:
                db.execute(
                    "DELETE FROM scheduled WHERE account=?", (args.username.lower(),)
                )
            return "已停止该账号的定时同步。"
        if command == "clip":
            return save_item(db, client, args.title, args.url, args.text)
        if command in ("watch", "unwatch", "refresh", "digest"):
            result = digest.run_command(args, db, token)
            if command in ("refresh", "watch"):
                from .publication import publish

                publish(db, client)
            return result
        from . import pilots

        return pilots.run_command(args, db, client)


def main():
    os.umask(0o077)
    try:
        print(run(parser().parse_args()))
    except (ValueError, RuntimeError, OSError, URLError) as err:
        sys.exit(str(err))


if __name__ == "__main__":
    main()
