"""Unit test pesan alert service."""

import unittest

from btc_updown.alert import message


class TestAlert(unittest.TestCase):
    def test_message_contains_unit(self):
        text = message("btc-updown-live.service")
        self.assertIn("btc-updown-live.service", text)
        self.assertIn("systemctl status", text)


if __name__ == "__main__":
    unittest.main()
