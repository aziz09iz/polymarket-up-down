"""Command line interface: ``python -m btc_updown`` atau ``btc-updown-paper``."""

import argparse
import os
import time

from .bot import Bot, StrategyRuntime, money
from .config import load_config
from .engine import PaperEngine
from .feeds.price import Candle
from .models import Market
from .notify.telegram import Telegram
from .strategy import StrategySpec


class ConsoleTelegram:
    """Pengganti Telegram untuk mode mock (tanpa network)."""

    enabled = True
    chat_id = "console"

    def send(self, text: str) -> bool:
        print("[TELEGRAM]", text.replace("\n", "\n           "))
        return True

    def poll(self):
        return []


class MockFeed:
    def __init__(self):
        closes = [100.0 + (0.2 if i % 2 else -0.2) for i in range(24)] + [105.0]
        now = int(time.time())
        self.candles = [
            Candle(now - 60 * (len(closes) - i), c, c, c, c) for i, c in enumerate(closes)
        ]

    def get_candles(self, limit: int = 120):
        return self.candles

    def closed_candles(self, limit: int = 120):
        return self.candles

    websocket_active = False

    def stop(self) -> None:
        pass


class MockOdds:
    websocket_active = False

    def __init__(self, asks: dict[str, float]):
        self.asks = asks

    def update_market(self, market: Market) -> None:
        pass

    def entry_ask(self, market: Market, side: str):
        return self.asks[side], "mock"

    def stop(self) -> None:
        pass


MOCK_SPECS = (
    StrategySpec("BB20x2 60c", 20, 2.0, "breakout", 0.60),
    StrategySpec("BB20x2 no-limit", 20, 2.0, "breakout", 1.01),
)


def run_mock(cfg) -> None:
    print("== MOCK: simulasi 2 akun paper (tanpa network) ==")
    now = int(time.time())
    market = Market(
        slug="btc-updown-5m-mock",
        question="Bitcoin Up or Down - mock",
        outcomes=["Up", "Down"],
        token_ids=["1", "2"],
        outcome_prices=[0.5, 0.5],
        start_ts=now - 120,
        end_ts=now + 180,
        active=True,
    )
    runtimes = [
        StrategyRuntime(spec, PaperEngine(":memory:", cfg.start_balance, account=spec.name))
        for spec in MOCK_SPECS
    ]
    bot = Bot(
        cfg,
        feed=MockFeed(),
        tg=ConsoleTelegram(),
        runtimes=runtimes,
        market_fn=lambda slug: market,
        odds=MockOdds({"Up": 0.55, "Down": 0.45}),
        verbose=True,
    )

    print("\n-- tick 1: sinyal UP, odds 0.55 -> kedua strategi entry --")
    bot.tick()

    print("\n-- tick 2: market selesai, resolved UP -> kedua akun settle --")
    market.end_ts = int(time.time()) - 1
    market.active = False
    market.closed = True
    market.resolved_outcome = "Up"
    bot.tick()

    print("\n-- tick 3: market baru, odds 0.72 -> <=60 skip, no-limit entry --")
    market2 = Market(
        slug="btc-updown-5m-mock2",
        outcomes=["Up", "Down"],
        token_ids=["3", "4"],
        start_ts=int(time.time()) - 30,
        end_ts=int(time.time()) + 270,
        active=True,
    )
    bot.market_fn = lambda slug: market2
    bot.odds = MockOdds({"Up": 0.72, "Down": 0.28})
    bot.tick()

    print("\n== HASIL MOCK ==")
    for runtime in bot.runtimes:
        s = runtime.engine.stats()
        print(
            f"{runtime.spec.name:20s} saldo {money(s['balance'])} · equity {money(s['equity'])} · "
            f"PnL {s['pnl']:+.2f} · W/L {s['wins']}/{s['losses']}"
        )


