# BTC Up/Down 5m · Paper Trading Bot

Bot **paper trading** untuk market *Bitcoin Up or Down 5 menit* di Polymarket.
Data dari **API publik gratis tanpa API key**, sinyal memakai **Bollinger Band /
RSI**, dan semua aktivitas dikirim ke **Telegram**.

> Paper only: tidak ada order uang nyata, private key, atau transaksi on-chain.
> Semua posisi dicatat di ledger SQLite lokal.

## Fitur

- **WebSocket sebagai sumber data utama**
  - Harga BTC 1m: WebSocket Binance (`btcusdt@kline_1m`), fallback REST
    Binance → OKX → Coinbase.
  - Odds Up/Down: WebSocket CLOB Polymarket, fallback REST order book / Gamma.
  - Reconnect otomatis dengan exponential backoff.
- **Market 5m** dari Polymarket Gamma lewat slug deterministik
  `btc-updown-5m-<epoch aligned 300s>` (termasuk market yang sudah tutup untuk
  settlement).
- **Multi-strategi & multi-akun**: satu akun paper per strategi, saldo dan
  statistik terpisah. Tiap strategi bisa diaktifkan/dinonaktifkan dari Telegram
  (`/strategy on|off <nama>`) dan tersimpan di `config.yaml`.
- **Paper account seperti akun asli**: kas berkurang saat entry (stake + fee),
  shares, payout $1/share, fee taker resmi Polymarket, exposure/equity, dan
  riwayat per hari.
- **Settlement** dari hasil resmi Gamma, fallback spot (harga akhir vs pembuka).
- **Integrasi live (opt-in)**: adapter resmi `py-clob-client`, order FOK, dengan
  guardrail stake, rugi harian, dan jumlah posisi. Default **mati**. Redeem
  kemenangan on-chain bisa otomatis (`live.auto_redeem`, khusus wallet EOA).
- **Telegram (HTML + emoji)**: alert entry/skip/settle/signal/error, ringkasan
  harian, dan command interaktif.
- **Library-friendly**: komponen `feed`, `odds`, `engine`, `notifier` bisa
  di-inject untuk integrasi atau backtest.
- **Backtest** historis dengan banyak varian dan walk-forward.

## Strategi yang tersedia

Setiap strategi berjalan di akun paper sendiri dan hanya boleh punya **1 posisi
per market**. Semua keputusan memakai candle 1m yang sudah **closed**, lalu
difilter `max_price` (odds ask maksimum; `1.01` = tanpa batas).

### Berbasis Bollinger Band

| Mode | Entry | Parameter |
|---|---|---|
| `breakout` | close > upper band → **UP**; close < lower → **DOWN** | `period`, `mult`, `max_price` |
| `reversal` | kebalikannya (close > upper → DOWN, close < lower → UP) | `period`, `mult` |
| `bb-rsi-confirm` | breakout **dikonfirmasi** RSI ekstrem searah (upper + RSI ≥ high → UP; lower + RSI ≤ low → DOWN) | `period`, `mult`, `rsi_period`, `low`, `high` |
| `bb-rsi-early` | breakout yang **belum overextended** (upper + RSI < high → UP; lower + RSI > low → DOWN) | sama |
| `bb-rsi-fade` | breakout saat RSI ekstrem → ambil arah **lawan** | sama |
| `rsi-band-rev` | ekstrem ganda: RSI ≤ low **dan** close ≤ lower → UP; RSI ≥ high **dan** close ≥ upper → DOWN | sama |

### Berbasis RSI

| Mode | Entry | Parameter |
|---|---|---|
| `rsi-momentum` | RSI ≥ high → **UP**; RSI ≤ low → **DOWN** | `rsi_period`, `low`, `high` |
| `rsi-reversal` | RSI ≤ low → **UP**; RSI ≥ high → **DOWN** | `rsi_period`, `low`, `high` |

### Selalu-entry / mengikuti arah

| Mode | Entry | Parameter |
|---|---|---|
| `follow` | ikut arah candle terakhir (close ≥ sebelumnya → UP) | - |
| `fade` | lawan arah candle terakhir | - |
| `always-up` / `always-down` | selalu sisi tersebut | - |

### Indikator lain

