"""
bot.py — Pivot SuperTrend Bot
================================
Simple flip-flop trading bot:

  BUY signal  → close short → open long  → set ATR stop loss
  SELL signal → close long  → open short → set ATR stop loss
  Stopped out → stay flat   → wait for next signal

That's it. No re-entry, no fancy logic.

Usage:
  # Signals only (no money):
  python bot.py --dry-run

  # Live trading:
  export HL_PRIVATE_KEY="0x..."
  export TELEGRAM_TOKEN="..."
  export TELEGRAM_CHAT_ID="..."
  python bot.py --size 500 --leverage 3

  # One-time check:
  python bot.py --dry-run --once
"""

import os
import sys
import json
import time
import logging
import argparse
import traceback

import requests

from strategy import run_strategy
from hyperliquid_client import (
    fetch_candles, get_mid_price, get_position,
    create_exchange, open_position, close_all, set_stop_loss,
    cancel_all_orders,
)

# ---------------------------------------------------------------
# Logging
# ---------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(message)s",
    handlers=[logging.StreamHandler(), logging.FileHandler("bot.log")],
)
log = logging.getLogger(__name__)


# ---------------------------------------------------------------
# Telegram
# ---------------------------------------------------------------
def send_telegram(token, chat_id, msg):
    """Send a message to Telegram. Fails silently."""
    if not token or not chat_id:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": msg, "parse_mode": "HTML"},
            timeout=10,
        )
    except Exception as e:
        log.warning(f"Telegram failed: {e}")


# ---------------------------------------------------------------
# State file — remembers what we did so we don't repeat it
# ---------------------------------------------------------------
STATE_FILE = "state.json"

def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE) as f:
            return json.load(f)
    return {
        "last_signal": None,      # "buy" or "sell"
        "last_signal_time": None,  # when the signal candle closed
        "status": "flat",          # "long", "short", or "flat"
        "entry_price": None,
        "stop_price": None,
    }

def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2, default=str)


