import json
import unittest
from unittest.mock import patch

from notebook_app import magpie


class MagpieTests(unittest.TestCase):
    def setUp(self):
        self.model = "auto/example"
        self.row = {
            "title": "SQLite",
            "url": "https://sqlite.org/backup.html",
            "excerpt": "VACUUM INTO. ",
        }
        self.remote = self.enterContext(patch.object(magpie, "_request"))
        self.search = self.enterContext(patch.object(magpie.guide_actions, "search"))
        self.digest = self.enterContext(
            patch.object(magpie.guide_actions, "recent_digest")
        )
        self.search.return_value = {"items": [self.row] * 6}
        self.digest.return_value = {"items": [self.row]}

    def provide(self, content="可以用 VACUUM INTO。[1]"):
        self.remote.side_effect = [
            {"name": "magpie"},
            {"data": [{"id": self.model, "display_name": "演示模型"}]},
            {
                "choices": [
                    {"message": {"content": content, "reasoning_content": "不可展示"}}
                ]
            },
        ]

    def test_answer_uses_only_bounded_selected_library_evidence(self):
        self.provide()
        result = magpie.answer("demo", "search", " 如何备份？ ", self.model)
        self.search.assert_called_once_with("demo", "如何备份？")
        self.digest.assert_not_called()
        self.assertEqual(
            result,
            {
                "answer": "可以用 VACUUM INTO。[1]",
                "model": self.model,
                "sources": [self.row] * 4,
            },
        )
        path, request = self.remote.call_args.args
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(request["model"], self.model)
        self.assertFalse(request["stream"])
        content = json.loads(request["messages"][1]["content"])
        self.assertEqual(content["question"], "如何备份？")
        self.assertEqual([row["id"] for row in content["sources"]], [1, 2, 3, 4])
        self.assertNotIn("https://", json.dumps(content))
        self.assertEqual(self.remote.call_count, 3)

    def test_digest_follows_catalog_default_and_keeps_final_text_only(self):
        self.provide(
            [
                {"type": "reasoning", "text": "private"},
                {"type": "text", "text": "<think>inner</think>更新了。[1]"},
            ]
        )
        result = magpie.answer("personal", "digest", None, "")
        self.digest.assert_called_once_with("personal")
        self.search.assert_not_called()
        self.assertEqual(result["answer"], "更新了。[1]")
        self.assertEqual(result["model"], self.model)

    def test_no_sources_skip_even_gateway_discovery(self):
        self.digest.return_value = {"items": []}
        result = magpie.answer("demo", "digest", "", None)
        self.assertEqual((result["sources"], result["model"]), ([], ""))
        self.remote.assert_not_called()

    def test_no_generation_for_invalid_input_identity_or_model(self):
        for args in (
            ("demo", "search", " ", self.model),
            ("company", "digest", None, None),
            ("demo", "digest", "x" * 501, self.model),
            ("demo", "unknown", "ask", None),
            ("demo", "search", "x", ["invalid"]),
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                magpie.answer(*args)
        self.remote.assert_not_called()
        self.remote.return_value = {"name": "other"}
        with self.assertRaisesRegex(RuntimeError, "不是 Magpie"):
            magpie.answer("personal", "search", "test", self.model)
        self.remote.assert_called_once_with("/api/hello")
        self.remote.reset_mock()
        self.provide()
        with self.assertRaisesRegex(ValueError, "重新选择"):
            magpie.answer("demo", "search", "test", "removed")
        self.assertEqual(self.remote.call_count, 2)

    def test_empty_response_surfaces_error_without_paid_retry(self):
        self.provide("<think>no final answer")
        with self.assertRaisesRegex(RuntimeError, "回答正文"):
            magpie.answer("demo", "search", "test", self.model)
        self.assertEqual(self.remote.call_count, 3)

    def test_count_describes_verified_subset_and_preserves_source_binding(self):
        payload = {
            "summary": "全库共三项",
            "projects": [{"id": 2, "reason": "支持语音转写。"}],
        }
        sources = [self.row, dict(self.row, title="ASR")]
        result = magpie._project_result(
            json.dumps(payload), sources, self.model, "有几个 AI 项目？"
        )
        self.assertEqual(result["projects"][0]["title"], "ASR")
        self.assertIn("1 个相关项目", result["summary"])
        self.assertIn("全库总数尚未统计", result["summary"])
        payload["projects"][0]["id"] = 3
        with self.assertRaises(RuntimeError):
            magpie._project_result(
                json.dumps(payload), sources, self.model, "哪个工具？"
            )

    def test_catalog_tolerates_empty_list(self):
        self.remote.side_effect = [{"name": "magpie"}, {"data": []}]
        self.assertEqual(magpie.catalog(), {"models": [], "default": ""})

    def test_personal_star_search_expands_question_and_caps_public_evidence(self):
        rows = [
            {
                "title": f"org/repo-{index}",
                "url": f"https://github.com/org/repo-{index}",
                "excerpt": "public repository description",
            }
            for index in range(8)
        ]
        with (
            patch.object(magpie.repo_search, "has_repositories", return_value=True),
            patch.object(magpie.repo_search, "search", return_value=rows),
        ):
            self.remote.side_effect = [
                {"name": "magpie"},
                {"data": [{"id": self.model, "display_name": "演示模型"}]},
                {
                    "choices": [
                        {"message": {"content": '{"terms":["speech recognition"]}'}}
                    ]
                },
                {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "summary": "本次找到一项。",
                                        "projects": [
                                            {
                                                "id": 2,
                                                "reason": "根据收藏资料可定位录音中的词。",
                                            }
                                        ],
                                    }
                                )
                            }
                        }
                    ]
                },
            ]
            result = magpie.answer(
                "personal", "search", "哪个工具能转录录音？", self.model
            )
        self.assertEqual([p["url"] for p in result["projects"]], [rows[1]["url"]])
        self.assertIn("定位录音", result["answer"])
        expansion = self.remote.call_args_list[2].args[1]
        self.assertEqual(expansion["messages"][1]["content"], "哪个工具能转录录音？")
        final = self.remote.call_args_list[3].args[1]
        evidence = json.loads(final["messages"][1]["content"])["sources"]
        self.assertEqual(len(evidence), 3)
        self.assertNotIn("repo-4", json.dumps(final))


class GatewayTransportTests(unittest.TestCase):
    def test_application_id_and_no_redirect(self):
        with (
            patch.dict("os.environ", {"NOTEBOOK_MAGPIE_URL": "http://127.0.0.1:1111"}),
            patch.object(magpie.http.client, "HTTPConnection") as client,
        ):
            connection = client.return_value
            connection.getresponse.return_value.status = 307
            with self.assertRaisesRegex(RuntimeError, "307"):
                magpie._request("/v1/chat/completions", {"model": "example"})
            headers = connection.request.call_args.kwargs["headers"]
            self.assertEqual(headers["Authorization"], "Bearer magpie-star-notebook")
            connection.close.assert_called_once()
            connection.request.assert_called_once()

    def test_timeout_translated_and_connection_closed(self):
        with (
            patch.dict("os.environ", {"NOTEBOOK_MAGPIE_URL": "http://127.0.0.1:1111"}),
            patch.object(magpie.http.client, "HTTPConnection") as client,
        ):
            connection = client.return_value
            connection.getresponse.side_effect = TimeoutError()
            with self.assertRaisesRegex(RuntimeError, "超时"):
                magpie._request("/v1/models")
            connection.close.assert_called_once()