| Mode | Entry | Parameter |
|---|---|---|
| `ema-cross` | EMA(period/2) > EMA(period) → **UP**, selain itu DOWN | `period` |
| `roc-mom` | Rate of Change(period) > 0 → **UP**, < 0 → DOWN | `period` |

### Yang aktif sekarang

`config.yaml` menjalankan 2 strategi terbaik dari riset (momentum + harga entry
murah):

- **`BB20x2 60c`** - `breakout`, BB 20 / 2σ, max odds 60¢.
- **`RSI5 mom 60c`** - `rsi-momentum`, RSI 5, threshold 30/70, max odds 60¢.

Temuan riset (24-48 jam data historis): semua varian **momentum/continuation**
konsisten positif, sedangkan **reversal** (BB reversal, RSI reversal, fade,
RSI band reversal) konsisten rugi. Filter odds ≤60¢ menaikkan ROI per trade.

### Format `strategies` di `config.yaml`

```yaml
strategies:
  - name: BB20x2 60c
    mode: breakout      # lihat tabel mode di atas
    period: 20          # periode Bollinger / EMA / ROC
    mult: 2.0           # multiplier standar deviasi (Bollinger)
    max_price: 0.60     # odds ask maksimum (1.01 = tanpa batas)
    low: 30             # opsional: threshold RSI oversold
    high: 70            # opsional: threshold RSI overbought
    rsi_period: 5       # opsional: periode RSI
```

## Struktur proyek

```
btc-updown-paper/
├── pyproject.toml              # metadata + entry point CLI
├── requirements.txt            # websockets + pyyaml
├── config.yaml                 # semua setting bot (bisa diubah via /set)
├── .env.example                # hanya rahasia: token Telegram, akun live
├── README.md
├── data/                       # runtime: paper.db + bot.log (gitignored)
├── deploy/                     # systemd unit + logrotate config
├── src/
│   └── btc_updown/
│       ├── __main__.py         # python -m btc_updown
│       ├── cli.py              # argparse, mode mock/once/test-telegram
│       ├── bot.py              # orkestrasi: market, sinyal, entry, settle
│       ├── backtest.py         # backtest historis + varian + walk-forward
│       ├── config.py           # loader config.yaml + .env
│       ├── models.py           # Candle, Market
│       ├── indicators.py       # SMA, Bollinger, RSI, EMA, ROC
│       ├── strategy.py         # semua aturan entry
│       ├── engine.py           # ledger paper SQLite (multi-akun)
│       ├── live.py             # eksekusi live py-clob-client + guardrail
│       ├── redeem.py           # redeem on-chain kemenangan (Polygon)
│       ├── feeds/              # http, price (WS/REST), polymarket (WS/REST)
│       └── notify/             # telegram (alert + command)
└── tests/                      # 115 unit test (unittest), tanpa network
```

## Instalasi

```bash
cd btc-updown-paper
python3 -m venv .venv
.venv/bin/pip install -e .        # atau: pip install -r requirements.txt
cp .env.example .env             # isi TELEGRAM_BOT_TOKEN / CHAT_ID
```

Python 3.10+. Dependency: `websockets` (WebSocket; tanpa itu fallback REST) dan
`pyyaml` (config.yaml).

## Menjalankan

```bash
.venv/bin/python -m btc_updown            # bot jalan terus
.venv/bin/python -m btc_updown --once --verbose
.venv/bin/python -m btc_updown --mock     # simulasi 2 akun tanpa network
.venv/bin/python -m btc_updown --test-telegram
.venv/bin/python -m btc_updown --no-telegram
.venv/bin/python -m btc_updown --config /path/config.yaml
```

Test:

```bash
python3 -m unittest discover -s tests -t . -v
```

## Backtest

```bash
.venv/bin/python -m btc_updown.backtest --hours 24 --preset all --cache data/market_cache.json
.venv/bin/python -m btc_updown.backtest --hours 72 --preset all --walk-forward --train-hours 12 --test-hours 12
```

- `--preset`: `default`, `rsi`, `rsi-bb`, `extra` (EMA/ROC), `research` (volume/volatility regime), `all`.
- `--cache`: simpan data market ke JSON agar iterasi varian berikutnya cepat.
- `--walk-forward`: pilih parameter di train, ukur di test (out-of-sample) + baseline always-UP.
- Kolom **Edge** = `win% − avg odds`; **PF** = profit factor; **DD** = max drawdown.

