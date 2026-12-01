import tempfile
import unittest
from pathlib import Path
from contextlib import closing
from notebook_app.local import database, save_item


class DroppedResponse:
    def __init__(self):
        self.saved = []

    def request(self, method, path, body=None):
        if method == "GET":
            return {"bookmarks": self.saved, "nextCursor": None}
        self.saved.append(
            {
                "id": "original",
                "title": body["title"],
                "content": {
                    "type": "text",
                    "sourceUrl": body.get("sourceUrl"),
                    "text": body["text"],
                },
            }
        )
        raise ConnectionError("Response lost after creating bookmark")


class CaptureRetry(unittest.TestCase):
    def test_reuses_saved_text_after_ambiguous_post(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            closing(database(Path(directory))) as db,
        ):
            remote = DroppedResponse()
            args = (db, remote, "文章", "https://example.org/article", "段落")
            with self.assertRaises(ConnectionError):
                save_item(*args)
            self.assertEqual(save_item(*args), "original")
            self.assertEqual(len(remote.saved), 1)
