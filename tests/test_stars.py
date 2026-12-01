import sqlite3
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from notebook_app import stars


def edge(repo_id, slug, private=False):
    return {
        "starred_at": "2026-12-01T00:00:00Z",
        "repo": {
            "id": repo_id,
            "full_name": slug,
            "html_url": "https://github.com/" + slug,
            "private": private,
            "default_branch": "main",
        },
    }


class Bookmarks:
    def __init__(self):
        self.rows = {}
        self.fail_at = None
        self.calls = []  # remote writes
        self.reads = []
        self.page_size = 100
        self.next_id = 1
        self.fail_cursor = None

    def request(self, method, path, body=None):
        if method == "GET":
            self.reads.append(path)
            start = int(parse_qs(urlsplit(path).query).get("cursor", ["0"])[0])
            if start == self.fail_cursor:
                raise RuntimeError("bookmark listing failed")
            rows = list(self.rows.values())
            batch = [
                {"id": row["id"], "content": {"type": "link", "url": row["url"]}}
                for row in rows[start : start + self.page_size]
            ]
            after = start + len(batch)
            return {
                "bookmarks": batch,
                "nextCursor": str(after) if after < len(rows) else None,
            }
        self.calls.append((method, path, body))
        if body["url"] == self.fail_at:
            raise RuntimeError("Karakeep write failed")
        if method == "POST":
            self_match = next(
                (r for r in self.rows.values() if r["url"] == body["url"]), None
            )
            if self_match:
                return self_match
            bookmark_id = str(self.next_id)
            self.next_id += 1
            self.rows[bookmark_id] = {**body, "id": bookmark_id}
            return self.rows[bookmark_id]
        if method == "PATCH":
            row = self.rows[path.split("/")[-1]]
            row.update(body)
            return row
        raise AssertionError(method)