Catatan: odds historis adalah harga mid/trade (bukan ask penuh), jadi hasil
backtest cenderung optimistis dibanding bot live yang memakai ask order book.

## Konfigurasi

Dua file, dipisah jelas:

- **`config.yaml`** - semua setting bot. Bisa diubah dari Telegram dengan
  `/set <key> <value>` (komentar dan isi lain file tetap dipertahankan).
- **`.env`** - hanya rahasia & identitas: `TELEGRAM_BOT_TOKEN`,
  `TELEGRAM_CHAT_ID`, dan akun live nanti (`LIVE_*`).

| Key `config.yaml` | Default | Arti |
|---|---|---|
| `paper.start_balance` | `1000` | Modal awal tiap akun paper |
| `paper.stake` | `10` | Taruhan per entry (`/set stake`) |
| `paper.fee_model` / `paper.fee_rate` | `taker` / `0.05` | Fee taker resmi Polymarket (BTC 5m/15m): `fee = shares × rate × p × (1−p)` |
| `paper.fee_bps` | `0` | Fee flat, hanya jika `fee_model: bps` |
| `paper.settle_fee_bps` / `paper.slippage_bps` | `0` / `0` | Fee settle & slippage (Polymarket tidak memungut fee settle) |
| `paper.db_path` | `data/paper.db` | Ledger SQLite |
| `strategies` | 2 strategi | Daftar strategi (satu akun per item) |
| `trading.entry_cutoff_seconds` | `30` | Jangan entry sedekat ini ke akhir market (`/set cutoff`) |
| `trading.settle_fallback_seconds` | `600` | Tunggu sebelum settle fallback |
| `trading.paper_fallback` | `true` | Akun paper boleh settle pakai spot kalau Gamma telat (live selalu menunggu resmi) |
| `market.price_provider` | `binance` | Provider harga utama |
| `market.prefer_websocket` | `true` | Pakai WS kalau tersedia |
| `market.ws_stale_seconds` | `90` | Stream dianggap basi → refresh REST |
| `runtime.poll_seconds` | `5` | Interval loop (`/set poll`) |
| `runtime.candle_limit` | `120` | Jumlah candle |
| `notifications.level` | `all` | Level notifikasi (`/notify`) |
| `notifications.skip_alerts` | `digest` | `digest`, `each`, atau `off` (`/set skip_alerts`) |
| `notifications.signal_alerts` | `false` | Alert tiap sinyal (`/signal on`) |
| `notifications.daily_summary` | `true` | Ringkasan harian (`/set daily_summary on`) |
| `notifications.daily_summary_hour` | `0` | Jam UTC ringkasan (`/set daily_summary_hour 3`) |
| `live.enabled` | `false` | Aktifkan eksekusi live (butuh credential + `--live`) |
| `live.max_stake` | `5` | Maksimum USDC per order live |
| `live.max_daily_loss` | `25` | Blok entry kalau rugi harian tercapai |
| `live.max_open_positions` | `2` | Maksimum posisi live yang terbuka |
| `live.signature_type` | `0` | `0`=EOA, `1`=email/magic, `2`=browser wallet |
| `live.auto_redeem` | `false` | Redeem otomatis kemenangan on-chain (khusus EOA) |

## Command Telegram

| Command | Fungsi |
|---|---|
| `/help` | Daftar semua command (dikelompokkan) |
| `/status` | Status bot, market, uptime, semua akun |
| `/market` | Detail market sekarang: harga BTC, Bollinger, odds Up/Down |
| `/balance` | Saldo, ROI, PF, win-rate, streak per akun |
| `/pnl` | Profit/loss, drawdown, trade terbaik/terburuk per akun |
| `/daily [n]` | PnL harian `n` hari terakhir (default 7) + statistik |
| `/leaderboard` | Ranking semua akun berdasarkan PnL (alias `/lb`) |
| `/history` | Trade terakhir yang selesai per akun |
| `/positions` | Posisi terakhir per akun |
| `/reconcile` | Cocokkan shares on-chain vs ledger live (butuh redeem aktif) |
| `/strategy` | Strategi aktif & parameternya |
| `/strategy on\|off <nama>` | Aktifkan/nonaktifkan satu strategi (tersimpan di config) |
| `/settings` | Konfigurasi aktif |
| `/set <key> <value>` | Ubah setting (stake, poll, cutoff, skip_alerts, notify, signal, daily_summary, daily_summary_hour) |
| `/notify [level]` | Level notifikasi: `all`, `trades`, `errors`, `off` |
| `/signal [on\|off]` | Alert sinyal on/off + status sinyal sekarang |
| `/pause` | Berhenti buka posisi baru (posisi lama tetap settle) |
| `/resume` | Lanjut setelah pause |