def run_live(cfg, tg, args) -> int:
    """Preflight / eksekusi live dengan guardrail."""
    if not cfg.live_enabled:
        print("⛔ live.enabled masih false di config.yaml - aktifkan dulu.")
        return 2
    from .live import LiveBroker, LiveEngine, LiveError, LiveLimits

    limits = LiveLimits(
        cfg.live_max_stake, cfg.live_max_daily_loss, cfg.live_max_open_positions, cfg.live_signature_type
    )
    try:
        broker = LiveBroker(limits)
        info = broker.preflight()
    except LiveError as exc:
        print(f"⛔ live error: {exc}")
        return 1

    print(
        f"live preflight: address={info['address']} saldo={info['collateral_usdc']:.2f} USDC "
        f"allowance={info.get('allowance_usdc')} max_stake={info['max_stake']:.2f} ready={info['ready']}"
    )
    if args.live_check:
        if tg.enabled:
            tg.send(
                f"✅ <b>Live check</b>\nWallet <code>{info['address']}</code>\n"
                f"Saldo {info['collateral_usdc']:.2f} USDC · max stake {info['max_stake']:.2f}\n"
                f"Allowance: {info.get('allowance_usdc') if info.get('allowance_usdc') is not None else '-'}"
            )
        return 0

    # Siapkan approval USDC otomatis (EOA) kalau allowance belum cukup.
    allowance = info.get("allowance_usdc")
    if allowance is not None and allowance < limits.max_stake:
        print(f"Allowance USDC {allowance:.2f} < max stake {limits.max_stake:g} - menyiapkan approval...")
        try:
            result = broker.ensure_allowance()
        except LiveError as exc:
            print(f"⛔ approval gagal: {exc}")
            return 1
        print(f"approval: {result.get('status')} tx={result.get('tx', '-')}")
        if result.get("status") == "sent":
            current = broker.wait_for_allowance(limits.max_stake)
            print(f"allowance sekarang: {current}")
            if tg.enabled:
                tg.send(
                    f"🔓 <b>Approval USDC disiapkan</b>\n"
                    f"Tx <code>{result.get('tx', '')}</code>\n"
                    f"Allowance: {current}"
                )
        info = broker.preflight()

    if args.live_setup:
        print("✅ Setup selesai (tidak menjalankan trading). Jalankan --live untuk mulai.")
        return 0
    if not info["ready"]:
        print("⛔ akun belum siap (saldo/allowance USDC kurang dari max_stake).")
        return 1

    runtimes = []
    redeemer = None
    if cfg.live_auto_redeem:
        from .redeem import Redeemer

        redeemer = Redeemer(
            signature_type=cfg.live_signature_type,
            funder=os.environ.get("LIVE_FUNDER", ""),
        )
    for spec in cfg.strategy_specs:
        runtimes.append(
            StrategyRuntime(
                spec,
                LiveEngine(
                    broker, cfg.db_path, cfg.start_balance, f"LIVE {spec.name}", limits,
                    redeemer=redeemer, auto_redeem=cfg.live_auto_redeem,
                ),
            )
        )
    bot = Bot(cfg, tg=tg, runtimes=runtimes, verbose=args.verbose)
    bot.log(
        f"mulai LIVE · {len(runtimes)} akun · stake {money(cfg.stake)} "
        f"(max {limits.max_stake:g}) · max loss harian {limits.max_daily_loss:g}"
    )
    tg.send(
        "🚨 <b>LIVE TRADING AKTIF</b>\n"
        f"Stake {money(cfg.stake)} · max {limits.max_stake:g} USDC\n"
        f"Max rugi harian {limits.max_daily_loss:g} USDC\n"
        "Gunakan /pause untuk berhenti buka posisi baru."
    )
    try:
        bot.run()
    except KeyboardInterrupt:
        bot.log("dihentikan")
        bot.shutdown()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="btc-updown-paper",
        description="Paper trading bot BTC Up/Down 5m (Polymarket publik, Bollinger, Telegram)",
    )
    parser.add_argument("--once", action="store_true", help="jalankan satu siklus live lalu keluar")
    parser.add_argument("--mock", action="store_true", help="simulasi lokal tanpa network")
    parser.add_argument("--verbose", action="store_true", help="log detail sinyal")
    parser.add_argument("--no-telegram", action="store_true", help="matikan notifikasi Telegram")
    parser.add_argument("--test-telegram", action="store_true", help="kirim pesan test Telegram lalu keluar")
    parser.add_argument("--live-check", action="store_true", help="cek credential & saldo akun live")
    parser.add_argument("--live-setup", action="store_true", help="siapkan allowance USDC lalu keluar")
    parser.add_argument("--live", action="store_true", help="eksekusi order nyata (butuh live.enabled)")
    parser.add_argument("--config", default="config.yaml", help="path config.yaml")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)

    if args.mock:
        run_mock(cfg)
        return 0

    tg = Telegram("" if args.no_telegram else cfg.telegram_bot_token, cfg.telegram_chat_id)

    if args.live_check or args.live_setup or args.live:
        return run_live(cfg, tg, args)

    if args.test_telegram:
        strategies = " · ".join(s.name for s in cfg.strategy_specs)
        ok = tg.send(
            "🤖 <b>Test</b> dari BTC Up/Down paper bot.\n"
            f"💰 Saldo awal {money(cfg.start_balance)} · stake {money(cfg.stake)}\n"
            f"🧠 Strategi: {strategies}"
        )
        print("Pesan test terkirim." if ok else "Telegram tidak dikonfigurasi atau gagal.")
        return 0 if ok else 1

    bot = Bot(cfg, tg=tg, verbose=args.verbose, settings_path=args.config)
    bot.log(
        f"mulai · paper only · {len(bot.runtimes)} akun · stake {money(cfg.stake)} · "
        f"strategi: {', '.join(f'{r.spec.name} ({r.spec.max_price:.2f})' for r in bot.runtimes)} · "
        f"websocket={cfg.prefer_websocket} · telegram={'on' if tg.enabled else 'off'}"
    )
    try:
        bot.run(max_ticks=1 if args.once else None)
    except KeyboardInterrupt:
        bot.log("dihentikan")
        bot.shutdown()
    return 0
