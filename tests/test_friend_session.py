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


class FriendBookmarkTests(unittest.TestCase):
    def setUp(self):
        with patch.dict("os.environ", {"FRIEND_ORIGIN": "https://example.test"}):
            from notebook_app import friend_gateway

        self.gateway = friend_gateway

    def test_flag_updates_preserve_native_payload_and_support_both_formats(self):
        entry = {
            "json": {"bookmarkId": "demo-id", "archived": False, "favourited": True}
        }
        for batch, payload in ((False, entry), (True, {"0": entry})):
            with self.subTest(batch=batch):
                raw = self.gateway.bookmark_update(json.dumps(payload), batch=batch)
                self.assertEqual(json.loads(raw), payload)

    def test_rejects_other_fields_and_batches_before_forwarding(self):
        for flags in ({}, {"archived": 1}, {"archived": True, "title": "overwrite"}):
            payload = {"json": {"bookmarkId": "demo-id", **flags}}
            self.assertIsNone(
                self.gateway.bookmark_update(json.dumps(payload), batch=False)
            )
        entry = {"json": {"bookmarkId": "demo-id", "archived": True}}
        self.assertIsNone(
            self.gateway.bookmark_update(
                json.dumps({"0": entry, "1": entry}), batch=True
            )
        )

    def test_visitor_can_open_archive_but_cannot_invoke_other_mutations(self):
        self.assertTrue(self.gateway.allowed("/dashboard/archive"))
        self.assertTrue(self.gateway.allowed("/dashboard/favourites"))
        self.assertFalse(self.gateway.allowed("/api/trpc/bookmarks.deleteBookmark"))
        self.assertFalse(
            self.gateway.allowed("/api/trpc/tags.list,bookmarks.deleteBookmark")
        )

    def test_optimizer_allows_the_native_placeholder_only(self):
        self.assertTrue(
            self.gateway.allowed("/_next/image", "url=%2Fblur.avif&w=640&q=75")
        )
        self.assertFalse(
            self.gateway.allowed(
                "/_next/image", "url=https%3A%2F%2Fexample.test%2Fcover.png"
            )
        )
        self.assertFalse(
            self.gateway.allowed(
                "/_next/image", "url=%2Fblur.avif&url=%2Fapi%2Fauth%2Fget-session"
            )
        )
