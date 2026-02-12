"""
backtest.py — Test the strategy on historical data
=====================================================
Run this BEFORE going live to see how the strategy performs.

Usage:
  python backtest.py
  python backtest.py --symbol ETH --interval 1h --atr-mult 2.0

Shows:
  - Every trade (entry, exit, PnL)
  - Win rate, average win/loss
  - Max drawdown
  - Total return
"""

import argparse
import logging
from datetime import datetime

from strategy import run_strategy
from hyperliquid_client import fetch_candles

logging.basicConfig(level=logging.WARNING)


def backtest(symbol="BTC", interval="4h", atr_mult=2.5, lookback=500):
    """
    Simulate the flip-flop strategy with ATR stop loss.

    Rules (same as the live bot):
      - Buy signal  → go long, stop at entry - atr_mult * ATR
      - Sell signal → go short, stop at entry + atr_mult * ATR
      - Stopped out → go flat until next signal
    """
    print(f"\n{'='*60}")
    print(f"  BACKTEST: {symbol} {interval} | Stop: {atr_mult}x ATR")
    print(f"  Fetching {lookback} candles...")
    print(f"{'='*60}\n")

    # Fetch and compute
    df = fetch_candles(symbol, interval, lookback_bars=lookback)
    result = run_strategy(df)

    trades = []
    position = None  # {"side": "long"/"short", "entry": float, "stop": float, "time": str}

    for i in range(1, len(result)):
        row = result.iloc[i]
        prev = result.iloc[i - 1]
        price = row["close"]
        high = row["high"]
        low = row["low"]
        atr = row["atr"]
        ts = str(row.name)

        # --- Check stop loss first (using high/low of current candle) ---
        if position is not None:
            stopped = False
            if position["side"] == "long" and low <= position["stop"]:
                exit_price = position["stop"]  # assume filled at stop
                stopped = True
            elif position["side"] == "short" and high >= position["stop"]:
                exit_price = position["stop"]
                stopped = True

            if stopped:
                pnl_pct = _calc_pnl(position, exit_price)
                trades.append({
                    "side": position["side"],
                    "entry": position["entry"],
                    "exit": exit_price,
                    "pnl_pct": pnl_pct,
                    "exit_reason": "STOP",
                    "entry_time": position["time"],
                    "exit_time": ts,
                })
                position = None  # go flat

        # --- Check for new signal ---
        if row["buy_signal"] and (position is None or position["side"] != "long"):
            # Close existing short via signal
            if position is not None and position["side"] == "short":
                pnl_pct = _calc_pnl(position, price)
                trades.append({
                    "side": position["side"],
                    "entry": position["entry"],
                    "exit": price,
                    "pnl_pct": pnl_pct,
                    "exit_reason": "SIGNAL",
                    "entry_time": position["time"],
                    "exit_time": ts,
                })

            # Open long
            if atr and atr > 0:
                stop = price - (atr_mult * atr)
                position = {"side": "long", "entry": price, "stop": stop, "time": ts}

        elif row["sell_signal"] and (position is None or position["side"] != "short"):
            # Close existing long via signal
            if position is not None and position["side"] == "long":
                pnl_pct = _calc_pnl(position, price)
                trades.append({
                    "side": position["side"],
                    "entry": position["entry"],
                    "exit": price,
                    "pnl_pct": pnl_pct,
                    "exit_reason": "SIGNAL",
                    "entry_time": position["time"],
                    "exit_time": ts,
                })

            # Open short
            if atr and atr > 0:
                stop = price + (atr_mult * atr)
                position = {"side": "short", "entry": price, "stop": stop, "time": ts}

    # Close any open position at end
    if position is not None:
        last_price = result.iloc[-1]["close"]
        pnl_pct = _calc_pnl(position, last_price)
        trades.append({
            "side": position["side"],
            "entry": position["entry"],
            "exit": last_price,
            "pnl_pct": pnl_pct,
            "exit_reason": "END",
            "entry_time": position["time"],
            "exit_time": str(result.index[-1]),
        })

    # --- Print results ---
    _print_trades(trades)
    _print_stats(trades)

    return trades


def _calc_pnl(position, exit_price):
    if position["side"] == "long":
        return ((exit_price - position["entry"]) / position["entry"]) * 100
    else:
        return ((position["entry"] - exit_price) / position["entry"]) * 100


def _print_trades(trades):
    if not trades:
        print("No trades found in this period.\n")
        return

    print(f"{'#':<4} {'Side':<6} {'Entry':>10} {'Exit':>10} {'PnL':>8} {'Reason':<8} {'Exit Time'}")
    print(f"{'-'*4} {'-'*6} {'-'*10} {'-'*10} {'-'*8} {'-'*8} {'-'*20}")

    for i, t in enumerate(trades):
        pnl_str = f"{t['pnl_pct']:+.2f}%"
        marker = "✓" if t["pnl_pct"] > 0 else "✗"
        print(
            f"{i+1:<4} {t['side']:<6} "
            f"${t['entry']:>9,.0f} ${t['exit']:>9,.0f} "
            f"{pnl_str:>8} {t['exit_reason']:<8} "
            f"{t['exit_time'][:16]} {marker}"
        )
    print()


def _print_stats(trades):
    if not trades:
        return

    pnls = [t["pnl_pct"] for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]

    # Cumulative return (compounded)
    cum = 1.0
    peak = 1.0
    max_dd = 0.0
    for p in pnls:
        cum *= (1 + p / 100)
        peak = max(peak, cum)
        dd = (peak - cum) / peak * 100
        max_dd = max(max_dd, dd)

    total_return = (cum - 1) * 100

    signal_trades = [t for t in trades if t["exit_reason"] == "SIGNAL"]
    stop_trades = [t for t in trades if t["exit_reason"] == "STOP"]

    print(f"{'='*60}")
    print(f"  RESULTS")
    print(f"{'='*60}")
    print(f"  Total trades:      {len(trades)}")
    print(f"  Wins:              {len(wins)} ({len(wins)/len(trades)*100:.0f}%)")
    print(f"  Losses:            {len(losses)} ({len(losses)/len(trades)*100:.0f}%)")
    print(f"  Signal exits:      {len(signal_trades)}")
    print(f"  Stop exits:        {len(stop_trades)}")
    print(f"  ")
    print(f"  Avg win:           {sum(wins)/len(wins):+.2f}%" if wins else "  Avg win:           N/A")
    print(f"  Avg loss:          {sum(losses)/len(losses):+.2f}%" if losses else "  Avg loss:          N/A")
    print(f"  Best trade:        {max(pnls):+.2f}%")
    print(f"  Worst trade:       {min(pnls):+.2f}%")
    print(f"  ")
    print(f"  Total return:      {total_return:+.2f}% (compounded, no leverage)")
    print(f"  Max drawdown:      {max_dd:.2f}%")
    print(f"  ")
    print(f"  First trade:       {trades[0]['entry_time'][:16]}")
    print(f"  Last trade:        {trades[-1]['exit_time'][:16]}")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Backtest Pivot SuperTrend")
    p.add_argument("--symbol",   default="BTC",  help="Coin (default: BTC)")
    p.add_argument("--interval", default="4h",   help="Timeframe (default: 4h)")
    p.add_argument("--atr-mult", type=float, default=2.5, help="ATR stop multiplier")
    p.add_argument("--lookback", type=int, default=500,    help="Number of candles")
    args = p.parse_args()

    backtest(args.symbol, args.interval, args.atr_mult, args.lookback)
