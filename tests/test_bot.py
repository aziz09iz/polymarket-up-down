"""Test integrasi Bot (tanpa network) dengan dependency tiruan."""

import time
import unittest
from datetime import UTC, datetime
from types import SimpleNamespace

from btc_updown.bot import Bot, StrategyRuntime
from btc_updown.cli import MockFeed, MockOdds
from btc_updown.config import Config
from btc_updown.engine import PaperEngine
from btc_updown.models import Candle, Market
from btc_updown.report import build_report
from btc_updown.strategy import Decision, EntryFilters, StrategySpec


class QuietTelegram:
    enabled = True
    chat_id = "test"

    def __init__(self):
        self.messages = []
        self.markups = []
        self.edits = []
        self.answers = []
        self.documents = []
        self.incoming = []
        self.callback_queue = []

    def send(self, text, reply_markup=None):
        self.messages.append(text)
        self.markups.append(reply_markup)
        return True

    def send_document(self, filename, content, caption=""):
        self.documents.append((filename, content, caption))
        return True

    def edit(self, text, message_id, reply_markup=None):
        self.edits.append((message_id, text, reply_markup))
        return True

    def answer_callback(self, callback_id, text=""):
        self.answers.append((callback_id, text))
        return True

    def poll(self):
        out, self.incoming = self.incoming, []
        return out

    def poll_callbacks(self):
        out, self.callback_queue = self.callback_queue, []
        return out


def make_market(slug="btc-updown-5m-test", **overrides):
    now = int(time.time())
    data = dict(
        slug=slug,
        outcomes=["Up", "Down"],
        token_ids=["1", "2"],
        outcome_prices=[0.5, 0.5],
        start_ts=now - 60,
        end_ts=now + 240,
        active=True,
    )
    data.update(overrides)
    return Market(**data)


def make_runtime(name="test", max_price=0.60) -> StrategyRuntime:
    return StrategyRuntime(
        StrategySpec(name, 20, 2.0, "breakout", max_price),
        PaperEngine(":memory:", 1000.0, account=name),
    )


class FakeLiveEngine(PaperEngine):
    """Engine live tiruan (tanpa broker)."""

    live = True

    def __init__(self, name="live"):
        super().__init__(":memory:", 1000.0, account=name)
        self.redeemed: list[str] = []

    def redeem(self, market, dry_run=False):
        self.redeemed.append(market.slug)
        return {"status": "nothing-to-redeem"}


class FailingRedeemEngine(FakeLiveEngine):
    def redeem(self, market, dry_run=False):
        raise RuntimeError("rpc down")


