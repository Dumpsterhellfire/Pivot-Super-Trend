# Pivot SuperTrend Bot — Hyperliquid

Trades BTC on Hyperliquid using the Pivot Point SuperTrend indicator on the 4H chart.

## How it works

```
BUY signal  → close short → open long  → set stop loss (2.5x ATR below entry)
SELL signal → close long  → open short → set stop loss (2.5x ATR above entry)
Stopped out → go flat     → wait for next signal (no re-entry)
```

The stop loss is placed directly on Hyperliquid's exchange, so it works even if your server goes down. The bot syncs with the exchange every cycle to detect if a stop was triggered.

## Files

```
strategy.py           — Indicator math (Pine Script → Python)
hyperliquid_client.py — Fetches candles + executes orders on Hyperliquid
bot.py                — Main loop: check signals → trade → Telegram alerts
backtest.py           — Test the strategy on historical data before going live
.env.example          — Template for your secrets
.gitignore            — Prevents committing keys/logs/state
```

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env
# Edit .env with your keys
```

## Step 1: Backtest first

Always test before risking real money:

```bash
# BTC 4H with 500 candles (~83 days)
python backtest.py

# Try different settings
python backtest.py --symbol ETH --interval 1h --atr-mult 2.0
python backtest.py --symbol BTC --interval 4h --atr-mult 3.0 --lookback 1000
```

## Step 2: Dry run

Watch signals in real-time without trading:

```bash
python bot.py --dry-run
```

## Step 3: Go live

```bash
export HL_PRIVATE_KEY="0x..."
export TELEGRAM_TOKEN="..."
export TELEGRAM_CHAT_ID="..."
python bot.py --size 500 --leverage 3
```

## Options

| Flag | Default | What it does |
|------|---------|--------------|
| `--symbol` | BTC | Coin to trade |
| `--interval` | 4h | Candle timeframe |
| `--size` | 500 | Position size in USD |
| `--leverage` | 3 | Leverage |
| `--atr-mult` | 2.5 | Stop loss distance = 2.5 × ATR from entry |
| `--poll` | 300 | Check every 5 minutes |
| `--dry-run` | off | Signal-only mode |
| `--once` | off | Run once then exit |

## Security

- **Never commit `.env`** — it's in `.gitignore`
- Use a **dedicated wallet** with only the funds you want to trade
- Start with small `--size` until you trust the system
- The stop loss lives on the exchange, not just in the bot
