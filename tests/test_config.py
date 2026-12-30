"""Unit test konfigurasi YAML + .env."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from btc_updown.config import Config, load_config, update_strategy_enabled, update_yaml_scalar

SAMPLE = """
paper:
  start_balance: 500
  stake: 7.5
  db_path: data/test.db

# hanya strategi fokus
strategies:
  - name: BB20x2 60c
    mode: breakout
    period: 20
    mult: 2.0
    max_price: 0.60
  - name: RSI5 mom 60c
    mode: rsi-momentum
    period: 5
    max_price: 0.60
    low: 25
    high: 75
    rsi_period: 5

trading:
  entry_cutoff_seconds: 20

notifications:
  level: trades
  skip_alerts: off
  daily_summary: false
  daily_summary_hour: 3
"""


class TestConfigYaml(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "config.yaml"
        self.path.write_text(SAMPLE)

    def tearDown(self):
        self.tmp.cleanup()

    def test_load_fields(self):
        env = Path(self.tmp.name) / "missing.env"
        with mock.patch.dict(os.environ, {}, clear=False):
            cfg = load_config(self.path, env)
        self.assertEqual(cfg.start_balance, 500.0)
        self.assertEqual(cfg.stake, 7.5)
        self.assertEqual(cfg.db_path, "data/test.db")
        self.assertEqual(cfg.entry_cutoff_seconds, 20)
        self.assertEqual(cfg.notify_level, "trades")
        self.assertEqual(cfg.skip_alerts, "off")
        self.assertFalse(cfg.daily_summary)
        self.assertEqual(cfg.daily_summary_hour, 3)
        self.assertEqual(len(cfg.strategy_specs), 2)
        self.assertEqual(cfg.strategy_specs[1].rsi_period, 5)
        self.assertEqual(cfg.strategy_specs[1].low, 25.0)

    def test_secrets_come_from_env_not_yaml(self):
        env = Path(self.tmp.name) / ".env"
        env.write_text("TELEGRAM_BOT_TOKEN=abc\nTELEGRAM_CHAT_ID=123\n")
        with mock.patch.dict(os.environ, {}, clear=True):
            cfg = load_config(self.path, env)
            self.assertEqual(cfg.telegram_bot_token, "abc")
            self.assertEqual(cfg.telegram_chat_id, "123")
        # token tidak hilang dari config.yaml karena tidak pernah ditulis ke sana
        self.assertNotIn("TELEGRAM_BOT_TOKEN", self.path.read_text())

    def test_update_scalar_preserves_comments(self):
        update_yaml_scalar(self.path, "runtime.poll_seconds", 2.5)
        text = self.path.read_text()
        self.assertIn("# hanya strategi fokus", text)
        self.assertIn("poll_seconds: 2.5", text)
        cfg = load_config(self.path, Path(self.tmp.name) / "missing.env")
        self.assertEqual(cfg.poll_seconds, 2.5)

    def test_update_existing_scalar_in_place(self):
        update_yaml_scalar(self.path, "paper.stake", 12.0)
        text = self.path.read_text()
        self.assertEqual(text.count("stake:"), 1)
        self.assertIn("stake: 12.0", text)
        self.assertIn("# hanya strategi fokus", text)

    def test_update_quotes_strings(self):
        update_yaml_scalar(self.path, "notifications.level", "off")
        self.assertIn("level: 'off'", self.path.read_text())
        cfg = load_config(self.path, Path(self.tmp.name) / "missing.env")
        self.assertEqual(cfg.notify_level, "off")

    def test_update_strategy_enabled_inserts_and_updates(self):
        update_strategy_enabled(self.path, "RSI5 mom 60c", False)
        text = self.path.read_text()
        self.assertIn("enabled: false", text)
        self.assertIn("# hanya strategi fokus", text)
        cfg = load_config(self.path, Path(self.tmp.name) / "missing.env")
        by_name = {s.name: s for s in cfg.strategy_specs}
        self.assertFalse(by_name["RSI5 mom 60c"].enabled)
        self.assertTrue(by_name["BB20x2 60c"].enabled)

        update_strategy_enabled(self.path, "RSI5 mom 60c", True)
        self.assertEqual(self.path.read_text().count("enabled: true"), 1)
        cfg = load_config(self.path, Path(self.tmp.name) / "missing.env")
        self.assertTrue({s.name: s for s in cfg.strategy_specs}["RSI5 mom 60c"].enabled)

    def test_update_strategy_enabled_unknown(self):
        with self.assertRaises(ValueError):
            update_strategy_enabled(self.path, "tidak-ada", False)

    def test_explicit_empty_strategies_stays_empty(self):
        path = Path(self.tmp.name) / "empty.yaml"
        path.write_text("strategies: []\n")
        cfg = load_config(path, Path(self.tmp.name) / "missing.env")
        self.assertEqual(cfg.strategy_specs, ())

    def test_missing_file_uses_defaults(self):
        cfg = load_config(Path(self.tmp.name) / "none.yaml", Path(self.tmp.name) / "missing.env")
        self.assertEqual(cfg.stake, 10.0)
        self.assertIsInstance(cfg, Config)

    def test_paper_only_strategy_is_never_live(self):
        from btc_updown.cli import select_specs

        path = Path(self.tmp.name) / "paperonly.yaml"
        path.write_text(
            "strategies:\n"
            "  - name: A\n    enabled: true\n"
            "  - name: B\n    paper_only: true\n    enabled: true\n"
        )
        cfg = load_config(path, Path(self.tmp.name) / "missing.env")
        self.assertEqual([s.name for s in select_specs(cfg, live=True)], ["A"])
        self.assertEqual([s.name for s in select_specs(cfg, live=False)], ["A", "B"])

    def test_candle_pattern_fields(self):
        path = Path(self.tmp.name) / "pattern.yaml"
        path.write_text(
            "strategies:\n"
            "  - name: Hammer Up\n"
            "    mode: candle-pattern\n"
            "    pattern: hammer\n"
            "    max_price: 0.60\n"
            "    paper_only: true\n"
            "  - name: ThreeOutside Rev\n"
            "    mode: candle-pattern\n"
            "    pattern: three_outside_down\n"
            "    reverse: true\n"
        )
        cfg = load_config(path, Path(self.tmp.name) / "missing.env")
        a, b = cfg.strategy_specs
        self.assertEqual((a.mode, a.pattern, a.reverse, a.max_price), ("candle-pattern", "hammer", False, 0.60))
        self.assertEqual((b.pattern, b.reverse), ("three_outside_down", True))

    def test_entry_filters_from_yaml(self):
        path = Path(self.tmp.name) / "filters.yaml"
        path.write_text(
            "strategies:\n"
            "  - name: A\n"
            "trading:\n"
            "  min_entry_price: 0.35\n"
            "  max_entry_price: 0.90\n"
            "  skip_price_min: 0.55\n"
            "  skip_price_max: 0.65\n"
            "  blocked_hours_utc: [16, 17, 18, 19]\n"
            "  pattern_bb_pos_min: -0.25\n"
            "  pattern_bb_pos_max: 0.0\n"
        )
        cfg = load_config(path, Path(self.tmp.name) / "missing.env")
        f = cfg.entry_filters
        self.assertEqual(f.min_price, 0.35)
        self.assertEqual(f.max_price, 0.90)
        self.assertEqual((f.skip_price_min, f.skip_price_max), (0.55, 0.65))
        self.assertEqual(f.blocked_hours_utc, (16, 17, 18, 19))
        self.assertEqual((f.pattern_bb_pos_min, f.pattern_bb_pos_max), (-0.25, 0.0))

    def test_blocked_hours_accepts_csv_string(self):
        path = Path(self.tmp.name) / "hours.yaml"
        path.write_text("trading:\n  blocked_hours_utc: '16, 17, 99, x'\n")
        cfg = load_config(path, Path(self.tmp.name) / "missing.env")
        self.assertEqual(cfg.entry_filters.blocked_hours_utc, (16, 17))

    def test_max_entry_price_optional(self):
        path = Path(self.tmp.name) / "no_max.yaml"
        path.write_text("trading:\n  min_entry_price: 0.35\n")
        cfg = load_config(path, Path(self.tmp.name) / "missing.env")
        self.assertIsNone(cfg.entry_filters.max_price)

    def test_live_book_max_age_from_yaml(self):
        path = Path(self.tmp.name) / "live.yaml"
        path.write_text("live:\n  book_max_age_seconds: 1.5\n")
        cfg = load_config(path, Path(self.tmp.name) / "missing.env")
        self.assertEqual(cfg.live_book_max_age_seconds, 1.5)

    def test_update_env_value_updates_and_appends(self):
        from btc_updown.config import update_env_value

        env = Path(self.tmp.name) / ".env"
        env.write_text("# komentar\nA=1\nB=2\n")
        update_env_value(env, "B", "9")
        update_env_value(env, "C", "3")
        self.assertEqual(env.read_text(), "# komentar\nA=1\nB=9\nC=3\n")


if __name__ == "__main__":
    unittest.main()