Untuk menghentikan bot: `Ctrl+C` di terminal atau `sudo systemctl stop btc-updown-paper`
(sengaja tidak ada `/stop` dari Telegram). Chat id dideteksi otomatis dari pesan
terakhir yang masuk; kirim `/start` sekali ke bot.

## Persistensi

Semua akun, saldo, posisi, dan riwayat tersimpan di `data/paper.db` (SQLite).
Restart/stop tidak me-reset apa pun: akun yang sudah ada dilanjutkan, posisi
OPEN tetap OPEN dan disettle saat market selesai. Log bot ada di `data/bot.log`.
Untuk mulai dari nol, hentikan bot lalu hapus `data/paper.db`.

## Deploy sebagai service

File siap pakai ada di `deploy/` (asumsi proyek di `/opt/btc-updown-paper`):

```bash
sudo cp -r btc-updown-paper /opt/
cd /opt/btc-updown-paper && python3 -m venv .venv && .venv/bin/pip install -e .
sudo cp deploy/btc-updown-paper.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now btc-updown-paper
sudo journalctl -u btc-updown-paper -f     # atau tail -f data/bot.log
```

Service memakai `Restart=always`. Logrotate (`deploy/btc-updown-paper.logrotate`)
merotasi `data/bot.log` harian, menyimpan 14 file terkompresi:

```bash
sudo cp deploy/btc-updown-paper.logrotate /etc/logrotate.d/btc-updown-paper
```

## Alur data

```
tiap POLL_SECONDS:
  Telegram commands ──► pause / resume / set / notify / signal / daily / ...
  settle posisi OPEN ──► Gamma resolved? ──► engine.settle ──► alert
  market sekarang   ──► Gamma /markets?slug=btc-updown-5m-<ts>
       └─► CLOB WS subscribe token Up/Down (odds real-time)
  candle BTC 1m     ──► Binance WS ──(stale/putus)──► REST Binance/OKX/Coinbase
  tiap strategi     ──► sinyal (BB / RSI / follow / ...) ──► odds ≤ max_price?
       └─► buka posisi paper ──► alert Telegram
```

## Integrasi sebagai library

```python
from btc_updown.bot import Bot
from btc_updown.config import load_config

bot = Bot(load_config("config.yaml"))
bot.run()                     # atau bot.tick() satu siklus

# Inject komponen sendiri (backtest / data lain / notifier lain):
# Bot(cfg, feed=..., odds=..., tg=..., runtimes=..., market_fn=..., verbose=True)
```

Kontrak komponen:

- `feed`: `closed_candles(limit)`, `get_candles(limit)`, `stop()`
- `odds`: `update_market(market)`, `entry_ask(market, side) -> (harga, sumber)`, `stop()`
- `tg`: `send(text)`, `poll() -> [(chat_id, text)]`, opsional `set_commands`, `start_listener`, `stop_listener`, `drain`
- `engine`: `PaperEngine` (`open_position`, `settle`, `stats`, `daily_stats`, ...)

## Live trading (opt-in) - tutorial lengkap

Default **mati**. Bot tidak akan pernah mengirim order nyata tanpa
`live.enabled: true` **dan** flag `--live`.

### Quickstart pemula (EOA / private key biasa)

```bash
# 1) isi LIVE_PRIVATE_KEY (wallet khusus, saldo kecil) di .env
# 2) set live.enabled: true di config.yaml
python -m btc_updown --live-setup   # cek wallet + saldo + approve USDC
python -m btc_updown --live         # mulai trading
```

Approval USDC dilakukan otomatis (jumlahnya dibatasi, default
`max(25, max_stake x 20)` USDC). Kalau allowance habis saat bot berjalan, bot
meng-approve ulang otomatis sebelum order berikutnya - tanpa restart.
`--live` juga otomatis menyiapkan approval kalau belum ada.

