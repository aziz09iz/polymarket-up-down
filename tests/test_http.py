"""Unit test retry/backoff HTTP (tanpa network)."""

import unittest
from unittest import mock

import httpx

from btc_updown.feeds import http as http_mod


class _Resp:
    def __init__(self, status=200, text='{"ok": true}', headers=None):
        self.status_code = status
        self.text = text
        self.headers = headers or {}


class _Client:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def request(self, method, url, **kwargs):
        self.calls += 1
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(item, Exception):
            raise item
        return item


class TestRetry(unittest.TestCase):
    def _run(self, client, fn, **kwargs):
        with mock.patch.object(http_mod, "_client", lambda: client), \
             mock.patch.object(http_mod.time, "sleep", lambda _s: None):
            return fn("https://example.com/x", **kwargs)

    def test_retries_transient_error_then_succeeds(self):
        client = _Client([httpx.ConnectError("reset"), httpx.ConnectError("reset"), _Resp()])
        self.assertEqual(self._run(client, http_mod.get_json), {"ok": True})
        self.assertEqual(client.calls, 3)

    def test_gives_up_after_retries(self):
        client = _Client([httpx.ConnectError("reset")])
        with self.assertRaises(httpx.HTTPError):
            self._run(client, http_mod.get_json, retries=2)
        self.assertEqual(client.calls, 3)

    def test_retries_429_with_retry_after(self):
        client = _Client([_Resp(status=429, headers={"Retry-After": "2"}), _Resp()])
        slept = []
        with mock.patch.object(http_mod, "_client", lambda: client), \
             mock.patch.object(http_mod.time, "sleep", slept.append):
            self.assertEqual(http_mod.get_json("https://example.com/x"), {"ok": True})
        self.assertIn(2.0, slept)

    def test_http_error_carries_status(self):
        client = _Client([_Resp(status=404, text="not found")])
        with self.assertRaises(http_mod.HttpError) as ctx:
            self._run(client, http_mod.get_json, retries=0)
        self.assertEqual(ctx.exception.status, 404)

    def test_post_multipart_sends_files_and_fields(self):
        class PostClient(_Client):
            def post(self, url, data=None, files=None, timeout=None):
                self.calls += 1
                self.last = (url, data, files)
                return _Resp()

        client = PostClient([_Resp()])
        with mock.patch.object(http_mod, "_client", lambda: client):
            result = http_mod.post_multipart(
                "https://telegram/sendDocument",
                {"chat_id": "42"},
                {"document": ("report.md", b"# hi", "text/markdown")},
            )
        self.assertEqual(result, {"ok": True})
        url, data, files = client.last
        self.assertEqual(url, "https://telegram/sendDocument")
        self.assertEqual(data, {"chat_id": "42"})
        self.assertEqual(files["document"][0], "report.md")
        self.assertEqual(files["document"][1], b"# hi")

    def test_post_multipart_retries_transient_error(self):
        class PostClient(_Client):
            def post(self, url, data=None, files=None, timeout=None):
                self.calls += 1
                item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
                if isinstance(item, Exception):
                    raise item
                return item

        client = PostClient([httpx.ConnectError("reset"), _Resp()])
        with mock.patch.object(http_mod, "_client", lambda: client), \
             mock.patch.object(http_mod.time, "sleep", lambda _s: None):
            result = http_mod.post_multipart(
                "https://telegram/sendDocument", {"chat_id": "42"}, {}, retries=1
            )
        self.assertEqual(result, {"ok": True})
        self.assertEqual(client.calls, 2)


if __name__ == "__main__":
    unittest.main()