# ---------------------------------------------------------------
# The bot
# ---------------------------------------------------------------
class Bot:
    def __init__(self, symbol, interval, size_usd, leverage, atr_stop_mult,
                 dry_run, tg_token, tg_chat, private_key):
        self.symbol = symbol
        self.interval = interval
        self.size_usd = size_usd
        self.leverage = leverage
        self.atr_stop_mult = atr_stop_mult  # e.g. 2.5 means stop = 2.5 * ATR away
        self.dry_run = dry_run
        self.tg_token = tg_token
        self.tg_chat = tg_chat

        self.exchange = None
        self.address = None
        if private_key and not dry_run:
            self.exchange, self.address = create_exchange(private_key)
            log.info(f"Wallet: {self.address}")

        self.state = load_state()

    def notify(self, msg):
        log.info(msg.replace("<b>", "").replace("</b>", ""))
        send_telegram(self.tg_token, self.tg_chat, msg)

    # -----------------------------------------------------------
    # Main check — runs every cycle
    # -----------------------------------------------------------
    def check(self):
        # 1. Get candles and run strategy
        df = fetch_candles(self.symbol, self.interval, lookback_bars=300)
        result = run_strategy(df)
        log.info(f"Fetched {len(df)} candles, latest: {df.index[-1]}")

        # 2. Look at the COMPLETED candle (second to last)
        #    We never act on the live/incomplete candle
        bar = result.iloc[-2]
        bar_time = str(bar.name)
        current_price = df["close"].iloc[-1]
        current_atr = result["atr"].iloc[-1]
        trend = "BULL" if result["trend"].iloc[-1] == 1 else "BEAR"

        log.info(f"{self.symbol} ${current_price:,.0f} | Trend: {trend} | ATR: ${current_atr:,.0f}")

        # 3. Check if we got stopped out
        if self.dry_run:
            self._check_stop_dryrun(current_price)
        else:
            self._sync_position()

        # 4. Check for new signal on completed bar
        if bar["buy_signal"]:
            self._on_signal("buy", bar_time, current_price, current_atr)
        elif bar["sell_signal"]:
            self._on_signal("sell", bar_time, current_price, current_atr)

    # -----------------------------------------------------------
    # Handle a new signal
    # -----------------------------------------------------------
    def _on_signal(self, side, bar_time, price, atr):
        # Skip if we already processed this exact signal
        if (self.state["last_signal"] == side and
            self.state["last_signal_time"] == bar_time):
            return

        # Calculate stop loss: 2.5 * ATR away from current price
        if side == "buy":
            stop = round(price - (self.atr_stop_mult * atr), 1)
        else:
            stop = round(price + (self.atr_stop_mult * atr), 1)

        emoji = "🟢" if side == "buy" else "🔴"
        action = "LONG" if side == "buy" else "SHORT"
        mode = "DRY RUN" if self.dry_run else "LIVE"

        self.notify(
            f"{emoji} <b>{action} Signal</b>\n"
            f"Symbol: {self.symbol}\n"
            f"Price: ${price:,.2f}\n"
            f"Stop Loss: ${stop:,.2f} ({self.atr_stop_mult}x ATR)\n"
            f"Size: ${self.size_usd:,.0f} @ {self.leverage}x\n"
            f"Mode: {mode}"
        )

        # Execute if live
        if not self.dry_run and self.exchange:
            self._execute(side, stop)

        # Update state
        self.state["last_signal"] = side
        self.state["last_signal_time"] = bar_time
        self.state["status"] = "long" if side == "buy" else "short"
        self.state["entry_price"] = price
        self.state["stop_price"] = stop
        save_state(self.state)

    # -----------------------------------------------------------
    # Execute a trade
    # -----------------------------------------------------------
    def _execute(self, side, stop_price):
        try:
            # Step 1: Cancel any existing stop/trigger orders
            cancel_all_orders(self.exchange, self.symbol)
            time.sleep(1)

            # Step 2: Close any existing position
            pos = get_position(self.address, self.symbol)
            if pos is not None:
                log.info(f"Closing existing position: {pos['size']}")
                close_all(self.exchange, self.address, self.symbol)
                time.sleep(2)  # let it settle

            # Step 3: Open new position
            is_buy = (side == "buy")
            result = open_position(
                self.exchange, self.symbol, is_buy,
                self.size_usd, self.leverage,
            )
            self.notify(f"✅ {side.upper()} order filled")

            # Step 4: Set stop loss on exchange
            time.sleep(1)
            set_stop_loss(
                self.exchange, self.address, self.symbol,
                is_long=is_buy,
                stop_price=stop_price,
            )
            self.notify(f"🛡️ Stop loss set at ${stop_price:,.2f}")

        except Exception as e:
            self.notify(f"❌ Trade failed: {e}")
            log.error(traceback.format_exc())

    # -----------------------------------------------------------
    # Sync state with exchange (catches stop-outs we missed)
    # -----------------------------------------------------------
    def _sync_position(self):
        """
        Check if our position still exists on the exchange.
        If the exchange stop triggered while we weren't looking,
        the position will be gone. Update our state to match.
        """
        if self.state["status"] == "flat":
            return
        if self.dry_run or self.exchange is None:
            return

        pos = get_position(self.address, self.symbol)

        if pos is None:
            # Position is gone — we got stopped out on the exchange
            entry = self.state.get("entry_price", 0)
            stop = self.state.get("stop_price", 0)

            self.notify(
                f"🛑 <b>Stopped Out</b> (confirmed by exchange)\n"
                f"Was: {self.state['status'].upper()}\n"
                f"Entry: ${entry:,.2f}\n"
                f"Stop: ${stop:,.2f}\n"
                f"→ Now FLAT. Waiting for next signal."
            )

            self.state["status"] = "flat"
            self.state["entry_price"] = None
            self.state["stop_price"] = None
            save_state(self.state)
            return

        # Position still exists — check if size matches expected direction
        is_long = pos["size"] > 0
        expected_long = (self.state["status"] == "long")
        if is_long != expected_long:
            # Something weird happened, reset
            logger.warning(f"Position direction mismatch! Exchange: {'long' if is_long else 'short'}, State: {self.state['status']}")
            self.state["status"] = "long" if is_long else "short"
            save_state(self.state)

    def _check_stop_dryrun(self, current_price):
        """For dry-run mode: simulate stop check using price."""
        if self.state["status"] == "flat":
            return
        if self.state["stop_price"] is None:
            return

        stop = self.state["stop_price"]
        hit = False

        if self.state["status"] == "long" and current_price <= stop:
            hit = True
        elif self.state["status"] == "short" and current_price >= stop:
            hit = True

        if hit:
            entry = self.state.get("entry_price", 0)
            pnl_pct = ((current_price - entry) / entry * 100) if entry else 0
            if self.state["status"] == "short":
                pnl_pct = -pnl_pct

            self.notify(
                f"🛑 <b>Stopped Out</b> (simulated)\n"
                f"Was: {self.state['status'].upper()}\n"
                f"Entry: ${entry:,.2f}\n"
                f"Stop: ${stop:,.2f}\n"
                f"PnL: {pnl_pct:+.1f}%\n"
                f"→ Now FLAT. Waiting for next signal."
            )

            self.state["status"] = "flat"
            self.state["entry_price"] = None
            self.state["stop_price"] = None
            save_state(self.state)

    # -----------------------------------------------------------
    # Run loop
    # -----------------------------------------------------------
    def run(self, poll_seconds=300, once=False):
        self.notify(
            f"🤖 <b>Bot Started</b>\n"
            f"Symbol: {self.symbol} | TF: {self.interval}\n"
            f"Size: ${self.size_usd:,.0f} @ {self.leverage}x\n"
            f"Stop: {self.atr_stop_mult}x ATR\n"
            f"Mode: {'DRY RUN' if self.dry_run else 'LIVE'}\n"
            f"Current status: {self.state['status'].upper()}"
        )

        while True:
            try:
                self.check()
            except KeyboardInterrupt:
                self.notify("🛑 Bot stopped.")
                break
            except Exception as e:
                log.error(f"Error: {e}")
                log.error(traceback.format_exc())
                self.notify(f"⚠️ Error: {e}")

            if once:
                break

            time.sleep(poll_seconds)


