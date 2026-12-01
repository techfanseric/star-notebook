import http.client
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from notebook_app import guide


class GuideHTTPTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        folder = Path(directory.name)
        self.key = "k" * 43
        self.ticket = guide.sign(self.key, "launch", int(time.time()) + 120)
        (folder / "guide.key").write_text(self.key)
        data = patch.object(guide.local, "DATA", folder)
        data.start()
        self.addCleanup(data.stop)
        personal = folder / "personal"
        personal.mkdir()
        (personal / "keys.json").write_text("{}")
        self.server = guide.GuideServer(("127.0.0.1", 0), 13872)
        self.addCleanup(self.server.server_close)
        threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        ).start()
        self.addCleanup(self.server.shutdown)
        self.host = "127.0.0.1:13872"

    def request(self, path, body=None, token=None, **headers):
        headers.setdefault("Host", self.host)
        if token:
            headers["Authorization"] = "Bearer " + token
        if body is not None:
            headers.setdefault("Origin", "http://" + self.host)
            headers["Content-Type"] = "application/json"
            body = json.dumps(body)
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        try:
            conn.request(
                "GET" if body is None else "POST", path, body=body, headers=headers
            )
            reply = conn.getresponse()
            data = reply.read()
            return reply.status, json.loads(
                data
            ) if reply.headers.get_content_type() == "application/json" else data
        finally:
            conn.close()

    def test_public_can_search_demo_but_cannot_read_or_change_personal(self):
        self.assertEqual(self.request("/")[0], 303)
        self.assertEqual(self.request("/?demo=1")[0], 200)
        self.assertEqual(self.request("/assist")[0], 200)
        self.assertFalse(self.request("/api/state")[1]["personal"])
        with patch.object(
            guide.actions, "search", return_value={"items": []}
        ) as search:
            self.assertEqual(
                self.request("/api/search", {"scope": "demo", "query": "备份"}),
                (200, {"items": []}),
            )
            self.assertEqual(
                self.request("/api/search", {"scope": "personal", "query": "备份"})[0],
                403,
            )
            search.assert_called_once_with("demo", "备份")
        for path in ("digest", "clip", "sync", "watch"):
            self.assertEqual(
                self.request(f"/api/{path}", {"scope": "personal"})[0], 403
            )
        self.assertEqual(
            self.request("/api/search", {"scope": "company-demo", "query": "x"})[0], 400
        )

    def test_magpie_uses_the_authorized_library_and_requires_an_explicit_post(self):
        sample = {"kind": "search", "query": "备份", "model": "example/model"}
        with (
            patch.object(
                guide.magpie, "answer", return_value={"answer": "示例"}
            ) as answer,
            patch.object(guide.magpie, "catalog", return_value={"models": []}),
        ):
            self.assertEqual(self.request("/api/magpie/models"), (200, {"models": []}))
            url = "/api/magpie/answer"
            self.assertEqual(self.request(url)[0], 404)
            self.assertEqual(self.request(url, dict(sample, scope="personal"))[0], 403)
            self.assertEqual(
                self.request(url, dict(sample, scope="company-demo"))[0], 400
            )
            self.assertEqual(
                self.request(url, dict(sample, scope="demo"), Origin="http://other")[0],
                403,
            )
            answer.assert_not_called()
            self.assertEqual(self.request(url, dict(sample, scope="demo"))[0], 200)
            answer.assert_called_once_with("demo", "search", "备份", "example/model")
            _, session = self.request("/api/unlock", {"key": self.ticket})
            self.assertEqual(
                self.request(url, dict(sample, scope="personal"), session["session"])[
                    0
                ],
                200,
            )
            answer.assert_called_with("personal", "search", "备份", "example/model")

    def test_personal_session_is_limited_by_key_host_origin_and_expiry(self):
        self.assertEqual(self.request("/api/state", Host="wrong.local:13872")[0], 403)
        self.assertEqual(
            self.request(
                "/api/unlock", {"key": self.ticket}, Origin="http://another.site"
            )[0],
            403,
        )
        self.assertEqual(self.request("/api/unlock", {"key": "猜测"})[0], 403)
        _, reply = self.request("/api/unlock", {"key": self.ticket})
        token = reply["session"]
        self.assertEqual(self.request("/api/unlock", {"key": token})[0], 403)
        self.assertEqual(self.request("/api/unlock", {"key": self.key})[0], 403)
        self.assertFalse(self.request("/api/state", token=self.ticket)[1]["personal"])
        self.assertNotIn(self.key, token)
        self.assertTrue(self.request("/api/state", token=token)[1]["personal"])
        with patch.object(guide.actions, "clip", return_value={}) as clip:
            self.assertEqual(
                self.request("/api/clip", {"url": "https://example.org"}, token),
                (200, {}),
            )
            clip.assert_called_once_with("https://example.org")
        expired = guide.sign(self.key, "session", int(time.time()) - 1)
        self.assertFalse(self.request("/api/state", token=expired)[1]["personal"])

    def test_sync_job_survives_page_reload_and_concurrent_requests(self):
        gate = threading.Event()

        def run(account):
            gate.wait(2)
            return {"account": account, "count": 7}

        _, reply = self.request("/api/unlock", {"key": self.ticket})
        token = reply["session"]
        with patch.object(guide.actions, "sync", side_effect=run) as sync:
            try:
                code, started = self.request("/api/sync", {"username": "Alice"}, token)
                self.assertEqual((code, started["job"]["status"]), (202, "running"))
                self.assertEqual(
                    self.request("/api/sync", {"username": "alice"}, token)[1], started
                )
                self.assertEqual(
                    self.request("/api/sync", {"username": "another"}, token)[0], 409
                )
                self.assertIsNone(self.request("/api/state")[1]["job"])
                self.assertEqual(
                    self.request("/api/state", token=token)[1]["job"], started["job"]
                )
            finally:
                gate.set()
            until = time.monotonic() + 3
            while time.monotonic() < until:
                job = self.request("/api/state", token=token)[1]["job"]
                if job["status"] == "done":
                    break
            self.assertEqual(job, {"status": "done", "account": "alice", "count": 7})
            sync.assert_called_once_with("alice")


if __name__ == "__main__":
    unittest.main()
