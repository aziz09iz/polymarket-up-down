"""Unit test queue command Telegram (tanpa network)."""

import json
import unittest

from btc_updown.notify.telegram import Telegram, _chunks


class TestTelegramQueue(unittest.TestCase):
    def test_poll_drains_queue(self):
        tg = Telegram("token")
        tg._queue.put(("1", "/status"))
        tg._queue.put(("2", "/help"))
        self.assertEqual(tg.poll(), [("1", "/status"), ("2", "/help")])
        self.assertEqual(tg.poll(), [])

    def test_set_commands_payload(self):
        tg = Telegram("token")
        calls = []

        def fake_call(method, payload, timeout=30):
            calls.append((method, payload))
            return {}

        tg._call = fake_call
        self.assertTrue(tg.set_commands([("help", "daftar"), ("/status", "status")]))
        self.assertEqual(calls[0][0], "setMyCommands")
        self.assertEqual(
            json.loads(calls[0][1]["commands"]),
            [
                {"command": "help", "description": "daftar"},
                {"command": "status", "description": "status"},
            ],
        )

    def test_send_without_token_is_noop(self):
        self.assertFalse(Telegram("").send("hi"))

    def test_drain_advances_offset(self):
        tg = Telegram("token")
        calls = []

        def fake_call(method, payload, timeout=30):
            calls.append((method, payload))
            if payload.get("offset") == -1:
                return {"result": [{"update_id": 41}, {"update_id": 42}]}
            return {"result": []}

        tg._call = fake_call
        self.assertEqual(tg.drain(), 43)
        self.assertEqual(calls[-1], ("getUpdates", {"offset": 43, "timeout": 0}))


class TestInlineUI(unittest.TestCase):
    def test_poll_callbacks_drains_queue(self):
        tg = Telegram("token")
        tg._callbacks.put(("1", "v:status", 10, "cb1"))
        self.assertEqual(tg.poll_callbacks(), [("1", "v:status", 10, "cb1")])
        self.assertEqual(tg.poll_callbacks(), [])

    def test_send_with_inline_keyboard(self):
        tg = Telegram("token")
        tg.chat_id = "42"
        calls = []
        tg._call = lambda method, payload, timeout=30: calls.append((method, payload)) or {"ok": True}
        markup = {"inline_keyboard": [[{"text": "Status", "callback_data": "v:status"}]]}
        self.assertTrue(tg.send("halo", reply_markup=markup))
        self.assertEqual(calls[0][0], "sendMessage")
        self.assertEqual(json.loads(calls[0][1]["reply_markup"]), markup)

    def test_edit_message_and_answer_callback(self):
        tg = Telegram("token")
        tg.chat_id = "42"
        calls = []
        tg._call = lambda method, payload, timeout=30: calls.append((method, payload)) or {"ok": True}
        markup = {"inline_keyboard": [[{"text": "Ya", "callback_data": "a:do_pause"}]]}
        self.assertTrue(tg.edit("baru", 99, reply_markup=markup))
        self.assertEqual(calls[-1][0], "editMessageText")
        self.assertEqual(calls[-1][1]["message_id"], 99)
        self.assertEqual(json.loads(calls[-1][1]["reply_markup"]), markup)
        self.assertTrue(tg.answer_callback("cb1", "ok"))
        self.assertEqual(calls[-1][0], "answerCallbackQuery")
        self.assertEqual(calls[-1][1]["callback_query_id"], "cb1")

    def test_listen_routes_callback_query(self):
        tg = Telegram("token")

        def fake_call(method, payload, timeout=30):
            tg._listener_stop.set()
            return {
                "result": [
                    {
                        "update_id": 5,
                        "callback_query": {
                            "id": "cb",
                            "data": "v:status",
                            "message": {"chat": {"id": 7}, "message_id": 9},
                        },
                    }
                ]
            }

        tg._call = fake_call
        tg._listen(0)
        self.assertEqual(tg.poll_callbacks(), [("7", "v:status", 9, "cb")])

    def test_edit_not_modified_is_success(self):
        tg = Telegram("token")
        tg.chat_id = "42"
        tg._call = lambda method, payload, timeout=30: {
            "ok": False,
            "description": "Bad Request: message is not modified",
        }
        self.assertTrue(tg.edit("sama", 1))

    def test_send_document_uses_multipart_payload(self):
        from unittest import mock

        tg = Telegram("token")
        tg.chat_id = "42"
        calls = []

        def fake_multipart(url, fields, files, timeout=60):
            calls.append((url, fields, files))
            return {"ok": True}

        with mock.patch(
            "btc_updown.notify.telegram.post_multipart", side_effect=fake_multipart
        ):
            self.assertTrue(tg.send_document("report.md", "# halo", caption="📄 Laporan"))
        url, fields, files = calls[0]
        self.assertTrue(url.endswith("/sendDocument"))
        self.assertEqual(fields["chat_id"], "42")
        self.assertEqual(fields["caption"], "📄 Laporan")
        self.assertEqual(fields["parse_mode"], "HTML")
        filename, content, content_type = files["document"]
        self.assertEqual(filename, "report.md")
        self.assertEqual(content, b"# halo")
        self.assertEqual(content_type, "text/markdown")

    def test_send_document_without_token_is_noop(self):
        self.assertFalse(Telegram("").send_document("report.md", "# halo"))


class TestChunks(unittest.TestCase):
    def test_short_message_is_one_chunk(self):
        self.assertEqual(list(_chunks("a\nb", 100)), ["a\nb"])

    def test_long_message_splits_on_line_boundaries(self):
        text = "\n".join(f"line {i} " + "x" * 30 for i in range(100))
        chunks = list(_chunks(text, 200))
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c) <= 200 for c in chunks))
        self.assertEqual("\n".join(chunks), text)

    def test_single_huge_line_is_hard_split(self):
        text = "x" * 450
        chunks = list(_chunks(text, 200))
        self.assertEqual([len(c) for c in chunks], [200, 200, 50])
        self.assertEqual("".join(chunks), text)


if __name__ == "__main__":
    unittest.main()