class TestSync(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.client = Bookmarks()
        self.pages = [[edge(11, "org/one")], [edge(12, "org/two")]]
        self.cached = set()
        self.fail_page = None
        self.inaccessible = set()
        self.token_owner = "alice"
        self.paths = []
        mocker = patch.object(stars, "_github", side_effect=self.github)
        mocker.start()
        self.addCleanup(mocker.stop)

    def github(self, path, token, *, etag=None, **_):
        self.paths.append(path)
        if path == "/user":
            return 200, {}, {"login": self.token_owner}
        if path.startswith("/repositories/"):
            repo_id = int(path.split("/")[-1])
            return (
                (404, {}, None)
                if repo_id in self.inaccessible
                else (200, {}, {"id": repo_id})
            )
        page = int(parse_qs(urlsplit(path).query)["page"][0])
        if page == self.fail_page:
            raise RuntimeError("simulated GitHub page failure")
        if page in self.cached:
            self.assertEqual(etag, f"page-{page}")
            return 304, {}, None
        headers = {"ETag": f"page-{page}"}
        if page < len(self.pages):
            headers["Link"] = (
                f'<https://api.github.com/user/12345/starred?page={page + 1}>; rel="next"'
            )
        return 200, headers, self.pages[page - 1]

    def sync(self, name="alice", token=None):
        return stars.sync(self.db, self.client, name, token)

    def test_rename_replay_unstar_and_restar(self):
        self.assertEqual(self.sync()["linked"], 2)
        self.client.rows["1"]["note"] = "My notebook"
        self.client.rows["1"]["title"] = "My title"
        self.cached = {1, 2}
        self.assertEqual(self.sync()["cached_pages"], 2)
        self.assertEqual(len(self.client.calls), 2)
        self.cached.clear()
        self.pages = [[edge(11, "org/renamed")]]
        result = self.sync()
        self.assertEqual((result["renamed"], result["unstarred"]), (1, 1))
        self.assertEqual(self.client.rows["1"]["title"], "My title")
        self.assertEqual(self.client.rows["1"]["note"], "My notebook")
        self.assertEqual(self.client.rows["1"]["url"], "https://github.com/org/renamed")
        self.assertEqual(
            self.db.execute(
                "SELECT bookmark_id,active FROM stars ORDER BY repo_id"
            ).fetchall(),
            [("1", 1), ("2", 0)],
        )
        self.pages[0].append(edge(12, "org/two"))
        self.assertEqual(self.sync()["reactivated"], 1)
        self.assertEqual(len(self.client.rows), 2)

    def test_partial_listing_preserves_state(self):
        self.sync()
        self.fail_page = 2
        self.pages[0] = [edge(99, "org/new")]
        with self.assertRaisesRegex(RuntimeError, "page failure"):
            self.sync()
        self.assertEqual(
            self.db.execute(
                "SELECT repo_id FROM stars WHERE active=1 ORDER BY repo_id"
            ).fetchall(),
            [(11,), (12,)],
        )
        self.assertEqual(len(self.client.calls), 2)

    def test_remote_write_failure_retries_without_duplicate(self):
        self.client.fail_at = "https://github.com/org/two"
        with self.assertRaisesRegex(RuntimeError, "write failed"):
            self.sync()
        self.assertEqual(self.db.execute("SELECT count(*) FROM stars").fetchone()[0], 0)
        self.assertEqual(len(self.client.rows), 1)
        self.client.fail_at = None
        self.sync()
        self.assertEqual(len(self.client.rows), 2)
        self.assertEqual(
            self.db.execute(
                "SELECT repo_id,bookmark_id FROM stars ORDER BY repo_id"
            ).fetchall(),
            [(11, "1"), (12, "2")],
        )

    def test_accounts_and_auth_visibility(self):
        self.pages = [[edge(11, "org/one"), edge(13, "org/secret", private=True)]]
        self.sync("ALICE", "sample")
        self.assertTrue(any(path.startswith("/user/starred?") for path in self.paths))
        self.pages = [[edge(12, "org/two")]]
        self.sync("bob")
        self.assertEqual(self.sync()["unconfirmed"], 1)
        self.assertEqual(
            self.db.execute(
                "SELECT active FROM stars WHERE account=? AND repo_id=13", ("alice",)
            ).fetchone()[0],
            1,
        )
        self.inaccessible = {13}
        self.assertEqual(self.sync(token="sample")["unconfirmed"], 1)
        self.assertEqual(
            self.db.execute(
                'SELECT count(*) FROM stars WHERE account="bob" AND active'
            ).fetchone()[0],
            1,
        )
        with self.assertRaisesRegex(ValueError, "token must belong"):
            self.sync("bob", "sample")

    def test_deleted_bookmark_restored_after_pagination_for_both_accounts(self):
        self.sync("alice")
        self.sync("bob")
        self.pages = [[edge(12, "org/two")]]
        self.sync("bob")  # only Alice still stars org/one
        del self.client.rows["1"]
        self.client.rows["manual"] = {"id": "manual", "url": "https://example.org"}
        self.client.page_size = 1
        self.pages = [[edge(11, "new/renamed")], [edge(12, "org/two")]]
        self.client.reads.clear()
        self.client.calls.clear()
        result = self.sync("alice")
        self.assertEqual(result["restored"], 1)
        self.assertEqual(len(self.client.reads), 2)
        self.assertEqual([c[0] for c in self.client.calls], ["POST"])
        self.assertEqual(
            self.db.execute(
                "SELECT account,bookmark_id,full_name,active FROM stars WHERE repo_id=11 ORDER BY account"
            ).fetchall(),
            [("alice", "3", "new/renamed", 1), ("bob", "3", "new/renamed", 0)],
        )
        self.client.calls.clear()
        self.assertEqual(self.sync("bob")["reactivated"], 1)
        self.assertEqual(self.client.calls, [])

    def test_partial_karakeep_listing_never_recreates(self):
        self.sync()
        self.client.page_size = 1
        self.client.fail_cursor = 1
        self.client.calls.clear()
        with self.assertRaisesRegex(RuntimeError, "listing failed"):
            self.sync()
        self.assertEqual(self.client.calls, [])
        self.assertEqual(
            self.db.execute("SELECT revision FROM star_scans").fetchone()[0], 1
        )

    def test_deleted_bookmark_restored_on_unchanged_github_snapshot(self):
        self.sync()
        del self.client.rows["2"]
        self.cached.update((1, 2))
        result = self.sync()
        self.assertEqual((result["restored"], result["cached_pages"]), (1, 2))
        self.assertEqual(
            self.db.execute(
                "SELECT bookmark_id FROM stars WHERE repo_id=12"
            ).fetchone()[0],
            "3",
        )

    def test_duplicate_entries_abort_before_any_remote_writes(self):
        self.pages = [[edge(11, "org/one")], [edge(11, "org/one")]]
        with self.assertRaisesRegex(RuntimeError, "during pagination"):
            self.sync()
        self.assertEqual(self.client.calls, [])

    def test_recycled_url_never_links_old_notes_to_another_id(self):
        self.pages = [[edge(11, "org/one")]]
        self.sync()
        self.pages = [[edge(15, "org/one")]]
        with self.assertRaisesRegex(RuntimeError, "reused"):
            self.sync()
        self.assertEqual(
            self.db.execute("SELECT repo_id FROM stars").fetchall(), [(11,)]
        )


if __name__ == "__main__":
    unittest.main()
