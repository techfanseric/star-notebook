import json
import unittest
from urllib.parse import quote

from notebook_app.native_gateway import (
    AnswerCache,
    add_answer,
    augment_response,
    is_natural_language,
    search_query,
    virtual_bookmark,
)


class NativeGatewayTests(unittest.TestCase):
    def test_search_query_accepts_batched_and_single_trpc_inputs(self):
        value = {"text": "哪个项目可以自动生成 Git 提交说明？", "searchMode": "hybrid"}
        for payload in ({"0": {"json": value}}, {"json": value}):
            path = "/api/trpc/bookmarks.searchBookmarks?input=" + quote(
                json.dumps(payload, ensure_ascii=False)
            )
            self.assertEqual(search_query(path), value["text"])

    def test_natural_language_skips_short_repo_names(self):
        self.assertFalse(is_natural_language("WhisperX"))
        self.assertTrue(is_natural_language("哪个项目可以自动生成 Git 提交说明？"))

    def test_answer_is_prepended_without_persisting(self):
        payload = [{"result": {"data": {"json": {"bookmarks": [
            {"id": "noise", "title": "generic", "content": {"type": "link", "url": "https://example.com"}},
            {"id": "direct", "title": "Nutlope/aicommits", "content": {"type": "link", "url": "https://github.com/Nutlope/aicommits"}},
        ], "nextCursor": None}}}}]
        answer = {
            "question": "哪个项目可以自动生成 Git 提交说明？",
            "answer": "Nutlope/aicommits 可以生成提交说明。",
            "sources": [{"title": "Nutlope/aicommits", "url": "https://github.com/Nutlope/aicommits"}],
        }
        updated = add_answer(payload, answer["question"], answer)
        bookmark = updated[0]["result"]["data"]["json"]["bookmarks"][0]
        self.assertTrue(bookmark["id"].startswith("star-notebook-ai-"))
        self.assertIn("Nutlope/aicommits", bookmark["content"]["text"])
        self.assertEqual([b["id"] for b in updated[0]["result"]["data"]["json"]["bookmarks"]], [bookmark["id"], "direct"])

    def test_cache_can_resolve_ephemeral_bookmark(self):
        cache = AnswerCache(ttl=60)
        question = "哪个项目能做语音转写？"
        answer = {"question": question, "answer": "WhisperX", "sources": []}
        cache.get_or_create(question, lambda: answer)
        bookmark = virtual_bookmark(question, answer)
        self.assertEqual(cache.bookmark(bookmark["id"])["content"], bookmark["content"])


if __name__ == "__main__":
    unittest.main()
