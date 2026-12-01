import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from notebook_app import digest, local
from notebook_app import guide_actions as guide


class GuideActionsTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(local, "DATA", self.root))
        for profile in ("demo", "personal"):
            folder = self.root / profile
            folder.mkdir()
            (folder / "keys.json").write_text('{"reader":"r","writer":"w"}')
        self.personal = self.root / "personal"

    def test_first_run_and_isolation(self):
        with closing(local.database(self.personal)) as db, db:
            db.execute("INSERT INTO scheduled VALUES ('private-account',1)")
        self.assertEqual(
            guide.state(False), {"demo": True, "personal": False, "accounts": []}
        )
        self.assertEqual(guide.state(True)["accounts"], ["private-account"])
        self.assertEqual(guide.recent_digest("demo"), {"items": []})
        self.assertFalse((self.root / "demo/state.sqlite3").exists())
        (self.root / "demo/keys.json").unlink()
        self.assertFalse(guide.state(False)["demo"])
        for scope in ["../personal", "company-demo", None]:
            with self.assertRaises(ValueError):
                guide.search(scope, "search")
            with self.assertRaises(ValueError):
                guide.recent_digest(scope)

    def test_digest_reads_only_requested_profile_without_marking_read(self):
        with closing(local.database(self.root / "demo")) as db:
            digest.ensure_schema(db)
            with db:
                db.execute(
                    "INSERT INTO digest_projects VALUES (1,'org/repo',1,1,NULL,NULL)"
                )
                db.execute(
                    """INSERT INTO digest_events(repo_id,kind,title,url,detail,happened_at)
                       VALUES (1,'Release','v1','https://github.com/org/repo/releases/tag/v1',
                       '某次更新','2026-12-01T01:00:00Z')"""
                )
            (item,) = guide.recent_digest("demo")["items"]
            self.assertEqual(item["url"], "https://github.com/org/repo/releases/tag/v1")
            self.assertIn("v1", item["title"])
            self.assertIn("2026-12-01 · 某次更新", item["excerpt"])
            self.assertEqual(
                db.execute("SELECT is_read FROM digest_events").fetchone(), (0,)
            )
        self.assertEqual(guide.recent_digest("personal"), {"items": []})

    def test_search_during_sync_reads_only_selected_profile(self):
        client = self.enterContext(patch.object(local, "Client"))
        client.return_value.search.return_value = [
            {
                "content": {
                    "type": "text",
                    "sourceUrl": "https://example.org",
                    "text": "收藏 原文",
                }
            },
            {
                "title": "已有标题",
                "content": {"url": "javascript:void(0)"},
                "summary": "摘要",
            },
        ]
        with local.exclusive(self.personal):
            rows = guide.search("demo", " 数据库 ")["items"]
            self.assertEqual(guide.state(True)["accounts"], [])
        client.assert_called_once_with(self.root / "demo")
        client.return_value.search.assert_called_once_with(
            "数据库", mode="hybrid", limit=8
        )
        self.assertEqual(
            rows[0],
            {
                "url": "https://example.org",
                "title": "example.org",
                "excerpt": "收藏 原文",
            },
        )
        self.assertEqual(rows[1]["url"], "")

    def test_named_repository_is_promoted_before_pending_embeddings(self):
        client = self.enterContext(patch.object(local, "Client"))
        client.return_value.search.side_effect = [
            [
                {
                    "id": "other",
                    "title": "unrelated",
                    "content": {"url": "https://github.com/other/repo"},
                }
            ],
            [
                {
                    "id": "target",
                    "title": "m-bain/whisperX",
                    "content": {
                        "url": "https://github.com/m-bain/whisperX",
                        "description": "word timestamps",
                    },
                }
            ],
        ]
        rows = guide.search("demo", "WhisperX 能做什么？")["items"]
        self.assertEqual(rows[0]["title"], "m-bain/whisperX")

    def test_github_homepage_or_login_only(self):
        for value in (
            "Octo-Cat",
            "@OCTO-CAT",
            "github.com/octo-cat",
            "https://github.com/Octo-Cat/?tab=stars",
        ):
            self.assertEqual(guide.github_account(value), "octo-cat")
        for value in (
            None,
            42,
            "x" * 40,
            "-octo",
            "a--b",
            "a_",
            "example.org",
            "https://example.org/octo",
            "https://octo@github.com/octo",
            "https://github.com/user/repo",
            "https://github.com//octo",
            "https://git\nhub.com/demo",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                guide.github_account(value)

    def test_sync_protects_authenticated_schedule_and_retries_public(self):
        backend = self.enterContext(
            patch.object(guide.stars, "sync", return_value={"fetched": 2})
        )
        with closing(local.database(self.personal)) as db, db:
            db.execute("INSERT INTO scheduled VALUES ('private-account',1)")
        with self.assertRaisesRegex(ValueError, "已开启授权同步"):
            guide.sync("Private-Account")
        with (
            local.exclusive(self.personal),
            self.assertRaisesRegex(RuntimeError, "正在更新"),
        ):
            guide.sync("octocat")
        backend.assert_not_called()
        for _ in range(2):
            self.assertEqual(
                guide.sync("https://github.com/octocat"),
                {"account": "octocat", "count": 2},
            )
        self.assertEqual(backend.call_args.kwargs, {"token": None})
        with closing(local.database(self.personal)) as db:
            self.assertEqual(
                db.execute("SELECT * FROM scheduled ORDER BY account").fetchall(),
                [("octocat", 0), ("private-account", 1)],
            )
        backend.side_effect = RuntimeError(
            "Could not complete GitHub Stars listing (HTTP 404)"
        )
        with self.assertRaisesRegex(ValueError, "找不到"):
            guide.sync("missing-user")
        self.assertNotIn("missing-user", guide.state(True)["accounts"])

    def test_clip_uses_link_creation_without_overriding_title(self):
        client = self.enterContext(patch.object(local, "Client"))
        client.return_value.request.return_value = {"id": "bookmark"}
        self.assertEqual(guide.clip(" https://example.org "), {})
        client.assert_called_once_with(self.personal)
        client.return_value.request.assert_called_once_with(
            "POST",
            "/bookmarks",
            {"type": "link", "url": "https://example.org", "source": "api"},
        )
        for invalid in (
            None,
            "file:///tmp/demo",
            "https://x:p@example.com/",
            "http://example.com:bad",
        ):
            with self.assertRaises(ValueError):
                guide.clip(invalid)

    def test_watch_project_with_no_release_and_repeated_clicks(self):
        github = self.enterContext(patch.object(digest, "GitHub"))
        github.return_value.repository.return_value = {
            "id": 91,
            "full_name": "org/repo",
        }
        github.return_value.snapshot.return_value = ({}, None)
        for project in ("https://github.com/org/repo/", "Org/Repo"):
            self.assertEqual(guide.watch(project), {"items": []})
        github.return_value.snapshot.assert_called_once()
        with closing(local.database(self.personal)) as db:
            self.assertEqual(
                db.execute("SELECT slug,enabled FROM digest_projects").fetchall(),
                [("org/repo", 1)],
            )
        for invalid in (
            "org",
            "https://example.org/org/repo",
            "https://github.com/org/repo/releases",
            "org/..",
        ):
            with self.assertRaises(ValueError):
                guide.watch(invalid)


if __name__ == "__main__":
    unittest.main()
