import http.client
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from notebook_app.native_gateway import GatewayHandler


class NativeGatewayTests(unittest.TestCase):
    def setUp(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), GatewayHandler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.conn = http.client.HTTPConnection(*server.server_address, timeout=3)
        self.addCleanup(self.conn.close)
        self.scope = self.enterContext(
            patch.object(GatewayHandler, "_session_scope", return_value="personal")
        )
        self.answer = self.enterContext(
            patch("notebook_app.native_gateway.magpie.answer")
        )

    def submit(self, query="哪个仓库？", origin=None):
        self.conn.request(
            "POST",
            "/_notebook/answer",
            json.dumps({"query": query}),
            {
                "Origin": origin or f"http://{self.conn.host}:{self.conn.port}",
            },
        )
        return self.conn.getresponse()

    def test_progress_arrives_before_model_returns(self):
        finish = threading.Event()
        self.addCleanup(finish.set)

        def generate(scope, kind, query, model, *, progress):
            progress("检索收藏库")
            finish.wait(5)
            return {"answer": "示例", "sources": [], "model": "example"}

        self.answer.side_effect = generate
        response = self.submit()
        self.assertEqual(json.loads(response.readline()), {"step": "检索收藏库"})
        finish.set()
        self.assertEqual(json.loads(response.readline())["result"]["answer"], "示例")

    def test_model_error_is_a_terminal_event(self):
        self.answer.side_effect = RuntimeError("Magpie 未连接")
        self.assertEqual(json.loads(self.submit().read()), {"error": "Magpie 未连接"})

    def test_anonymous_or_cross_origin_requests_do_not_generate(self):
        self.scope.return_value = None
        self.assertEqual(self.submit().status, 403)
        self.conn.close()
        self.assertEqual(self.submit(origin="https://example.com").status, 403)
        self.answer.assert_not_called()

    def test_invalid_query_does_not_generate(self):
        self.assertEqual(self.submit(" ").status, 400)
        self.answer.assert_not_called()