> ⚠️ **Risiko**: trading live memakai uang nyata. Kode live belum bisa diuji
> penuh di lingkungan tanpa dana, jadi wajib diuji dulu dengan stake minimum.
> Jangan pernah memakai wallet utama.

### 0. Prasyarat
- Wallet **khusus bot** (bukan wallet utama) di **Polygon**.
- **USDC** di Polygon (kontrak collateral Polymarket).
- `py-clob-client` terpasang: `pip install py-clob-client`.
- Paham bahwa semua kemenangan tetap berupa shares sampai di-redeem.

### 1. Siapkan wallet
1. Buat wallet baru (mis. lewat OKX/MetaMask/Rabby) atau `python -c "from eth_account import Account; a=Account.create(); print(a.address, a.key.hex())"` lalu simpan seed-nya offline dengan aman.
2. Catat **alamat** dan **private key** wallet itu. Private key hanya untuk `.env` di servermu - jangan pernah kirim ke chat/mana pun.

### 2. Isi USDC di Polygon
1. Kirim USDC ke alamat wallet tersebut (jaringan **Polygon**, bukan Ethereum).
2. Simpan sedikit **POL** untuk gas (dibutuhkan untuk redeem on-chain).

### 3. Approval USDC (otomatis)
Order di CLOB butuh allowance USDC ke exchange Polymarket. Bot mengurus ini:

- `--live-setup` (atau `--live` pertama) mengirim transaksi `approve` USDC ke
  exchange, menunggu konfirmasi, lalu menampilkan allowance terbaru.
- Jumlah approval dibatasi (bukan unlimited) agar risiko wallet kecil.
- Untuk proxy wallet (`signature_type` 1/2), bot memakai endpoint resmi CLOB
  untuk menyegarkan allowance (butuh relayer/builder credentials).

### 4. Isi `.env`
```bash
TELEGRAM_BOT_TOKEN=...
TELEGRAM_CHAT_ID=...

# Wallet khusus bot
LIVE_PRIVATE_KEY=...
# Opsional - kalau kosong, bot men-derive API key sendiri:
LIVE_API_KEY=
LIVE_API_SECRET=
LIVE_API_PASSPHRASE=
# Alamat wallet yang memegang dana (proxy wallet untuk signature_type 1/2):
LIVE_FUNDER=
# RPC Polygon untuk redeem:
POLYGON_RPC_URL=https://polygon-bor-rpc.publicnode.com
POLYGON_RPC_URL_2=https://polygon.drpc.org  # opsional: endpoint cadangan
```
Jangan commit `.env` (sudah di-gitignore) dan set permission: `chmod 600 .env`.

### 5. Jenis wallet (`live.signature_type`)
| Nilai | Wallet | Posisi dipegang oleh | Redeem otomatis |
|---|---|---|---|
| `0` | EOA / private key biasa | wallet kamu sendiri | ✅ didukung |
| `1` | Email / Magic | proxy wallet | ❌ butuh relayer Polymarket |
| `2` | Browser wallet | proxy wallet | ❌ butuh relayer Polymarket |

Untuk pemula: **pakai `0`** dengan wallet khusus yang didanai langsung.
Proxy wallet (`1`/`2`) bisa redeem lewat relayer Polymarket, tetapi butuh
**builder credentials** (`BUILDER_API_KEY/SECRET/PASSPHRASE`) dan `LIVE_FUNDER`.

### 6. Atur limit di `config.yaml`
```yaml
live:
  enabled: true
  max_stake: 1          # mulai kecil!
  max_daily_loss: 5
  max_open_positions: 1
  signature_type: 0
  auto_redeem: false     # nyalakan setelah yakin
```

### 7. Preflight (tidak mengirim order)
```bash
python -m btc_updown --live-check
```
Ini menampilkan alamat wallet dan saldo USDC, serta mengirim hasilnya ke Telegram. Kalau muncul `⛔ live error`, credential belum benar.

### 8. Jalankan live
```bash
python -m btc_updown --live
```
Bot akan: preflight → alert "LIVE TRADING AKTIF" → jalankan strategi dengan akun
`LIVE <nama strategi>` → order FOK (isi atau batal) lewat CLOB.

