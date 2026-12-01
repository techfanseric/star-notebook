import sqlite3
import unittest
from urllib.error import HTTPError

from notebook_app import digest, publication


class LocalBookmarks:
    def __init__(self):
        self.records = {}
        self.created = 0
        self.patches = 0
        self.fail_on_create = False

    def request(self, method, path, body=None):
        if path.startswith("/bookmarks?"):
            return {"bookmarks": list(self.records.values()), "nextCursor": None}
        if method == "POST":
            self.created += 1
            ident = str(self.created)
            self.records[ident] = {
                "id": ident,
                "title": body["title"],
                "note": body["note"],
                "content": {"type": "text", "text": body["text"]},
            }
            if self.fail_on_create:
                self.fail_on_create = False
                raise TimeoutError("POST response lost")
            return self.records[ident]
        ident = path.split("/")[-1]
        if ident not in self.records:
            raise HTTPError(path, 404, "gone", {}, None)
        if method == "PATCH":
            self.patches += 1
            self.records[ident]["content"]["text"] = body["text"]
        return self.records[ident]


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.client = LocalBookmarks()
        digest.ensure_schema(self.db)
        with self.db:
            self.db.execute(
                "INSERT INTO digest_projects VALUES(7,'org/sample',1,1,NULL,'')"
            )

    def event(self, n):
        with self.db:
            digest._event(
                self.db,
                7,
                "Release",
                f"发布 v{n}",
                "新增离线备份。",
                f"https://github.com/org/sample/releases/tag/v{n}",
                None,
                f"2026-12-{n:02}T00:00:00Z",
            )

    def test_read_state_does_not_erase_or_duplicate_digest(self):
        self.assertIn("没有", publication.publish(self.db, self.client))
        self.event(1)
        publication.publish(self.db, self.client)
        digest.render_digest(self.db, mark_read=True)
        publication.publish(self.db, self.client)
        self.assertEqual(self.client.patches, 0)
        self.client.records["1"]["title"] = "我的摘要"
        self.event(2)
        publication.publish(self.db, self.client)
        self.assertEqual((self.client.created, self.client.patches), (1, 1))
        self.assertEqual(self.client.records["1"]["title"], "我的摘要")
        self.assertIn("/tag/v1", self.client.records["1"]["content"]["text"])
        self.assertIn("/tag/v2", self.client.records["1"]["content"]["text"])
        self.client.records.clear()
        publication.publish(self.db, self.client)
        self.assertEqual(set(self.client.records), {"2"})

    def test_remote_calls_hold_database_lock(self):
        self.event(1)
        original = self.client.request

        def guarded_request(*args):
            self.assertTrue(self.db.in_transaction)
            return original(*args)

        self.client.request = guarded_request
        publication.publish(self.db, self.client)
        publication.publish(self.db, self.client)
        self.assertFalse(self.db.in_transaction)

    def test_lost_create_response_recovers_canonical_id(self):
        self.event(1)
        self.client.fail_on_create = True
        with self.assertRaises(TimeoutError):
            publication.publish(self.db, self.client)
        publication.publish(self.db, self.client)
        self.assertEqual(self.client.created, 1)
        self.assertEqual(
            self.db.execute("SELECT bookmark_id FROM digest_publication").fetchone()[0],
            "1",
        )
