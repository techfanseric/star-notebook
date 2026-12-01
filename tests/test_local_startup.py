import tempfile
import unittest
from http.client import RemoteDisconnected
from pathlib import Path
from unittest.mock import patch

from notebook_app import local


class InstanceStartup(unittest.TestCase):
    def test_init_recovers_when_web_accepts_socket_before_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            attempts = []

            def starting_server(method, path, body=None):
                if path == "/api/health":
                    attempts.append(path)
                    if len(attempts) == 1:
                        raise RemoteDisconnected("startup")
                if path == "/api/trpc/apiKeys.exchange":
                    return {"result": {"data": {"json": {"key": "fixture-only"}}}}
                return {}

            with (
                patch.object(local, "DATA", Path(directory)),
                patch.object(local, "http", starting_server),
                patch.object(local.time, "sleep"),
            ):
                local.bootstrap("sample")
            self.assertEqual(len(attempts), 2)
            self.assertEqual(
                (Path(directory) / "sample/keys.json").stat().st_mode & 0o777, 0o600
            )
