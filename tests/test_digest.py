import sqlite3
import unittest
from argparse import Namespace

from notebook_app import digest


class RepositoryFixture:
    def __init__(self):
        self.name = "test/manual"
        self.fail = False
        self.releases = {}
        self.readme = self.document("one", "Original feature\n")

    def repository(self, key):
        if key not in (7, self.name):
            raise RuntimeError("unexpected repository identity")
        return {
            "id": 7,
            "full_name": self.name,
            "html_url": "https://github.com/" + self.name,
        }

    def snapshot(self, repository):
        if self.fail:
            raise RuntimeError("connection interrupted")
        return self.releases, self.readme

    def release(self, number, notes):
        self.releases[str(number)] = (
            f"hash-{notes}",
            f"v{number}",
            notes,
            f"https://github.com/{self.name}/releases/tag/v{number}",
            f"2026-11-{number:02d}T12:00:00Z",
        )

    def document(self, sha, text):
        return (
            sha,
            text,
            f"https://github.com/{self.name}/blob/main/README.md",
            f"https://api.github.com/repos/{self.name}/git/blobs/{sha}",
        )


class DigestTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.gh = RepositoryFixture()
        self.gh.release(1, "First release")

    def follow(self, history=False):
        return digest.watch(self.db, self.gh.name, history=history, api=self.gh)

    def poll(self):
        return digest.refresh(self.db, api=self.gh)

    def test_complete_refresh_atomic_and_idempotent(self):
        self.follow()
        self.assertEqual(digest.render_digest(self.db), "暂无未读更新。")
        self.gh.release(2, "Two")
        self.gh.release(3, "Three")
        self.gh.readme = self.gh.document("two", "New option\n")
        self.gh.fail = True
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            self.poll()
        self.assertEqual(digest.render_digest(self.db), "暂无未读更新。")
        self.gh.fail = False
        self.poll()
        self.poll()
        count = self.db.execute("SELECT count(*) FROM digest_events").fetchone()[0]
        self.assertEqual(count, 3)
        summary = digest.render_digest(self.db)
        for snippet in (
            "发布 v2",
            "发布 v3",
            "New option",
            "Original feature",
            "增加 1 行、移除 1 行",
            "/git/blobs/two",
        ):
            self.assertIn(snippet, summary)
        self.assertNotIn("发布 v1", summary)
        digest.render_digest(self.db, mark_read=True, limit=1)
        self.assertEqual(
            self.db.execute("SELECT sum(is_read) FROM digest_events").fetchone()[0], 1
        )
        digest.render_digest(self.db, mark_read=True)
        self.assertEqual(digest.render_digest(self.db), "暂无未读更新。")
        self.assertIn("发布 v2", digest.render_digest(self.db, include_read=True))

    def test_history_rename_edits_and_pause(self):
        for n in range(2, 7):
            self.gh.release(n, f"Change {n}")
        self.follow(history=True)
        snapshot = digest.render_digest(self.db)
        self.assertIn("v6", snapshot)
        self.assertNotIn("v3", snapshot)
        self.follow(history=True)
        self.assertEqual(snapshot, digest.render_digest(self.db))
        digest.run_command(Namespace(command="unwatch", repo=self.gh.name), self.db)
        self.gh.release(3, "Patched note")
        self.gh.readme = None
        self.assertIn("暂无关注项目", self.poll())
        self.assertEqual(snapshot, digest.render_digest(self.db))
        self.gh.name = "renamed/manual"
        self.follow()
        self.assertIn("renamed/manual", digest.render_digest(self.db, self.gh.name))
        self.assertIn("修订发行说明 v3", digest.render_digest(self.db))
        self.assertIn("README 已移除", digest.render_digest(self.db))
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM digest_projects").fetchone()[0], 1
        )

    def test_exact_excerpt_and_input_validation(self):
        summary = digest._release_excerpt(
            "## Update\n\n- Added [backup](https://example.org) support\n* Fixed retries"
        )
        self.assertIn("Added backup support", summary)
        self.assertIn("Fixed retries", summary)
        with self.assertRaises(ValueError):
            digest.watch(self.db, "example/../escape")
        with self.assertRaises(ValueError):
            digest._api_url("https://external.example/path")
        with self.assertRaises(ValueError):
            digest.render_digest(self.db, limit=0)


if __name__ == "__main__":
    unittest.main()
