"""Unit test retry/backoff HTTP (tanpa network)."""

import unittest
import urllib.error
from unittest import mock

from btc_updown.feeds import http as http_mod


class _Resp:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return b'{"ok": true}'


class TestRetry(unittest.TestCase):
    def test_retries_transient_error_then_succeeds(self):
        calls = {"n": 0}

        def fake_urlopen(req, timeout=20):
            calls["n"] += 1
            if calls["n"] < 3:
                raise urllib.error.URLError("connection reset")
            return _Resp()

        with mock.patch.object(http_mod.urllib.request, "urlopen", fake_urlopen), \
             mock.patch.object(http_mod.time, "sleep", lambda _s: None):
            self.assertEqual(http_mod.get_json("https://example.com/x"), {"ok": True})
        self.assertEqual(calls["n"], 3)

    def test_gives_up_after_retries(self):
        calls = {"n": 0}

        def always_fail(req, timeout=20):
            calls["n"] += 1
            raise urllib.error.URLError("connection reset")

        with mock.patch.object(http_mod.urllib.request, "urlopen", always_fail), \
             mock.patch.object(http_mod.time, "sleep", lambda _s: None):
            with self.assertRaises(urllib.error.URLError):
                http_mod.get_json("https://example.com/x", retries=2)
        self.assertEqual(calls["n"], 3)

    def test_retries_429_with_retry_after(self):
        calls = {"n": 0}

        def fake_urlopen(req, timeout=20):
            calls["n"] += 1
            if calls["n"] == 1:
                raise urllib.error.HTTPError(
                    req.full_url, 429, "rate limited", {"Retry-After": "2"}, None
                )
            return _Resp()

        slept = []
        with mock.patch.object(http_mod.urllib.request, "urlopen", fake_urlopen), \
             mock.patch.object(http_mod.time, "sleep", slept.append):
            self.assertEqual(http_mod.get_json("https://example.com/x"), {"ok": True})
        self.assertIn(2.0, slept)


if __name__ == "__main__":
    unittest.main()