class TestBotFlow(unittest.TestCase):
    def make_bot(self, market, ask_map, runtime=None):
        self.tg = QuietTelegram()
        self.runtime = runtime or make_runtime()
        return Bot(
            Config(),
            feed=MockFeed(),
            tg=self.tg,
            runtimes=[self.runtime],
            market_fn=lambda slug: market,
            odds=MockOdds(ask_map),
            verbose=False,
        )

    @property
    def engine(self):
        return self.runtime.engine

    def test_settle_skips_gamma_before_market_end(self):
        start = int(time.time()) - 60  # market yang belum berakhir
        market = make_market(
            slug=f"btc-updown-5m-{start}", start_ts=start, end_ts=start + 300
        )
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        bot.tick()  # entry di market tsb
        self.assertIsNotNone(self.engine.position_for(market.slug))

        calls = []
        bot.market_fn = lambda slug: calls.append(slug) or market
        bot.settle_due()
        self.assertEqual(calls, [])

    def test_entry_then_settle(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})

        bot.tick()
        pos = self.engine.position_for(market.slug)
        self.assertIsNotNone(pos)
        self.assertEqual(pos["side"], "Up")
        self.assertEqual(pos["status"], "OPEN")
        # stake 10 @ 0.55 + fee taker resmi 0.05: shares x 0.05 x 0.55 x 0.45
        fee = round((10.0 / 0.55) * 0.05 * 0.55 * 0.45, 5)
        self.assertAlmostEqual(pos["fee"], fee, places=5)
        self.assertAlmostEqual(self.engine.balance(), 990.0 - fee)

        market.end_ts = int(time.time()) - 1
        market.active = False
        market.closed = True
        market.resolved_outcome = "Up"
        bot.tick()

        pos = self.engine.position_for(market.slug)
        self.assertEqual(pos["status"], "WON")
        # saldo = 1000 - stake - fee + payout shares
        self.assertAlmostEqual(self.engine.balance(), 1000.0 - 10.0 - fee + 10.0 / 0.55)
        self.assertTrue(any("ENTRY" in m for m in self.tg.messages))
        self.assertTrue(any("SETTLE" in m for m in self.tg.messages))

    def test_odds_above_limit_skips(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.75, "Down": 0.25})
        bot.tick()
        self.assertIsNone(self.engine.position_for(market.slug))
        self.assertEqual(self.engine.balance(), 1000.0)
        self.assertTrue(any("SKIP" in m for m in self.tg.messages))

    def test_entry_filter_blocks_odds_band(self):
        market = make_market()
        tg = QuietTelegram()
        rt = make_runtime()
        bot = Bot(
            Config(entry_filters=EntryFilters(skip_price_min=0.55, skip_price_max=0.65)),
            feed=MockFeed(), tg=tg, runtimes=[rt],
            market_fn=lambda slug: market,
            odds=MockOdds({"Up": 0.57, "Down": 0.43}),
        )
        bot.tick()
        self.assertIsNone(rt.engine.position_for(market.slug))
        self.assertEqual(rt.engine.balance(), 1000.0)
        self.assertTrue(any("zona rugi" in m for m in tg.messages))

    def test_entry_filter_blocks_high_odds(self):
        market = make_market()
        tg = QuietTelegram()
        rt = make_runtime("nolim", 1.01)
        bot = Bot(
            Config(entry_filters=EntryFilters(min_price=0.35, max_price=0.90)),
            feed=MockFeed(), tg=tg, runtimes=[rt],
            market_fn=lambda slug: market,
            odds=MockOdds({"Up": 0.999, "Down": 0.001}),
        )
        bot.tick()
        self.assertIsNone(rt.engine.position_for(market.slug))
        self.assertEqual(rt.engine.balance(), 1000.0)
        self.assertTrue(any("batas maksimum" in m for m in tg.messages))

    def test_skip_category_upper_cap(self):
        from btc_updown.bot import skip_category

        self.assertEqual(
            skip_category("odds 0.99 di atas batas maksimum 0.90"), "odds > batas atas"
        )

    def test_entry_filter_blocks_hour_utc(self):
        fixed = int(datetime(2026, 12, 29, 16, 30, tzinfo=UTC).timestamp())
        closes = [100.0 + (0.2 if i % 2 else -0.2) for i in range(24)] + [105.0]

        class FixedFeed:
            websocket_active = False

            def __init__(self):
                self.candles = [
                    Candle(fixed - 60 * (len(closes) - i), c, c, c, c)
                    for i, c in enumerate(closes)
                ]

            def get_candles(self, limit=120):
                return self.candles

            def closed_candles(self, limit=120):
                return self.candles

            def stop(self):
                pass

        market = make_market(
            slug="btc-updown-5m-1767009600",
            start_ts=fixed - 60,
            end_ts=fixed + 240,
        )
        tg = QuietTelegram()
        rt = make_runtime()
        bot = Bot(
            Config(entry_filters=EntryFilters(blocked_hours_utc=(16, 17, 18, 19))),
            feed=FixedFeed(), tg=tg, runtimes=[rt],
            market_fn=lambda slug: market, clock=lambda: fixed,
            odds=MockOdds({"Up": 0.55, "Down": 0.45}),
        )
        bot.tick()
        self.assertIsNone(rt.engine.position_for(market.slug))
        self.assertEqual(rt.engine.balance(), 1000.0)
        self.assertTrue(any("UTC diblokir" in m for m in tg.messages))

    def test_no_entry_in_last_seconds(self):
        market = make_market(end_ts=int(time.time()) + 10)
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        bot.tick()
        self.assertIsNone(self.engine.position_for(market.slug))

    def test_settle_fallback_when_unresolved(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        bot.tick()

        # Market berakhir tapi belum resolved dan sudah lewat masa tunggu.
        market.end_ts = int(time.time()) - 700
        market.active = False
        market.closed = True
        bot.cfg = Config(settle_fallback_seconds=600)
        bot.tick()

        pos = self.engine.position_for(market.slug)
        self.assertIn(pos["status"], ("WON", "LOST"))
        self.assertEqual(pos["settle_src"], "fallback-spot")

    def test_two_strategies_diverge_on_odds(self):
        market = make_market()
        tg = QuietTelegram()
        cheap = make_runtime("s60", 0.60)
        unlimited = make_runtime("sall", 1.01)
        bot = Bot(
            Config(),
            feed=MockFeed(),
            tg=tg,
            runtimes=[cheap, unlimited],
            market_fn=lambda slug: market,
            odds=MockOdds({"Up": 0.72, "Down": 0.28}),
        )
        bot.tick()
        self.assertIsNone(cheap.engine.position_for(market.slug))
        self.assertIsNotNone(unlimited.engine.position_for(market.slug))

    def test_enter_handles_missing_band_values(self):
        # Regresi: entry RSI tanpa nilai band tidak boleh crash saat format pesan.
        market = make_market()
        runtime = make_runtime("rsi", 0.60)
        bot = Bot(
            Config(),
            feed=MockFeed(),
            tg=QuietTelegram(),
            runtimes=[runtime],
            market_fn=lambda slug: market,
            odds=MockOdds({"Up": 0.5, "Down": 0.5}),
        )
        decision = Decision("enter", side="Up", ask=0.5, close=100.0, reason="test")
        candle = Candle(int(time.time()) - 60, 100, 100, 100, 100)
        bot.enter(runtime, market, candle, decision)
        self.assertIsNotNone(runtime.engine.position_for(market.slug))

    def test_skip_digest_groups_strategies(self):
        market = make_market()
        tg = QuietTelegram()
        r1, r2 = make_runtime("a", 0.60), make_runtime("b", 0.60)
        bot = Bot(
            Config(), feed=MockFeed(), tg=tg, runtimes=[r1, r2],
            market_fn=lambda slug: market, odds=MockOdds({"Up": 0.75, "Down": 0.25}),
        )
        bot.tick()
        skips = [m for m in tg.messages if "SKIP" in m]
        self.assertEqual(len(skips), 1)
        self.assertIn("a, b", skips[0])

    def test_leaderboard_and_daily_summary(self):
        bot = self.make_bot(make_market(), {"Up": 0.55, "Down": 0.45})
        bot.tick()
        self.assertIn("Leaderboard", bot.leaderboard_text())
        summary = bot.daily_summary_text()
        self.assertIn("Ringkasan harian", summary)
        self.assertIn("test", summary)

    def test_notify_level_gating(self):
        bot = self.make_bot(make_market(), {"Up": 0.55, "Down": 0.45})
        bot.cfg.notify_level = "off"
        bot.notify("hidden", "entry")
        self.assertEqual(self.tg.messages, [])
        bot.cfg.notify_level = "errors"
        bot.notify("hidden2", "entry")
        bot.notify("shown", "error")
        self.assertEqual(self.tg.messages, ["shown"])
        self.tg.messages.clear()
        bot.cfg.notify_level = "settle"
        bot.notify("s", "settle")
        bot.notify("e", "entry")
        bot.notify("x", "error")
        bot.notify("r", "summary")
        self.assertEqual(self.tg.messages, ["s", "x", "r"])

    def test_apply_setting_updates_yaml(self):
        import tempfile
        from pathlib import Path

        bot = self.make_bot(make_market(), {"Up": 0.55, "Down": 0.45})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            path.write_text("notifications:\n  level: all  # komentar\n")
            bot.settings_path = str(path)
            bot.apply_setting("notify", "trades")
            self.assertEqual(bot.cfg.notify_level, "trades")
            text = path.read_text()
            self.assertIn("level: 'trades'", text)
            self.assertIn("# komentar", text)

    def test_apply_setting_rejects_invalid(self):
        bot = self.make_bot(make_market(), {"Up": 0.55, "Down": 0.45})
        bot.apply_setting("poll", "bukan-angka")
        bot.apply_setting("notify", "level-ngawur")
        bot.apply_setting("tidak-ada", "1")
        self.assertEqual(bot.cfg.poll_seconds, Config().poll_seconds)
        self.assertEqual(len(self.tg.messages), 3)  # tiga balasan error

    def test_entry_failures_go_to_digest_not_alerts(self):
        from btc_updown.live import LiveNoFill

        class FailingEngine(PaperEngine):
            def __init__(self):
                super().__init__(":memory:", 1000.0, account="fail")

            def open_position(self, *args, **kwargs):
                raise LiveNoFill("no orders found to match")

        tg = QuietTelegram()
        bot = Bot(
            Config(),
            feed=MockFeed(),
            tg=tg,
            runtimes=[StrategyRuntime(StrategySpec("F", 20, 2.0, "breakout", 0.60), FailingEngine())],
            market_fn=lambda slug: make_market(slug),
            odds=MockOdds({"Up": 0.55, "Down": 0.45}),
        )
        bot.tick()
        bot.tick()
        self.assertFalse(any("Entry tidak terisi" in m for m in tg.messages))
        summary = bot.daily_summary_text()
        self.assertIn("Entry gagal", summary)
        self.assertIn("no-fill 2", summary)

    def test_daily_text(self):
        bot = self.make_bot(make_market(), {"Up": 0.55, "Down": 0.45})
        bot.tick()
        self.assertIn("Daily PnL", bot.daily_text(7))

    def test_disabled_strategy_does_not_enter(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        self.runtime.spec = StrategySpec("test", 20, 2.0, "breakout", 0.60, enabled=False)
        bot.tick()
        self.assertIsNone(self.engine.position_for(market.slug))

    def test_toggle_strategy_persists(self):
        import tempfile
        from pathlib import Path

        bot = self.make_bot(make_market(), {"Up": 0.55, "Down": 0.45})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            path.write_text("strategies:\n  - name: test\n    mode: breakout\n")
            bot.settings_path = str(path)
            bot.toggle_strategy("test", False)
            self.assertFalse(bot.runtimes[0].spec.enabled)
            self.assertIn("enabled: false", path.read_text())
            bot.toggle_strategy("test", True)
            self.assertTrue(bot.runtimes[0].spec.enabled)

    def test_live_waits_for_official_resolution(self):
        market = make_market()
        engine = FakeLiveEngine()
        runtime = StrategyRuntime(StrategySpec("live", 20, 2.0, "breakout", 0.60), engine)
        bot = Bot(
            Config(), feed=MockFeed(), tg=QuietTelegram(), runtimes=[runtime],
            market_fn=lambda slug: market, odds=MockOdds({"Up": 0.55, "Down": 0.45}),
        )
        bot.tick()
        market.end_ts = int(time.time()) - 700
        market.active = False
        market.closed = True
        bot.cfg = Config(settle_fallback_seconds=600)
        bot.tick()

        pos = engine.position_for(market.slug)
        self.assertEqual(pos["status"], "OPEN")  # tidak settle pakai fallback spot
        self.assertEqual(engine.redeemed, [])

    def test_redeem_after_official_resolution(self):
        market = make_market()
        engine = FakeLiveEngine()
        runtime = StrategyRuntime(StrategySpec("live", 20, 2.0, "breakout", 0.60), engine)
        bot = Bot(
            Config(), feed=MockFeed(), tg=QuietTelegram(), runtimes=[runtime],
            market_fn=lambda slug: market, odds=MockOdds({"Up": 0.55, "Down": 0.45}),
        )
        bot.tick()
        market.end_ts = int(time.time()) - 1
        market.active = False
        market.closed = True
        market.resolved_outcome = "Up"
        bot.tick()

        self.assertEqual(engine.position_for(market.slug)["status"], "WON")
        self.assertEqual(engine.redeemed, [market.slug])

    def test_failed_redeem_is_queued_for_retry(self):
        market = make_market()
        engine = FailingRedeemEngine()
        runtime = StrategyRuntime(StrategySpec("live", 20, 2.0, "breakout", 0.60), engine)
        bot = Bot(
            Config(), feed=MockFeed(), tg=QuietTelegram(), runtimes=[runtime],
            market_fn=lambda slug: market, odds=MockOdds({"Up": 0.55, "Down": 0.45}),
        )
        bot.tick()
        market.end_ts = int(time.time()) - 1
        market.active = False
        market.closed = True
        market.resolved_outcome = "Up"
        bot.tick()

        self.assertIn(market.slug, bot._redeem_queue)

    def test_two_strategies_can_enter_same_market(self):
        market = make_market()
        r1, r2 = make_runtime("A"), make_runtime("B")
        bot = Bot(
            Config(),
            feed=MockFeed(),
            tg=QuietTelegram(),
            runtimes=[r1, r2],
            market_fn=lambda slug: market,
            odds=MockOdds({"Up": 0.55, "Down": 0.45}),
        )
        bot.tick()
        self.assertIsNotNone(r1.engine.position_for(market.slug))
        self.assertIsNotNone(r2.engine.position_for(market.slug))

    def test_failed_entry_is_retried_in_same_market(self):
        class CountingEngine(PaperEngine):
            def __init__(self):
                super().__init__(":memory:", 1000.0, account="retry")
                self.calls = 0

            def open_position(self, *args, **kwargs):
                self.calls += 1
                return 1

        for status in ("FAILED", "WAITING"):
            with self.subTest(status=status):
                market = make_market()
                engine = CountingEngine()
                engine.db.execute(
                    "INSERT INTO positions (account, market_slug, side, odds, stake, shares, entry_ts, status) "
                    "VALUES ('retry', ?, 'Up', 0.5, 1, 0, 0, ?)",
                    (market.slug, status),
                )
                engine.db.commit()
                bot = Bot(
                    Config(),
                    feed=MockFeed(),
                    tg=QuietTelegram(),
                    runtimes=[StrategyRuntime(StrategySpec("R", 20, 2.0, "breakout", 0.60), engine)],
                    market_fn=lambda slug, _market=market: _market,
                    odds=MockOdds({"Up": 0.55, "Down": 0.45}),
                )
                bot.tick()
                self.assertEqual(engine.calls, 1)

    def test_open_position_still_blocks_market(self):
        class CountingEngine(PaperEngine):
            def __init__(self):
                super().__init__(":memory:", 1000.0, account="locked")
                self.calls = 0

            def open_position(self, *args, **kwargs):
                self.calls += 1
                return 1

        market = make_market()
        engine = CountingEngine()
        engine.db.execute(
            "INSERT INTO positions (account, market_slug, side, odds, stake, shares, entry_ts, status) "
            "VALUES ('locked', ?, 'Up', 0.5, 1, 0, 0, 'OPEN')",
            (market.slug,),
        )
        engine.db.commit()
        bot = Bot(
            Config(),
            feed=MockFeed(),
            tg=QuietTelegram(),
            runtimes=[StrategyRuntime(StrategySpec("R", 20, 2.0, "breakout", 0.60), engine)],
            market_fn=lambda slug: market,
            odds=MockOdds({"Up": 0.55, "Down": 0.45}),
        )
        bot.tick()
        self.assertEqual(engine.calls, 0)

    def test_scheduled_reconcile_alerts_on_mismatch(self):
        class BadReconcile(FakeLiveEngine):
            def reconcile(self):
                return {
                    "checked": 1,
                    "mismatches": [
                        {"market": "m1", "side": "Up", "ledger": 2.0, "onchain": 1.0}
                    ],
                    "usdc_onchain": 10.0,
                    "cash_ledger": 10.0,
                }

        market = make_market()
        runtime = StrategyRuntime(
            StrategySpec("live", 20, 2.0, "breakout", 0.60), BadReconcile()
        )
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45}, runtime=runtime)
        bot.tick()
        self.assertTrue(any("Rekonsiliasi" in m for m in self.tg.messages))

    def test_scheduled_reconcile_silent_when_matching(self):
        class GoodReconcile(FakeLiveEngine):
            def reconcile(self):
                return {
                    "checked": 1, "mismatches": [],
                    "usdc_onchain": 1000.0, "cash_ledger": 1000.0,
                }

        market = make_market()
        runtime = StrategyRuntime(
            StrategySpec("live", 20, 2.0, "breakout", 0.60), GoodReconcile()
        )
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45}, runtime=runtime)
        bot.tick()
        self.assertFalse(any("Rekonsiliasi" in m for m in self.tg.messages))

    def _book_bot(self, book):
        market = make_market()
        runtime = make_runtime()
        bot = Bot(
            Config(),
            feed=MockFeed(),
            tg=QuietTelegram(),
            runtimes=[runtime],
            market_fn=lambda slug: market,
            odds=MockOdds({"Up": 0.55, "Down": 0.45}),
            book_fn=lambda token: book,
        )
        return bot, runtime, market

    def test_paper_entry_cancelled_when_sdk_ask_above_cap(self):
        book = SimpleNamespace(
            asks=[SimpleNamespace(price="0.62", size="100")], tick_size="0.01"
        )
        bot, runtime, market = self._book_bot(book)
        bot.tick()
        self.assertIsNone(runtime.engine.position_for(market.slug))

    def test_paper_entry_cancelled_when_sdk_depth_low(self):
        book = SimpleNamespace(
            asks=[SimpleNamespace(price="0.55", size="0.5")], tick_size="0.01"
        )
        bot, runtime, market = self._book_bot(book)
        bot.tick()
        self.assertIsNone(runtime.engine.position_for(market.slug))

    def test_paper_entry_uses_sdk_ask(self):
        book = SimpleNamespace(
            asks=[SimpleNamespace(price="0.58", size="100")], tick_size="0.01"
        )
        bot, runtime, market = self._book_bot(book)
        bot.tick()
        pos = runtime.engine.position_for(market.slug)
        self.assertIsNotNone(pos)
        self.assertAlmostEqual(pos["odds"], 0.58)

    def test_paper_latency_cancels_when_ask_moves(self):
        from unittest import mock

        class MovingOdds(MockOdds):
            def __init__(self, asks):
                super().__init__(asks)
                self.calls = 0

            def entry_ask(self, market, side):
                self.calls += 1
                if self.calls > 1:  # ask setelah jeda latensi
                    return 0.9, "clob-ws"
                return super().entry_ask(market, side)

        market = make_market()
        runtime = make_runtime()
        bot = Bot(
            Config(paper_latency_seconds=0.5),
            feed=MockFeed(),
            tg=QuietTelegram(),
            runtimes=[runtime],
            market_fn=lambda slug: market,
            odds=MovingOdds({"Up": 0.55, "Down": 0.45}),
        )
        with mock.patch("btc_updown.bot.time.sleep", lambda _s: None):
            bot.tick()
        self.assertIsNone(runtime.engine.position_for(market.slug))

    def test_gamma_mid_is_not_an_entry_price(self):
        class GammaOdds(MockOdds):
            def entry_ask(self, market, side):
                return 0.50, "gamma-mid"

        market = make_market()
        runtime = make_runtime()
        bot = Bot(
            Config(),
            feed=MockFeed(),
            tg=QuietTelegram(),
            runtimes=[runtime],
            market_fn=lambda slug: market,
            odds=GammaOdds({"Up": 0.50, "Down": 0.50}),
        )
        bot.tick()
        self.assertIsNone(runtime.engine.position_for(market.slug))

    def test_idle_wakes_on_event(self):
        bot = self.make_bot(make_market(), {"Up": 0.5, "Down": 0.5})
        bot._event_driven = True
        bot._wake.set()
        started = time.monotonic()
        bot._idle(5)
        self.assertLess(time.monotonic() - started, 1.0)

    def test_idle_survives_command_error(self):
        class BoomTelegram(QuietTelegram):
            def poll(self):
                raise RuntimeError("telegram down")

        bot = Bot(
            Config(),
            feed=MockFeed(),
            tg=BoomTelegram(),
            runtimes=[make_runtime()],
            market_fn=lambda slug: make_market(slug),
            odds=MockOdds({"Up": 0.5, "Down": 0.5}),
        )
        bot._idle(0.05)  # tidak boleh melempar
        self.assertTrue(bot.running)

    def test_paper_fallback_can_be_disabled(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        bot.tick()
        market.end_ts = int(time.time()) - 700
        market.active = False
        market.closed = True
        bot.cfg = Config(settle_fallback_seconds=600, paper_fallback=False)
        bot.tick()
        self.assertEqual(self.engine.position_for(market.slug)["status"], "OPEN")

    def test_spec_labels(self):
        from btc_updown.bot import spec_label

        self.assertIn("breakout", spec_label(StrategySpec("y", 20, 2.0, "breakout", 0.60)))
        self.assertIn(
            "RSI5 momentum", spec_label(StrategySpec("x", 5, 2.0, "rsi-momentum", 0.60, 30, 70, 5))
        )
        self.assertIn("BB+RSI confirm", spec_label(StrategySpec("z", 20, 2.0, "bb-rsi-confirm", 1.01, 30, 70, 5)))
        self.assertIn(
            "Pola hammer",
            spec_label(StrategySpec("a", 20, 2.0, "candle-pattern", 0.60, pattern="hammer")),
        )
        self.assertIn(
            "lawan",
            spec_label(
                StrategySpec(
                    "b", 20, 2.0, "candle-pattern", 0.60,
                    pattern="three_outside_down", reverse=True,
                )
            ),
        )

    def test_candle_pattern_entry(self):
        start = (int(time.time()) // 300) * 300
        candles = [Candle(start - 900 + 60 * i, 100.0, 100.0, 100.0, 100.0) for i in range(5)]
        bearish = [
            (100.0, 101.0, 99.5, 99.8),
            (99.8, 100.0, 99.3, 99.6),
            (99.6, 99.9, 99.2, 99.4),
            (99.4, 99.7, 99.0, 99.2),
            (99.2, 99.5, 98.5, 99.0),
        ]
        for i, (o, h, lo, c) in enumerate(bearish):
            candles.append(Candle(start - 600 + 60 * i, o, h, lo, c))
        hammer = [
            (99.2, 99.5, 99.0, 99.3),
            (99.3, 99.6, 99.1, 99.5),
            (99.5, 99.7, 99.2, 99.4),
            (99.4, 99.6, 98.8, 99.3),
            (99.3, 99.7, 97.0, 99.7),
        ]
        for i, (o, h, lo, c) in enumerate(hammer):
            candles.append(Candle(start - 300 + 60 * i, o, h, lo, c))

        class PatternFeed:
            websocket_active = False

            def get_candles(self, limit=120):
                return candles

            def closed_candles(self, limit=120):
                return candles

            def stop(self):
                pass

        market = make_market(
            slug=f"btc-updown-5m-{start}", start_ts=start, end_ts=start + 600
        )
        spec = StrategySpec("Hammer", 20, 2.0, "candle-pattern", 0.60, pattern="hammer")
        runtime = StrategyRuntime(spec, PaperEngine(":memory:", 1000.0, account="Hammer"))
        tg = QuietTelegram()
        bot = Bot(
            Config(),
            feed=PatternFeed(),
            tg=tg,
            runtimes=[runtime],
            market_fn=lambda slug: market,
            odds=MockOdds({"Up": 0.55, "Down": 0.47}),
            verbose=False,
        )
        bot.tick()
        pos = runtime.engine.position_for(market.slug)
        self.assertIsNotNone(pos)
        self.assertEqual(pos["side"], "Up")
        self.assertAlmostEqual(pos["odds"], 0.55)

    def test_commands_help_lists_everything(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        for cmd in ("/status", "/market", "/balance", "/pnl", "/positions", "/pause", "/resume", "/help"):
            self.assertIn(cmd, bot.help_text())

    def test_multi_account_views(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        bot.tick()
        for text in (bot.status_text(), bot.balance_text(), bot.pnl_text(), bot.positions_text()):
            self.assertIn("test", text)

    def test_status_command_sends_dashboard_and_inline_menu(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        bot.tick()
        bot.tg.incoming.append((bot.tg.chat_id, "/status"))
        bot.handle_commands()
        text = bot.tg.messages[-1]
        self.assertIn("Status", text)
        self.assertIn("Filter:", text)
        self.assertIn("Tick terakhir", text)
        markup = bot.tg.markups[-1]
        self.assertIn("inline_keyboard", markup)
        flat = [b for row in markup["inline_keyboard"] for b in row]
        self.assertTrue(any(b["callback_data"] == "v:balance" for b in flat))

    def test_callback_navigation_edits_message(self):
        bot = self.make_bot(make_market(), {"Up": 0.55, "Down": 0.45})
        bot.tg.callback_queue.append(("test", "v:balance", 77, "cb1"))
        bot.handle_commands()
        message_id, text, markup = bot.tg.edits[-1]
        self.assertEqual(message_id, 77)
        self.assertIn("Accounts", text)
        self.assertIn("inline_keyboard", markup)
        self.assertEqual(bot.tg.answers[-1][0], "cb1")

    def test_pause_button_requires_confirmation(self):
        bot = self.make_bot(make_market(), {"Up": 0.55, "Down": 0.45})
        bot.tg.callback_queue.append(("test", "c:pause", 11, "cb1"))
        bot.handle_commands()
        self.assertFalse(bot.paused)
        self.assertIn("Pause bot?", bot.tg.edits[-1][1])
        yes = [
            b for row in bot.tg.edits[-1][2]["inline_keyboard"] for b in row
            if b["callback_data"] == "a:do_pause"
        ]
        self.assertTrue(yes)
        bot.tg.callback_queue.append(("test", "a:do_pause", 11, "cb2"))
        bot.handle_commands()
        self.assertTrue(bot.paused)

    def test_strategy_toggle_requires_confirmation(self):
        import tempfile
        from pathlib import Path

        bot = self.make_bot(make_market(), {"Up": 0.55, "Down": 0.45})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            path.write_text("strategies:\n  - name: test\n    mode: breakout\n    enabled: true\n")
            bot.settings_path = str(path)
            bot.tg.callback_queue.append(("test", "c:toggle:0", 12, "cb1"))
            bot.handle_commands()
            self.assertTrue(bot.runtimes[0].spec.enabled)
            self.assertIn("Nonaktifkan strategi?", bot.tg.edits[-1][1])
            bot.tg.callback_queue.append(("test", "a:do_toggle:0", 12, "cb2"))
            bot.handle_commands()
            self.assertFalse(bot.runtimes[0].spec.enabled)
            self.assertIn("enabled: false", path.read_text())

    def test_set_command_requires_confirmation(self):
        import tempfile
        from pathlib import Path

        bot = self.make_bot(make_market(), {"Up": 0.55, "Down": 0.45})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            path.write_text("paper:\n  stake: 10\n")
            bot.settings_path = str(path)
            bot.tg.incoming.append(("test", "/set stake 12"))
            bot.handle_commands()
            self.assertEqual(bot.cfg.stake, 10.0)
            self.assertIn("Konfirmasi setting", bot.tg.messages[-1])
            yes = [
                b for row in bot.tg.markups[-1]["inline_keyboard"] for b in row
                if b["callback_data"].startswith("a:set:")
            ]
            self.assertTrue(yes)
            bot.tg.callback_queue.append(("test", yes[0]["callback_data"], 13, "cb1"))
            bot.handle_commands()
            self.assertEqual(bot.cfg.stake, 12.0)
            self.assertIn("stake: 12.0", path.read_text())

    def test_skip_counts_appear_in_daily_summary(self):
        market = make_market()
        tg = QuietTelegram()
        rt = make_runtime("test", 0.60)
        bot = Bot(
            Config(entry_filters=EntryFilters(skip_price_min=0.55, skip_price_max=0.65)),
            feed=MockFeed(), tg=tg, runtimes=[rt],
            market_fn=lambda slug: market,
            odds=MockOdds({"Up": 0.57, "Down": 0.43}),
        )
        bot.tick()
        bot.tick()
        self.assertEqual(len(bot._skip_events), 1)
        summary = bot.daily_summary_text()
        self.assertIn("Skip sinyal", summary)
        self.assertIn("odds di zona rugi", summary)
        self.assertIn("Total skip: <b>1</b>", summary)

    def test_entry_alert_shows_filter_passed(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        bot.tick()
        self.assertTrue(any("Filter: lolos" in m for m in bot.tg.messages))

    def test_views_and_submenus(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        bot.tick()
        self.engine.settle(market.slug, "Up")
        daily, daily_markup = bot.render_view("daily", "3")
        self.assertIn("Daily PnL", daily)
        self.assertIn("hari positif", daily)
        self.assertIn("SD", daily)
        self.assertIn("v:daily:3", str(daily_markup))
        history, history_markup = bot.render_view("history", "25")
        self.assertIn("25 per akun", history)
        self.assertIn("v:history:25", str(history_markup))
        positions, positions_markup = bot.render_view("positions", "25")
        self.assertIn("25 per akun", positions)
        self.assertIn("v:positions:25", str(positions_markup))
        strategy, strategy_markup = bot.render_view("strategy")
        self.assertIn("PnL", strategy)
        self.assertIn("WR", strategy)
        self.assertIn("c:toggle:0", str(strategy_markup))
        settings, _ = bot.render_view("settings")
        self.assertIn("Filter entry:", settings)

    def test_positions_view_only_open_and_shows_times(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        bot.tick()  # buka posisi
        text = bot.positions_text()
        self.assertIn("Posisi terbuka", text)
        self.assertIn(market.slug, text)
        self.assertIn("entry=", text)
        self.assertIn("solved=", text)
        self.assertIn("OPEN", text)

        # setelah settle, posisi hilang dari /positions dan masuk /history
        market.end_ts = int(time.time()) - 1
        market.active = False
        market.closed = True
        market.resolved_outcome = "Up"
        bot.tick()
        positions = bot.positions_text()
        self.assertIn("Tidak ada posisi terbuka.", positions)
        self.assertNotIn(market.slug, positions)
        history = bot.history_text()
        self.assertIn(market.slug, history)
        self.assertIn("entry=", history)
        self.assertIn("solved=", history)
        self.assertIn("WON", history)

    def test_report_command_sends_markdown_document(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        bot.tick()
        market.end_ts = int(time.time()) - 1
        market.active = False
        market.closed = True
        market.resolved_outcome = "Up"
        bot.tick()

        bot.tg.incoming.append(("test", "/report"))
        bot.handle_commands()
        self.assertEqual(len(bot.tg.documents), 1)
        filename, content, caption = bot.tg.documents[0]
        self.assertTrue(filename.startswith("report-live+paper-"))
        self.assertTrue(filename.endswith(".md"))
        self.assertIn("Laporan Akun BTC Up/Down 5m", content)
        self.assertIn("Ringkasan Akun", content)
        self.assertIn("Statistik Trading", content)
        self.assertIn("Statistik Harian (UTC)", content)
        self.assertIn("Posisi Terbuka", content)
        self.assertIn("Riwayat Trade", content)
        self.assertIn("PnL bersih", content)
        self.assertIn("Entry (WIB)", content)
        self.assertIn("Solved (WIB)", content)
        self.assertIn("Profit factor", content)
        self.assertIn("test", content)
        self.assertIn("Laporan", caption)

    def test_report_scopes_live_paper_and_combined(self):
        market = make_market()
        tg = QuietTelegram()
        paper = make_runtime("PaperA", 0.60)
        live = StrategyRuntime(
            StrategySpec("LiveA", 20, 2.0, "breakout", 0.60), FakeLiveEngine("LIVE LiveA")
        )
        bot = Bot(
            Config(),
            feed=MockFeed(),
            tg=tg,
            runtimes=[paper, live],
            market_fn=lambda slug: market,
            odds=MockOdds({"Up": 0.55, "Down": 0.45}),
        )
        bot.tick()  # entry di kedua akun (paper + live)
        paper.engine.settle(market.slug, "Up")

        bot.tg.incoming.append((tg.chat_id, "/report paper"))
        bot.handle_commands()
        filename, content, _ = tg.documents[-1]
        self.assertTrue(filename.startswith("report-paper-"))
        self.assertIn("PaperA", content)
        self.assertNotIn("LIVE LiveA", content)

        bot.tg.incoming.append((tg.chat_id, "/report live"))
        bot.handle_commands()
        filename, content, _ = tg.documents[-1]
        self.assertTrue(filename.startswith("report-live-"))
        self.assertIn("LIVE LiveA", content)
        self.assertNotIn("PaperA", content)
        self.assertIn("Posisi Terbuka (1)", content)

        bot.tg.incoming.append((tg.chat_id, "/report live+paper"))
        bot.handle_commands()
        filename, content, _ = tg.documents[-1]
        self.assertTrue(filename.startswith("report-live+paper-"))
        self.assertIn("PaperA", content)
        self.assertIn("LIVE LiveA", content)

    def test_report_live_without_live_account_replies_text(self):
        bot = self.make_bot(make_market(), {"Up": 0.55, "Down": 0.45})
        bot.tg.incoming.append(("test", "/report live"))
        bot.handle_commands()
        self.assertEqual(bot.tg.documents, [])
        self.assertIn("Belum ada akun live", bot.tg.messages[-1])

    def test_report_invalid_scope_shows_usage(self):
        bot = self.make_bot(make_market(), {"Up": 0.55, "Down": 0.45})
        bot.tg.incoming.append(("test", "/report ngawur"))
        bot.handle_commands()
        self.assertEqual(bot.tg.documents, [])
        self.assertIn("/report [paper|live|live+paper]", bot.tg.messages[-1])

    def test_report_button_callback_sends_document(self):
        bot = self.make_bot(make_market(), {"Up": 0.55, "Down": 0.45})
        bot.tg.callback_queue.append(("test", "c:report", 21, "cb1"))
        bot.handle_commands()
        self.assertEqual(len(bot.tg.documents), 1)
        self.assertEqual(bot.tg.answers[-1], ("cb1", "Laporan dikirim"))

    def test_report_live_reads_shared_db_when_process_is_paper_only(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "paper.db")
            paper = PaperEngine(db_path, 1000.0, account="PaperA")
            live = PaperEngine(db_path, 1000.0, account="LIVE LiveA")
            try:
                live.open_position("btc-updown-5m-111", "Up", 0.50, 10.0)
                live.settle("btc-updown-5m-111", "Up")
                tg = QuietTelegram()
                bot = Bot(
                    Config(db_path=db_path),
                    feed=MockFeed(),
                    tg=tg,
                    runtimes=[
                        StrategyRuntime(
                            StrategySpec("PaperA", 20, 2.0, "breakout", 0.60), paper
                        )
                    ],
                    market_fn=lambda slug: make_market(),
                    odds=MockOdds({"Up": 0.55, "Down": 0.45}),
                )
                bot.tg.incoming.append((tg.chat_id, "/report live"))
                bot.handle_commands()
                self.assertEqual(len(tg.documents), 1)
                filename, content, _ = tg.documents[0]
                self.assertTrue(filename.startswith("report-live-"))
                self.assertIn("LIVE LiveA", content)
                self.assertIn("btc-updown-5m-111", content)
                self.assertNotIn("PaperA", content)
            finally:
                paper.close()
                live.close()

    def test_report_contains_open_position_and_times(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        bot.tick()
        filename, content, _ = build_report(
            bot.cfg, bot.runtimes, scope="paper", now=int(time.time()), spec_label=lambda s: s.name
        )
        self.assertTrue(filename.startswith("report-paper-"))
        self.assertIn("Posisi Terbuka (1)", content)
        self.assertIn(market.slug, content)
        self.assertIn("Entry (WIB)", content)
        self.assertIn("Solved (WIB)", content)


class TestLiveFastPathAndBackground(unittest.TestCase):
    def test_live_uses_ws_snapshot_and_global_cap(self):
        class SnapshotOdds(MockOdds):
            def __init__(self, asks, snapshot):
                super().__init__(asks)
                self.snapshot = snapshot

            def book_snapshot(self, token_id, max_price=None, max_age=None):
                return self.snapshot

        class RecordingLive(FakeLiveEngine):
            def __init__(self):
                super().__init__("LIVE")
                self.strategy = "Fast"
                self.calls = []

            def open_position(self, *args, **kwargs):
                self.calls.append((args, kwargs))
                return super().open_position(*args, **kwargs)

        market = make_market()
        runtime = StrategyRuntime(
            StrategySpec("Fast", 20, 2.0, "breakout", 1.01), RecordingLive()
        )
        tg = QuietTelegram()
        bot = Bot(
            Config(
                paper_latency_seconds=0.0,
                entry_filters=EntryFilters(min_price=0.35, max_price=0.90),
                live_book_max_age_seconds=2.0,
            ),
            feed=MockFeed(),
            tg=tg,
            runtimes=[runtime],
            market_fn=lambda slug: market,
            odds=SnapshotOdds({"Up": 0.55, "Down": 0.45}, (0.55, 0.001, 100.0)),
        )
        bot.tick()
        self.assertEqual(len(runtime.engine.calls), 1)
        _args, kwargs = runtime.engine.calls[0]
        self.assertEqual(kwargs["snapshot"], (0.55, 0.001, 100.0))
        self.assertEqual(kwargs["max_price"], 0.90)
        self.assertEqual(kwargs["tick"], 0.001)

    def test_live_ws_snapshot_above_cap_is_rejected(self):
        class SnapshotOdds(MockOdds):
            def book_snapshot(self, token_id, max_price=None, max_age=None):
                return (0.95, 0.001, 100.0)

        class RecordingLive(FakeLiveEngine):
            def __init__(self):
                super().__init__("LIVE")
                self.strategy = "Fast"
                self.calls = []

            def open_position(self, *args, **kwargs):
                self.calls.append((args, kwargs))
                return super().open_position(*args, **kwargs)

        market = make_market()
        runtime = StrategyRuntime(
            StrategySpec("Fast", 20, 2.0, "breakout", 1.01), RecordingLive()
        )
        bot = Bot(
            Config(
                paper_latency_seconds=0.0,
                entry_filters=EntryFilters(min_price=0.35, max_price=0.90),
            ),
            feed=MockFeed(),
            tg=QuietTelegram(),
            runtimes=[runtime],
            market_fn=lambda slug: market,
            odds=SnapshotOdds({"Up": 0.55, "Down": 0.45}),
        )
        bot.tick()
        self.assertEqual(runtime.engine.calls, [])
        self.assertIsNone(runtime.engine.position_for(market.slug))

    def test_background_worker_offloads_notify_and_redeem(self):
        class SlowRedeem(FakeLiveEngine):
            def redeem(self, market, dry_run=False):
                time.sleep(0.2)
                self.redeemed.append(market.slug)
                return {"status": "nothing-to-redeem"}

        market = make_market()
        runtime = StrategyRuntime(
            StrategySpec("LiveSlow", 20, 2.0, "breakout", 0.60), SlowRedeem("LIVE")
        )
        tg = QuietTelegram()
        bot = Bot(
            Config(),
            feed=MockFeed(),
            tg=tg,
            runtimes=[runtime],
            market_fn=lambda slug: market,
            odds=MockOdds({"Up": 0.55, "Down": 0.45}),
        )
        bot.start_background()
        try:
            t0 = time.perf_counter()
            bot.notify("halo entry", "entry")
            self.assertLess(time.perf_counter() - t0, 0.1)
            self.assertTrue(bot.flush_background(2.0))
            self.assertIn("halo entry", tg.messages)

            t0 = time.perf_counter()
            bot._maybe_redeem(runtime, market)
            self.assertLess(time.perf_counter() - t0, 0.1)
            self.assertTrue(bot.flush_background(2.0))
            self.assertEqual(runtime.engine.redeemed, [market.slug])
        finally:
            bot.stop_background()

    def test_shared_live_report_counts_account_once(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "paper.db")
            e1 = PaperEngine(db_path, 1000.0, account="LIVE", strategy="BB")
            e2 = PaperEngine(db_path, 1000.0, account="LIVE", strategy="SQ")
            try:
                e1.open_position("m1", "Up", 0.50, 10.0)
                e1.settle("m1", "Up")
                e2.open_position("m2", "Up", 0.50, 10.0)
                e2.settle("m2", "Up")
                runtimes = [
                    StrategyRuntime(StrategySpec("BB", 20, 2.0, "breakout", 1.01), e1),
                    StrategyRuntime(StrategySpec("SQ", 20, 2.0, "breakout", 1.01), e2),
                ]
                result = build_report(
                    Config(db_path=db_path), runtimes, scope="live",
                    spec_label=lambda s: s.name,
                )
                self.assertIsNotNone(result)
                _filename, content, caption = result
                self.assertIn("## Akun: LIVE", content)
                self.assertIn("1 akun · 2 strategi/buku", content)
                self.assertIn("### Statistik per Strategi", content)
                self.assertIn("### Strategi: BB", content)
                self.assertIn("### Strategi: SQ", content)
                self.assertIn("$1,020.00", content)
                self.assertNotIn("$2,040.00", content)
                self.assertIn("1 akun", caption)
            finally:
                e1.close()
                e2.close()

    def test_report_shared_live_from_paper_only_process(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "paper.db")
            live1 = PaperEngine(db_path, 1000.0, account="LIVE", strategy="BB")
            live2 = PaperEngine(db_path, 1000.0, account="LIVE", strategy="SQ")
            paper = PaperEngine(db_path, 1000.0, account="PaperA")
            try:
                live1.open_position("m1", "Up", 0.50, 10.0)
                live1.settle("m1", "Up")
                live2.open_position("m2", "Up", 0.50, 10.0)
                live2.settle("m2", "Up")
                tg = QuietTelegram()
                bot = Bot(
                    Config(db_path=db_path),
                    feed=MockFeed(),
                    tg=tg,
                    runtimes=[
                        StrategyRuntime(
                            StrategySpec("PaperA", 20, 2.0, "breakout", 0.60), paper
                        )
                    ],
                    market_fn=lambda slug: make_market(),
                    odds=MockOdds({"Up": 0.55, "Down": 0.45}),
                )
                bot.tg.incoming.append((tg.chat_id, "/report live"))
                bot.handle_commands()
                self.assertEqual(len(tg.documents), 1)
                _filename, content, _caption = tg.documents[0]
                self.assertIn("## Akun: LIVE", content)
                self.assertIn("### Strategi: BB", content)
                self.assertIn("### Strategi: SQ", content)
                self.assertNotIn("PaperA", content)
            finally:
                live1.close()
                live2.close()
                paper.close()


if __name__ == "__main__":
    unittest.main()
