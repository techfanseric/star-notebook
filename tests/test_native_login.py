import http.client
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from notebook_app import guide, native_login


class NativeLoginTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        folder = Path(directory.name)
        self.key = "k" * 43
        (folder / "guide.key").write_text(self.key, encoding="ascii")
        personal = folder / "personal"
        personal.mkdir()
        (personal / "login.json").write_text(
            json.dumps({"email": "person@example.test", "password": "server-only"}),
            encoding="utf-8",
        )
        data = patch.object(guide.local, "DATA", folder)
        data.start()
        self.addCleanup(data.stop)
        self.environment = patch.dict(
            os.environ,
            {
                "NOTEBOOK_PUBLIC_URL": "http://127.0.0.1:13871",
                "NOTEBOOK_INTERNAL_URL": "http://web:3000",
            },
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.server = guide.GuideServer(("127.0.0.1", 0), 13872)
        self.addCleanup(self.server.server_close)
        threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        ).start()
        self.addCleanup(self.server.shutdown)

    def request(self, path, host="127.0.0.1:13872"):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        try:
            conn.request("GET", path, headers={"Host": host})
            reply = conn.getresponse()
            return reply.status, dict(reply.getheaders()), reply.read()
        finally:
            conn.close()

    def test_ticket_is_short_lived_and_single_use(self):
        ticket = self.server.native_tickets.issue(self.key)
        cookie = "better-auth.session_token=server-cookie; Path=/; HttpOnly; SameSite=Lax"
        with patch.object(guide.native_login, "sign_in", return_value=[cookie]) as sign_in:
            status, headers, body = self.request("/native-login?ticket=" + ticket)
            self.assertEqual(status, 303)
            self.assertEqual(headers["Location"], "http://127.0.0.1:13871/dashboard/search?mode=hybrid")
            self.assertEqual(headers["Set-Cookie"], cookie)
            self.assertEqual(body, b"")

            status, headers, body = self.request("/native-login?ticket=" + ticket)
            self.assertEqual(status, 303)
            self.assertEqual(headers["Location"], "http://127.0.0.1:13871/signin")
            self.assertNotIn("Set-Cookie", headers)
            self.assertEqual(body, b"")
            sign_in.assert_called_once_with()

    def test_invalid_ticket_does_not_attempt_sign_in(self):
        with patch.object(guide.native_login, "sign_in") as sign_in:
            status, headers, body = self.request("/native-login?ticket=guess")
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], "http://127.0.0.1:13871/signin")
        self.assertEqual(body, b"")
        sign_in.assert_not_called()

    def test_legacy_personal_url_redirects_to_native_dashboard(self):
        status, headers, body = self.request("/?personal=1")
        self.assertEqual(status, 303)
        self.assertEqual(
            headers["Location"], "http://127.0.0.1:13871/dashboard/search?mode=hybrid"
        )
        self.assertEqual(body, b"")

    def test_sign_in_reads_credentials_server_side_and_returns_cookie_headers(self):
        class Reply:
            status = 200

            def getheaders(self):
                return [
                    ("Set-Cookie", "better-auth.session_token=hidden; HttpOnly"),
                    ("Content-Type", "application/json"),
                ]

            def read(self):
                return b'{"redirect":false}'

        class Connection:
            def __init__(self):
                self.request_args = None

            def request(self, *args):
                self.request_args = args

            def getresponse(self):
                return Reply()

            def close(self):
                pass

        connection = Connection()
        with patch.object(native_login.http.client, "HTTPConnection", return_value=connection):
            cookies = native_login.sign_in(
                credentials_path=Path(native_login.local.DATA) / "personal/login.json",
                internal_url="http://web:3000",
                public_origin="http://127.0.0.1:13871",
            )
        self.assertEqual(cookies, ["better-auth.session_token=hidden; HttpOnly"])
        request_body = json.loads(connection.request_args[2])
        self.assertEqual(request_body["email"], "person@example.test")
        self.assertEqual(request_body["password"], "server-only")
        self.assertTrue(request_body["rememberMe"])


if __name__ == "__main__":
    unittest.main()