# ---------------------------------------------------------------
# CLI
# ---------------------------------------------------------------
def main():
    p = argparse.ArgumentParser(description="Pivot SuperTrend Bot")
    p.add_argument("--symbol",    default="BTC",  help="Coin (default: BTC)")
    p.add_argument("--interval",  default="4h",   help="Timeframe (default: 4h)")
    p.add_argument("--size",      type=float, default=500, help="USD size (default: 500)")
    p.add_argument("--leverage",  type=int,   default=3,   help="Leverage (default: 3)")
    p.add_argument("--atr-mult",  type=float, default=2.5, help="ATR stop multiplier (default: 2.5)")
    p.add_argument("--poll",      type=int,   default=300,  help="Poll interval secs (default: 300)")
    p.add_argument("--dry-run",   action="store_true", help="Signals only, no trading")
    p.add_argument("--once",      action="store_true", help="Run once and exit")
    args = p.parse_args()

    tg_token = os.getenv("TELEGRAM_TOKEN")
    tg_chat  = os.getenv("TELEGRAM_CHAT_ID")
    pk       = os.getenv("HL_PRIVATE_KEY")

    if not args.dry_run and not pk:
        print("Set HL_PRIVATE_KEY env var for live trading, or use --dry-run")
        sys.exit(1)

    bot = Bot(
        symbol=args.symbol,
        interval=args.interval,
        size_usd=args.size,
        leverage=args.leverage,
        atr_stop_mult=args.atr_mult,
        dry_run=args.dry_run or (pk is None),
        tg_token=tg_token,
        tg_chat=tg_chat,
        private_key=pk,
    )
    bot.run(poll_seconds=args.poll, once=args.once)


if __name__ == "__main__":
    main()