### 9. Redeem otomatis (opsional)
Set `live.auto_redeem: true` **setelah** yakin:
- Setiap market live disettle, bot mengecek saldo share on-chain dan memanggil
  `ConditionalTokens.redeemPositions(...)`, sehingga USDC kembali ke wallet.
- `signature_type: 0` (EOA): transaksi langsung dari wallet.
  `signature_type: 1/2` (proxy/safe): dikirim lewat relayer Polymarket -
  butuh builder credentials.
- Butuh POL untuk gas; kalau tidak ada POL, redeem gagal dan bot memberi alert.
- Tanpa fitur ini, kemenangan tetap sebagai shares sampai kamu redeem manual.
- Akun live **tidak** memakai fallback spot: posisi menunggu resolusi resmi
  Gamma. Redeem yang gagal (mis. RPC down) dicoba ulang otomatis dengan
  backoff, bukan menyerah sekali gagal.

### 10. Menghentikan & memantau
- `/pause` di Telegram = berhenti buka posisi baru (posisi lama tetap settle).
- `/resume` = lanjut.
- Berhenti total: `Ctrl+C` atau `sudo systemctl stop btc-updown-paper`.
- Pantau `/balance`, `/pnl`, `/daily`, dan alert settle/redeem.

### Checklist sebelum menaikkan stake
- [ ] Berjalan minimal beberapa hari dengan stake minimum.
- [ ] Fill rate & harga entry sesuai ekspektasi (bandingkan dengan paper).
- [ ] Tidak ada order ditolak / redeem gagal.
- [ ] Saldo on-chain cocok dengan ledger bot.
- [ ] Baru naikkan `max_stake` bertahap.

## Kontrak & alamat (Polygon, chain id 137)

| Kontrak | Alamat |
|---|---|
| USDC.e (collateral Polymarket) | `0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174` |
| Conditional Tokens (CTF) | `0x4D97DCd97eC945f40cF65F87097ACe5EA0476045` |
| Exchange (CLOB) | `0x4bFb41d5B3570DeFd03C39a9A4D8dE6Bd8B8982E` |

Nilai ini dipakai bot (`redeem.py`, `live.py`) dan diambil dari konfigurasi resmi
`py-clob-client` (`get_collateral_address`, `get_conditional_address`,
`get_exchange_address`).

> ⚠️ Polymarket memakai **USDC.e** (`0x2791...`), bukan USDC native Polygon.
> Kirim USDC.e ke wallet bot; kalau sudah terlanjur punya USDC native, tukar
> dulu (lewat web Polymarket atau DEX).

## FAQ

**Spek VPS minimum?** 1 vCPU, 512 MB RAM (1 GB lebih nyaman), disk 5-10 GB,
Linux dengan Python 3.10+, dan koneksi keluar saja (tidak perlu port terbuka).
Bot ringan (~100-200 MB RAM, CPU hampir idle); pemakaian disk terbesar ada di
venv `py-clob-client` (~300-500 MB); DB SQLite dan log kecil (log di-rotate).
Untuk 24/7, pilih lokasi VPS yang tidak ter-geoblock Polymarket.

**Bisa 1 akun menjalankan 2 strategi?** Bisa secara teknis, tapi tidak
disarankan: `positions` unik per `(akun, market)`, jadi dua strategi di akun yang
sama akan saling memblokir entry di market yang sama, dan statistik PnL/win-rate
tercampur sehingga tidak bisa dibandingkan. Desain bot ini sengaja **1 akun per
strategi** agar tiap strategi punya saldo, riwayat, dan metrik sendiri.

## Catatan & asumsi

- **Paper only** - tidak ada jalur uang nyata di kode ini.
- Harga entry memakai **ask** (harga beli sebenarnya), bukan mid price.
- Fee mengikuti formula resmi Polymarket (`shares × rate × p × (1−p)`, taker
  only); tidak ada fee saat settle.
- Bollinger/RSI memakai harga spot Binance/USDT, bukan oracle Chainlink yang
  dipakai resolusi - ini pendekatan strategi, bukan replikasi resolusi.
- Fallback settlement (harga akhir vs pembuka) hanyalah perkiraan.
- Profitabilitas tidak dijamin; ini alat eksperimen paper trading.
