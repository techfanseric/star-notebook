import argparse
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from notebook_app import pilots
from notebook_app.local import database


class PilotsTest(unittest.TestCase):
    def test_srt_has_cue_times_and_preserves_query(self):
        url = "https://www.youtube.com/watch?v=abc&t=17"
        text = "1\n00:00:01,000 --> 00:00:02,100\n甲\n\n2\n00:00:31,400 --> 00:00:35,000\n乙"
        items = pilots.subtitle_items(text, "片", url)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[1][1], "https://www.youtube.com/watch?v=abc&t=31")
        self.assertIn("00:00:31,400", items[1][2])

    def test_csv_validated_before_remote_writes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "orders.csv"
            path.write_text(
                "title,url\ngood,https://example.org/test\nbad,mailto:invalid"
            )
            client = Mock()
            with self.assertRaises(ValueError):
                pilots.run_command(
                    argparse.Namespace(pilot_command="import-orders", file=path),
                    None,
                    client,
                )
            client.request.assert_not_called()

    def test_profiles_and_retries(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "doc.md"
            path.write_text("团队指南")
            args = argparse.Namespace(
                pilot_command="import-doc", file=path, title=None, url=""
            )
            for name in ("one", "two"):
                profile = root / name
                profile.mkdir()
                db = database(profile)
                client = Mock()
                client.request.return_value = {"id": name}
                pilots.run_command(args, db, client)
                pilots.run_command(args, db, client)
                self.assertEqual(
                    [c.args[0] for c in client.request.call_args_list], ["POST", "GET"]
                )
                self.assertEqual(
                    db.execute("SELECT bookmark_id FROM saved_text").fetchone()[0], name
                )
                db.close()

    def test_budget_includes_topic_only_and_best_fit(self):
        with tempfile.TemporaryDirectory() as folder:
            db = database(Path(folder))
            with db:
                db.executemany(
                    "INSERT INTO audio VALUES(?,?,?,?)",
                    [
                        ("https://example.org/a", "A", 22, "tech"),
                        ("https://example.org/b", "B", 15, "tech"),
                        ("https://example.org/c", "C", 15, "tech"),
                        ("https://example.org/d", "D", 30, "music"),
                    ],
                )
            result = pilots.listen(db, 30, "TECH")
            self.assertIn("30 / 30", result)
            self.assertIn("- B", result)
            self.assertIn("- C", result)
            self.assertNotIn("- D", result)
            db.close()


if __name__ == "__main__":
    unittest.main()
