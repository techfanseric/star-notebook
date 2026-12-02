import json
import unittest
from datetime import datetime
from unittest.mock import Mock, patch


class FriendSessionTests(unittest.TestCase):
    def test_visitor_can_parse_expiry_without_receiving_login_token(self):
        with patch.dict("os.environ", {"FRIEND_ORIGIN": "https://example.test"}):
            from notebook_app.friend_gateway import FriendHandler
        handler = Mock(command="GET", path="/api/auth/get-session")
        expiry = "2026-12-30T12:00:00.000Z"
        for session in ({"expiresAt": expiry, "token": "private"}, {}):
            response = {"user": {"id": "demo"}, "session": session}
            handler._forward.return_value = (200, "OK", [], json.dumps(response))
            FriendHandler.handle_request(handler)
            payload = json.loads(handler._send.call_args.args[-1])
            if session:
                self.assertEqual(payload["session"], {"expiresAt": expiry})
                self.assertIsNotNone(
                    datetime.fromisoformat(payload["session"]["expiresAt"]).tzinfo
                )
            else:
                self.assertIsNone(payload)
