# BTC Up/Down 5m · Trading Bot

Bot untuk market **Bitcoin Up or Down 5 menit** di Polymarket. Bisa berjalan
sebagai **paper trading** (ledger lokal, tanpa uang) atau **live** lewat SDK
resmi `polymarket-client` dengan Deposit Wallet + relayer. Data market dan harga
memakai API publik gratis; strategi memakai **Bollinger Band / RSI**; semua
aktivitas bisa dikirim ke **Telegram**.

Live memakai uang sungguhan - baca [Live trading](#live-trading-opt-in---tutorial-lengkap)
sebelum mengaktifkannya.

## Fitur

- **WebSocket sebagai sumber data utama**
  - Harga BTC 1m: WebSocket Binance (`btcusdt@kline_1m`), fallback REST
    Binance → OKX → Coinbase.
  - Odds Up/Down: WebSocket CLOB Polymarket, fallback REST order book / Gamma.
  - Reconnect otomatis dengan exponential backoff.
- **Market 5m** dari Polymarket Gamma lewat slug deterministik
  `btc-updown-5m-<epoch aligned 300s>` (termasuk market yang sudah tutup untuk
  settlement).
- **Multi-strategi & multi-akun**: satu akun per strategi, saldo dan statistik
  terpisah. Tiap strategi bisa diaktifkan/dinonaktifkan dari Telegram
  (`/strategy on|off <nama>`) dan tersimpan di `config.yaml`.
- **Akun seperti akun asli**: kas berkurang saat entry (stake + fee), shares,
  payout 1 per share, fee taker resmi Polymarket, exposure/equity, riwayat harian.
- **Settlement** dari hasil resmi Gamma; akun paper boleh memakai fallback spot.
- **Live (opt-in)** via SDK resmi: order market FAK, guardrail stake / rugi
  harian / jumlah posisi, redeem gasless lewat relayer.
- **Telegram (HTML + emoji)**: alert entry/skip/settle/error, ringkasan
  harian, command interaktif, dan menu tombol inline (edit pesan di tempat).
- **Library-friendly**: komponen `feed`, `odds`, `engine`, `notifier` bisa
  di-inject untuk integrasi atau backtest.
- **Backtest** historis dengan banyak varian dan walk-forward.

## Strategi yang tersedia

Setiap strategi berjalan di akun sendiri dan hanya boleh punya **1 posisi per
market**. Semua keputusan memakai candle 1m yang sudah **closed**, lalu difilter
`max_price` (odds ask maksimum; `1.01` = tanpa batas).

### Berbasis Bollinger Band

| Mode | Entry | Parameter |
|---|---|---|
| `breakout` | close > upper band → **UP**; close < lower → **DOWN** | `period`, `mult`, `max_price` |
| `reversal` | kebalikannya (close > upper → DOWN, close < lower → UP) | `period`, `mult` |
| `bb-rsi-confirm` | breakout **dikonfirmasi** RSI ekstrem searah | `period`, `mult`, `rsi_period`, `low`, `high` |
| `bb-rsi-early` | breakout yang **belum overextended** | sama |
| `bb-rsi-fade` | breakout saat RSI ekstrem → ambil arah **lawan** | sama |
| `rsi-band-rev` | ekstrem ganda: RSI ≤ low **dan** close ≤ lower → UP; sebaliknya | sama |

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

`config.yaml` (4 strategi dengan PnL paper positif; 7 strategi lain dihapus 29 Des 2026):

- **`BB-RSI confirm RSI14 nolim`** - `bb-rsi-confirm`, BB 20 / 2σ, RSI 14, tanpa batas odds.
- **`Squeeze20 break nolim`** - `squeeze-break`, BB 20 / 2σ, tanpa batas odds.
- **`ShootingStar Down 60c`** - pola `shooting_star`, max odds 60¢.
- **`BullHarami Up 60c`** - pola `bullish_harami`, max odds 60¢.

Filter entry global di section `trading` (`min_entry_price: 0.35`,
`skip_price_min/max: 0.55/0.65`, `blocked_hours_utc: [16, 17, 18, 19]`,
`pattern_bb_pos_min/max: -0.25/0.0`) memblokir entry yang secara historis rugi.
Semua strategi paper_only; live tetap butuh `--live`.

Bot menjalankan semua strategi yang `enabled: true`. Di live, semua strategi
memakai **satu akun ledger** `LIVE` dengan saldo penuh wallet (tidak dibagi
pro rata); tiap posisi diberi tag `strategy` sehingga PnL, win rate, dan
statistik lain tetap terpisah per strategi. Batas rugi harian dan jumlah posisi
dihitung **gabungan** untuk seluruh wallet.

Temuan riset (24-48 jam data historis): varian **momentum/continuation**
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
    enabled: true
```

## Struktur proyek

```
btc-updown/
├── pyproject.toml              # metadata + entry point CLI
├── requirements.txt            # websockets + pyyaml + polymarket-client
├── config.yaml                 # semua setting bot (bisa diubah via /set)
├── .env.example                # rahasia: Telegram, relayer, owner/session key
├── README.md
├── data/                       # runtime: paper.db + bot.log (gitignored)
├── deploy/                     # systemd unit + logrotate
├── src/
│   └── btc_updown/
│       ├── __main__.py         # python -m btc_updown
│       ├── cli.py              # argparse: mock/once/live/live-check/setup-session
│       ├── bot.py              # orkestrasi: market, sinyal, entry, settle
│       ├── backtest.py         # backtest historis + varian + walk-forward
│       ├── config.py           # loader config.yaml + .env
│       ├── models.py           # Candle, Market
│       ├── indicators.py       # SMA, Bollinger, RSI, EMA, ROC
│       ├── strategy.py         # semua aturan entry
│       ├── engine.py           # ledger SQLite (multi-akun)
│       ├── live.py             # eksekusi live via SDK Polymarket + guardrail
│       ├── feeds/              # http, price (WS/REST), polymarket (WS/REST)
│       └── notify/             # telegram (alert + command)
└── tests/                      # 151 unit test (unittest), tanpa network
```

## Instalasi

```bash
python3 -m venv .venv
.venv/bin/pip install -e .        # atau: pip install -r requirements.txt
cp .env.example .env             # isi TELEGRAM_BOT_TOKEN / CHAT_ID (opsional)
```

Butuh **Python 3.11+** (dibutuhkan `polymarket-client`). Dependency utama:
`websockets` (WebSocket; tanpa itu fallback REST), `pyyaml` (config.yaml), dan
`polymarket-client` (hanya untuk mode live).

## Menjalankan

```bash
.venv/bin/python -m btc_updown                  # bot paper jalan terus
.venv/bin/python -m btc_updown --once --verbose
.venv/bin/python -m btc_updown --mock           # simulasi 2 akun tanpa network
.venv/bin/python -m btc_updown --test-telegram
.venv/bin/python -m btc_updown --no-telegram
.venv/bin/python -m btc_updown --config /path/config.yaml

# live (lihat tutorial di bawah)
.venv/bin/python -m btc_updown --setup-session  # otorisasi session key (sekali)
.venv/bin/python -m btc_updown --live-setup     # approval trading gasless
.venv/bin/python -m btc_updown --live-check     # cek wallet/saldo/allowance
.venv/bin/python -m btc_updown --live           # trading uang nyata
```

Test:

```bash
.venv/bin/python -m pytest -q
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
- **`.env`** - hanya rahasia & identitas: token Telegram, owner/session key,
  relayer API key. Jangan commit `.env` (sudah di-gitignore).

| Key `config.yaml` | Default | Arti |
|---|---|---|
| `paper.start_balance` | `1000` | Modal awal tiap akun baru |
| `paper.stake` | `10` | Taruhan per entry (`/set stake`); live dibatasi `live.max_stake` |
| `paper.fee_model` / `paper.fee_rate` | `taker` / `0.05` | Fee taker resmi Polymarket (BTC 5m/15m): `fee = shares × rate × p × (1−p)` |
| `paper.fee_bps` | `0` | Fee flat, hanya jika `fee_model: bps` |
| `paper.settle_fee_bps` / `paper.slippage_bps` | `0` / `0` | Fee settle & slippage (Polymarket tidak memungut fee settle) |
| `paper.db_path` | `data/paper.db` | Ledger SQLite |
| `strategies` | 2 strategi | Daftar strategi (satu akun per item) |
| `trading.entry_cutoff_seconds` | `30` | Jangan entry sedekat ini ke akhir market (`/set cutoff`) |
| `trading.min_entry_price` | `0` | Batas bawah odds ask entry (config sekarang `0.35`) |
| `trading.max_entry_price` | – | Batas atas odds ask entry (config sekarang `0.90`): blokir entry berisiko asimetris (menang tipis, kalah penuh `-$10`) |
| `trading.skip_price_min` / `skip_price_max` | – | Rentang odds yang dilewati (config sekarang `0.55`–`0.65`) |
| `trading.blocked_hours_utc` | – | Jam UTC yang tidak boleh entry (config sekarang `[16, 17, 18, 19]`) |
| `trading.pattern_bb_pos_min` / `pattern_bb_pos_max` | – | Zona `bb_pos` yang dilewati untuk `candle-pattern` (config sekarang `-0.25`–`0.0`) |
| `trading.settle_fallback_seconds` | `600` | Tunggu sebelum settle fallback |
| `trading.paper_fallback` | `true` | Akun paper boleh settle pakai spot kalau Gamma telat (live selalu menunggu resmi) |
| `market.price_provider` | `binance` | Provider harga utama |
| `market.prefer_websocket` | `true` | Pakai WS kalau tersedia |
| `market.ws_stale_seconds` | `90` | Stream dianggap basi → refresh REST |
| `runtime.poll_seconds` | `5` | Interval loop (`/set poll`) |
| `runtime.candle_limit` | `120` | Jumlah candle |
| `notifications.level` | `all` | Level notifikasi (`/notify`) |
| `notifications.skip_alerts` | `digest` | `digest`, `each`, atau `off` (`/set skip_alerts`) |
| `notifications.daily_summary` | `true` | Ringkasan harian (`/set daily_summary on`) |
| `notifications.daily_summary_hour` | `0` | Jam UTC ringkasan (`/set daily_summary_hour 3`) |
| `live.enabled` | `false` | Aktifkan eksekusi live (butuh credential + `--live`) |
| `live.max_stake` | `5` | Maksimum pUSD per order live |
| `live.max_daily_loss` | `25` | Blok entry kalau rugi harian tercapai |
| `live.max_open_positions` | `2` | Maksimum posisi live terbuka |
| `live.auto_redeem` | `false` | Coba redeem kemenangan lewat relayer (gasless) |
| `live.book_max_age_seconds` | `2` | Umur maksimal snapshot book WebSocket sebelum live fallback ke SDK `GET /book` |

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
| `/report [paper\|live\|live+paper]` | Kirim file `.md` berisi laporan lengkap per akun (ringkasan gaya MT5: saldo/equity, statistik trading, harian, posisi terbuka, riwayat trade) |
| `/history` | Trade terakhir yang selesai per akun (dengan waktu entry & solved) |
| `/positions` | Hanya posisi yang masih terbuka / belum resolved (dengan waktu entry & solved), tanpa riwayat trade |
| `/reconcile` | Cocokkan shares on-chain vs ledger live |
| `/strategy` | Strategi aktif & parameternya |
| `/strategy on\|off <nama>` | Aktifkan/nonaktifkan satu strategi (tersimpan di config) |
| `/settings` | Konfigurasi aktif |
| `/set <key> <value>` | Ubah setting (stake, poll, cutoff, skip_alerts, notify, daily_summary, daily_summary_hour) |
| `/notify [level]` | Level notifikasi: `all`, `trades`, `settle`, `errors`, `off` |
| `/pause` | Berhenti buka posisi baru (posisi lama tetap settle) |
| `/resume` | Lanjut setelah pause |

Untuk menghentikan bot: `Ctrl+C` di terminal atau `sudo systemctl stop btc-updown-paper`
(atau `btc-updown-live` untuk unit live)
(sengaja tidak ada `/stop` dari Telegram). Chat id dideteksi otomatis dari pesan
terakhir yang masuk; kirim `/start` sekali ke bot.

UI Telegram juga menyediakan tombol inline di bawah setiap command:
- Navigasi cepat: Status, Balance, PnL, Daily (3/7/14/30 hari), Ranking,
  Market, Strategy, Settings, History, Positions, Report, Help, Refresh.
- Aksi yang mengubah state (pause/resume, toggle strategi, `/set`) meminta
  konfirmasi `✅ Ya` / `❌ Batal` sebelum diterapkan.
- `History`/`Positions` punya pilihan jumlah baris; waktu ditampilkan dalam WIB.
  `/positions` hanya menampilkan posisi belum resolved (OPEN/PENDING/UNVERIFIED);
  trade yang sudah selesai ada di `/history`.
- `/report` mengirim dokumen `.md` lewat Telegram `sendDocument`. Cakupan:
  `/report` (semua akun), `/report paper`, `/report live`, `/report live+paper`.
  Laporan berisi per akun: parameter strategi, ringkasan saldo, equity, exposure,
  PnL bersih (fee sudah dipotong), gross profit/loss, profit factor, expectancy,
  rata-rata menang/kalah, drawdown, streak, UP vs DOWN, statistik harian, posisi
  terbuka, dan seluruh riwayat trade dengan waktu entry & solved (WIB).
- `/status` menampilkan equity, PnL hari ini, filter entry aktif, status
  kesehatan tick/websocket, dan daftar posisi terbuka.
- Ringkasan harian menampilkan jumlah sinyal yang di-skip per alasan filter.

## Persistensi

Semua akun, saldo, posisi, dan riwayat tersimpan di `data/paper.db` (SQLite).
Restart/stop tidak me-reset apa pun: akun yang sudah ada dilanjutkan, posisi
OPEN tetap OPEN dan disettle saat market selesai. Log bot ada di `data/bot.log`.
Untuk mulai dari nol, hentikan bot lalu hapus `data/paper.db`.

## Deploy sebagai service

File siap pakai ada di `deploy/` (asumsi proyek di `/opt/btc-updown`):

```bash
sudo cp -r btc-updown /opt/
cd /opt/btc-updown && python3 -m venv .venv && .venv/bin/pip install -e .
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
  settle posisi OPEN ──► Gamma resolved? ──► engine.settle ──► alert ──► redeem
  market sekarang   ──► Gamma /markets?slug=btc-updown-5m-<ts>
       └─► CLOB WS subscribe token Up/Down (odds real-time)
  candle BTC 1m     ──► Binance WS ──(stale/putus)──► REST Binance/OKX/Coinbase
  tiap strategi     ──► sinyal (BB / RSI / follow / ...) ──► odds ≤ max_price?
       └─► buka posisi (paper / live FAK) ──► alert Telegram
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
- `engine`: `PaperEngine` (`open_position`, `settle`, `stats`, `daily_stats`,
  `entry_stake`, ...); `LiveEngine` menambahkan `redeem`, `reconcile`

## Live trading (opt-in) - tutorial lengkap

Default **mati**. Bot tidak akan mengirim order nyata tanpa `live.enabled: true`
**dan** flag `--live`.

Live memakai **Deposit Wallet** (smart wallet Polymarket) milik signer, bukan
EOA langsung. Transaksi wallet (approval, redeem, otorisasi session key) dikirim
**gasless** lewat relayer Polymarket, dan bot trading memakai **session key**
sehingga owner key tidak perlu disimpan di proses bot.

```bash
# 1) isi LIVE_PRIVATE_KEY (owner), RELAYER_API_KEY, RELAYER_API_KEY_ADDRESS di .env
# 2) set live.enabled: true di config.yaml
python -m btc_updown --setup-session   # buat + otorisasi session key (gasless)
python -m btc_updown --live-setup      # approval trading (gasless)
python -m btc_updown --live-check      # cek wallet, saldo pUSD, allowance
python -m btc_updown --live            # mulai trading
```

> ⚠️ **Risiko**: trading live memakai uang nyata. Mulai dari `max_stake: 1`,
> pantau terus, dan jangan pernah memakai wallet utama.

### 0. Prasyarat

- Akun Polymarket (Deposit Wallet) - dibuat otomatis saat login di polymarket.com.
- **pUSD** (Polymarket USD) di Deposit Wallet. Deposit/convert lewat UI Polymarket.
- **Relayer API key** dari polymarket.com → Settings → API Keys → Relayer API Keys.
- `polymarket-client` terpasang: `pip install polymarket-client`.
- Paham bahwa kemenangan tetap berupa shares sampai di-redeem (atau dibayar
  otomatis oleh AutoRedeemer Polymarket).

### 1. Wallet & signer

- Trading memakai **Deposit Wallet**, smart wallet milik signer. Alamatnya
  diturunkan dari signer (`LIVE_WALLET` opsional; SDK menurunkannya).
- `LIVE_PRIVATE_KEY` adalah owner Deposit Wallet. Bot hanya memakainya saat
  `--setup-session`; setelah itu bot memakai session key terbatas (180 hari).
- Session key adalah EOA terpisah yang **diotorisasi** owner - private key owner
  tidak disimpan di proses bot.

### 2. Isi pUSD

1. Deposit ke akun Polymarket lewat UI (bridge/convert otomatis menjadi pUSD di Polygon).
2. pUSD adalah kolateral semua trading; USDC/USDC.e di EOA tidak dipakai langsung.

### 3. Approval trading (gasless)

`--live-setup` memanggil `setup_trading_approvals()`: pUSD di-approve ke exchange
Polymarket dan PositionManager di-approve ke router. Transaksi dikirim lewat
relayer, jadi tidak butuh gas POL dari wallet.

### 4. Isi `.env`

```bash
TELEGRAM_BOT_TOKEN=...
TELEGRAM_CHAT_ID=...

# Owner Deposit Wallet (hanya dipakai --setup-session)
LIVE_PRIVATE_KEY=...
# Diisi otomatis oleh --setup-session (dipakai bot saat trading)
LIVE_SESSION_PRIVATE_KEY=
# Opsional; default = Deposit Wallet turunan dari signer
LIVE_WALLET=

# Relayer API key (gasless): polymarket.com -> Settings -> API Keys
RELAYER_API_KEY=
RELAYER_API_KEY_ADDRESS=
```

Jangan commit `.env` (sudah di-gitignore) dan set permission: `chmod 600 .env`.

### 5. Session key

`--setup-session` membuat keypair baru, mengotorisasinya dengan scope `CLOB`
lewat relayer, lalu menyimpan private key-nya ke `.env`. Key ini kedaluwarsa
180 hari; jalankan ulang `--setup-session` kalau habis.

### 6. Atur limit di `config.yaml`

```yaml
live:
  enabled: true
  max_stake: 1           # mulai kecil!
  max_daily_loss: 5
  max_open_positions: 1
  auto_redeem: false     # nyalakan setelah yakin
```

Semua strategi dengan `enabled: true` dijalankan di live dalam **satu akun
ledger `LIVE`** — saldo wallet tidak dibagi. Setiap strategi tetap menyimpan
statistik sendiri (PnL, win rate, PF, drawdown, riwayat trade) karena posisi
ditandai kolom `strategy`; guard rugi harian dan jumlah posisi tetap berlaku
gabungan. Stake entry live = `min(paper.stake, live.max_stake)`.

Saat sinyal masuk, live memakai snapshot order book dari WebSocket CLOB yang
sudah diterima (tanpa `GET /book` tambahan); kalau snapshot tidak tersedia atau
lebih tua dari `live.book_max_age_seconds`, bot fallback ke SDK `GET /book`.
Keepalive, reconcile, redeem, notifikasi Telegram, dan pre-warm metadata SDK
berjalan di worker latar agar tidak menahan jalur entry.

### 7. Preflight (tidak mengirim order)

```bash
python -m btc_updown --live-check
```

Menampilkan alamat Deposit Wallet, saldo pUSD, dan allowance, serta mengirim
hasilnya ke Telegram. Kalau muncul `⛔ live error`, credential belum benar.

### 8. Jalankan live

```bash
python -m btc_updown --live
```

Bot akan: preflight → alert "LIVE TRADING AKTIF" → jalankan semua strategi dalam
satu akun `LIVE` → order market FAK (isi atau batal) lewat CLOB. Saldo ledger
live dimulai dari saldo pUSD sebenarnya di wallet dan tidak dibagi per strategi;
setiap order tetap tercatat atas nama strateginya.

Sebelum mengirim order, bot mengecek **kedalaman ask** di harga ≤ `max_price`
(dari order book yang sama, tanpa request tambahan). Kalau depth kurang untuk
stake penuh, order tidak dikirim dan bot menunggu likuiditas - selama sinyal
strategi masih valid dan sebelum `entry_cutoff_seconds`.

Exchange juga membatasi presisi amount (minimal $1, taker ≤4 desimal). Di market
bertick 0.001, stake $1 hanya bisa dipasang pada sebagian harga (mis. 0.50);
kalau tidak ada kombinasi amount/harga yang valid, bot menunggu, bukan mengirim
order yang pasti ditolak. Kalau FAK tidak
mendapat match, entry ditandai `FAILED` dan dicoba lagi di tick berikutnya.
Order GTC/limit tidak dipakai, dan semua order terbuka yang tersisa dibatalkan
saat bot start.

### 9. Redeem otomatis (opsional)

Set `live.auto_redeem: true` **setelah** yakin:

- Saat market live disettle, bot mencoba `redeem_positions(...)` lewat SDK.
- Polymarket punya **AutoRedeemer** yang biasanya sudah membayarkan pUSD lebih
  dulu; kalau shares sudah habis, bot mencatat `nothing-to-redeem` (bukan error).
- Transaksi redeem dikirim gasless lewat relayer (tidak butuh POL).
- Akun live **tidak** memakai fallback spot: posisi menunggu resolusi resmi
  Gamma. Redeem yang gagal dicoba ulang otomatis dengan backoff.

### 10. Menghentikan & memantau

- `/pause` di Telegram = berhenti buka posisi baru (posisi lama tetap settle).
- `/resume` = lanjut.
- Berhenti total: `Ctrl+C` atau `sudo systemctl stop btc-updown-live`.
- Pantau `/balance`, `/pnl`, `/daily`, dan alert settle/redeem.

### Checklist sebelum menaikkan stake

- [ ] Berjalan minimal beberapa hari dengan stake minimum.
- [ ] Fill rate & harga entry sesuai ekspektasi (bandingkan dengan paper).
- [ ] Tidak ada order ditolak / redeem gagal.
- [ ] Saldo on-chain cocok dengan ledger bot (`/reconcile`).
- [ ] Baru naikkan `max_stake` bertahap.

## Kontrak & alamat (Polygon, chain id 137)

Daftar lengkap: https://docs.polymarket.com/resources/contracts.

| Kontrak | Alamat |
|---|---|
| pUSD (kolateral trading) | `0xC011a7E12a19f7B1f670d46F03B03f3342E82DFB` |
| CollateralOnramp (wrap USDC/USDC.e → pUSD) | `0x93070a847efEf7F70739046A929D47a521F5B8ee` |
| CollateralOfframp (unwrap) | `0x2957922Eb93258b93368531d39fAcCA3B4dC5854` |
| Deposit Wallet Factory | `0x00000000000Fb5C9ADea0298D729A0CB3823Cc07` |
| PositionManager V2 | `0x006F54F7f9A22e0000CC2AB60031000000ae9fEF` |
| Router V2 (split/merge/redeem) | `0x12121212006e4CD160D18e3f00711DA5c3372600` |
| CTF Exchange | `0xE111180000d2663C0091e4f400237545B87B996B` |
| Neg Risk CTF Exchange | `0xe2222d279d744050d28e00520010520000310F59` |
| Neg Risk Adapter | `0xd91E80cF2E7be2e162c6513ceD06f1dD0dA35296` |
| Exchange V3 (Polymarket V2) | `0xe3333700cA9d93003F00f0F71f8515005F6c00Aa` |
| Conditional Tokens (V1) | `0x4D97DCd97eC945f40cF65F87097ACe5EA0476045` |

Nilai ini diambil dari konfigurasi resmi SDK `polymarket-client`
(`polymarket.environments`), jadi bot tidak menyimpannya manual.

> ℹ️ Kolateral trading sekarang **pUSD**, bukan USDC.e. pUSD adalah wrapper
> USDC yang dijamin on-chain; USDC/USDC.e di-wrap lewat CollateralOnramp.
> Saldo di EOA tidak otomatis menjadi pUSD - deposit lewat UI Polymarket.

## FAQ

**Spek VPS minimum?** 1 vCPU, 512 MB RAM (1 GB lebih nyaman), disk 5-10 GB,
Linux dengan Python 3.11+, dan koneksi keluar saja (tidak perlu port terbuka).
Bot ringan (~100-200 MB RAM, CPU hampir idle); pemakaian disk terbesar ada di
venv `polymarket-client` (~300-500 MB); DB SQLite dan log kecil (log di-rotate).
Untuk 24/7, pilih lokasi VPS yang tidak ter-geoblock Polymarket.

**Bisa 1 wallet menjalankan 2 strategi?** Bisa. Di paper, tiap strategi punya
akun ledger sendiri. Di live, semua strategi memakai satu akun ledger `LIVE`
dengan saldo penuh (tidak dibagi), tetapi posisi diberi tag strategi sehingga
PnL/win-rate tetap bisa dibandingkan per strategi. Semua strategi memakai Deposit
Wallet yang sama, jadi exposure bisa menumpuk (maksimal `max_stake` per order)
dan strategi bisa mengambil sisi berlawanan di market yang sama - guard rugi
harian dihitung gabungan untuk membatasi risikonya.

## Catatan & asumsi

- **Paper mode** tidak menyentuh uang nyata; **live mode** (`--live`) memakai
  pUSD sungguhan lewat Deposit Wallet.
- Harga entry memakai **ask** (harga beli sebenarnya), bukan mid price.
- Fee mengikuti formula resmi Polymarket (`shares × rate × p × (1−p)`, taker
  only); tidak ada fee saat settle. Di live, fee diambil dari selisih saldo
  wallet (fallback: formula resmi).
- **PnL bersih**: `pnl = payout − payout_fee − stake − fee` (fee taker entry
  dan fee settle sudah dipotong). PnL akun = `saldo − modal awal`; laporan
  `/report` menampilkan keduanya. Status posisi: `OPEN`, `PENDING`, `UNVERIFIED`
  dianggap belum resolved; `WON`/`LOST` adalah riwayat trade.
- Bollinger/RSI memakai harga spot Binance/USDT, bukan oracle Chainlink yang
  dipakai resolusi - ini pendekatan strategi, bukan replikasi resolusi.
- Fallback settlement (harga akhir vs pembuka) hanyalah perkiraan dan tidak
  dipakai akun live.
- Profitabilitas tidak dijamin. Uji dengan stake minimum.
