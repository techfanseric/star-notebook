import sqlite3
import tempfile
import unittest
from pathlib import Path

from notebook_app import native_questions


class FakeKarakeep:
    def __init__(self, question="问 Magpie：哪个项目适合离线备份？"):
        self.records = {
            "q1": {
                "id": "q1",
                "title": None,
                "note": None,
                "createdAt": "2026-12-01T10:00:00.000Z",
                "content": {"type": "text", "text": question},
            }
        }
        self.posts = 0
        self.fail_post_once = False

    def request(self, method, path, body=None):
        if path.startswith("/bookmarks?"):
            rows = sorted(self.records.values(), key=lambda row: row["createdAt"], reverse=True)
            return {"bookmarks": rows, "nextCursor": None}
        ident = path.rsplit("/", 1)[-1]
        if method == "GET":
            if ident not in self.records:
                raise RuntimeError("404")
            return self.records[ident]
        if method == "POST":
            self.posts += 1
            ident = f"answer-{self.posts}"
            self.records[ident] = {
                "id": ident,
                "title": body["title"],
                "note": body["note"],
                "createdAt": "2026-12-01T10:00:01.000Z",
                "content": {"type": "text", "text": body["text"]},
            }
            if self.fail_post_once:
                self.fail_post_once = False
                raise TimeoutError("response lost")
            return self.records[ident]
        raise AssertionError((method, path, body))


def answer(scope, kind, question, model):
    assert (kind, model) == ("search", None)
    return {
        "answer": "建议使用 SQLite 的 VACUUM INTO。[1]",
        "sources": [
            {
                "title": "SQLite",
                "url": "https://github.com/sqlite/sqlite",
                "excerpt": "官方备份文档",
            },
            {
                "title": "模型捏造的仓库",
                "url": "javascript:alert(1)",
                "excerpt": "不要展示",
            },
        ],
        "model": "test",
    }


class NativeQuestionTests(unittest.TestCase):
    def run_question(self, client, scope="personal", answerer=answer):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            first = native_questions.run_once(scope, folder, client, answerer)
            return first, folder

    def test_creates_separate_native_answer_with_repository_and_link(self):
        client = FakeKarakeep()
        with tempfile.TemporaryDirectory() as root:
            first = native_questions.run_once("personal", Path(root), client, answer)
            self.assertEqual(first["done"], 1)
        self.assertEqual(client.posts, 1)
        answer_record = client.records["answer-1"]
        self.assertIn("Magpie 回答 · 哪个项目适合离线备份？", answer_record["title"])
        body = answer_record["content"]["text"]
        self.assertIn("**原问题**", body)
        self.assertIn("**结论**", body)
        self.assertIn("sqlite/sqlite", body)
        self.assertIn("https://github.com/sqlite/sqlite", body)
        self.assertNotIn("javascript:", body)
        self.assertEqual(client.records["q1"]["content"]["text"], "问 Magpie：哪个项目适合离线备份？")

    def test_lost_post_response_recovers_without_second_model_call_or_post(self):
        client = FakeKarakeep()
        client.fail_post_once = True
        calls = []

        def counted(*args):
            calls.append(args)
            return answer(*args)

        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            first = native_questions.run_once("personal", folder, client, counted)
            self.assertEqual(first["error"], 1)  # response-loss is queued for retry
            self.assertEqual(client.posts, 1)
            with sqlite3.connect(folder / "native_questions.sqlite3") as db:
                db.execute("UPDATE native_questions SET next_attempt_at=0")
                db.commit()
            second = native_questions.run_once("personal", folder, client, counted)
        self.assertEqual(second["done"], 1)
        self.assertEqual((len(calls), client.posts), (1, 1))

    def test_user_edit_supersedes_pending_answer(self):
        client = FakeKarakeep()
        client.fail_post_once = True
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            native_questions.run_once("personal", folder, client, answer)
            with sqlite3.connect(folder / "native_questions.sqlite3") as db:
                db.execute("UPDATE native_questions SET next_attempt_at=0")
                db.commit()
            client.records["q1"]["content"]["text"] = "我改写了问题，不要自动回答"
            result = native_questions.run_once("personal", folder, client, answer)
            status = sqlite3.connect(folder / "native_questions.sqlite3").execute(
                "SELECT status FROM native_questions WHERE bookmark_id='q1'"
            ).fetchone()[0]
        self.assertEqual(result["stale"], 1)
        self.assertEqual(status, "stale")
        self.assertEqual(client.posts, 1)

    def test_normal_text_and_bare_prefix_are_ignored(self):
        for text in ("普通笔记", "问 Magpie"):
            client = FakeKarakeep(question=text)
            with tempfile.TemporaryDirectory() as root:
                result = native_questions.run_once("demo", Path(root), client, answer)
            self.assertEqual(result["ignored"], 1)
            self.assertEqual(client.posts, 0)

    def test_profiles_are_isolated(self):
        personal, demo = FakeKarakeep(), FakeKarakeep()
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            native_questions.run_once("personal", root / "personal", personal, answer)
            native_questions.run_once("demo", root / "demo", demo, answer)
        self.assertEqual((personal.posts, demo.posts), (1, 1))

    def test_api_text_bookmark_is_not_an_opt_in_native_question(self):
        client = FakeKarakeep()
        client.records["q1"]["source"] = "api"
        with tempfile.TemporaryDirectory() as root:
            result = native_questions.run_once("personal", Path(root), client, answer)
        self.assertEqual(result["ignored"], 1)
        self.assertEqual(client.posts, 0)

    def test_refusal_does_not_recommend_evidence_repositories(self):
        result = native_questions.render_reply(
            "问 Magpie：这个项目安全吗？",
            {
                "answer": "资料不足，无法确定。",
                "sources": [
                    {
                        "title": "sqlite",
                        "url": "https://github.com/sqlite/sqlite",
                        "excerpt": "证据",
                    }
                ],
            },
        )
        self.assertNotIn("推荐仓库", result)
        self.assertNotIn("github.com/sqlite/sqlite", result)


if __name__ == "__main__":
    unittest.main()
