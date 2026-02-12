"""
strategy.py — Pivot Point SuperTrend Indicator
================================================
Pure math. Takes candle data in, spits trend + signals out.
No API calls, no trading logic.

How it works:
  1. Find pivot highs and lows (local tops/bottoms)
  2. Build a center line from those pivots
  3. Add ATR bands above and below the center
  4. Track trend direction based on price vs bands
  5. Signal when trend flips direction
"""

import numpy as np
import pandas as pd


def compute_atr(highs, lows, closes, period=10):
    """
    Average True Range — measures how much price moves per bar.
    Used to set stop loss distance and band width.
    """
    n = len(closes)
    tr = np.zeros(n)
    tr[0] = highs[0] - lows[0]

    for i in range(1, n):
        tr[i] = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )

    # Wilder's smoothing (same as TradingView)
    atr = np.full(n, np.nan)
    if n >= period:
        atr[period - 1] = np.mean(tr[:period])
        for i in range(period, n):
            atr[i] = (atr[i - 1] * (period - 1) + tr[i]) / period

    return atr


def find_pivots(values, prd, find_high=True):
    """
    Find pivot points — local highs or lows.
    A pivot high at bar i means bar i is the highest of bars [i-prd ... i+prd].
    """
    n = len(values)
    pivots = np.full(n, np.nan)

    for i in range(prd, n - prd):
        window = values[i - prd : i + prd + 1]
        target = values[i]

        if find_high:
            if target == np.max(window) and np.sum(window == target) == 1:
                pivots[i] = target
        else:
            if target == np.min(window) and np.sum(window == target) == 1:
                pivots[i] = target

    return pivots


def run_strategy(df, prd=2, factor=3.0, atr_period=10):
    """
    Main function. Feed it candle data, get back signals.

    Parameters
    ----------
    df : DataFrame with columns [open, high, low, close, volume]
    prd : pivot lookback period (default 2)
    factor : ATR multiplier for bands (default 3.0)
    atr_period : ATR smoothing period (default 10)

    Returns
    -------
    DataFrame with extra columns:
        trend      : 1 = bullish, -1 = bearish
        trailing_sl: the SuperTrend trailing stop level
        buy_signal : True on the bar where trend flips to bullish
        sell_signal: True on the bar where trend flips to bearish
        atr        : current ATR value (used for stop loss)
    """
    highs = df["high"].values.astype(float)
    lows = df["low"].values.astype(float)
    closes = df["close"].values.astype(float)
    n = len(df)

    # --- Step 1: Find pivot highs and lows ---
    ph = find_pivots(highs, prd, find_high=True)
    pl = find_pivots(lows, prd, find_high=False)

    # --- Step 2: Build center line from pivots ---
    center = np.full(n, np.nan)
    for i in range(n):
        # Use whichever pivot just appeared
        new_pivot = np.nan
        if not np.isnan(ph[i]):
            new_pivot = ph[i]
        elif not np.isnan(pl[i]):
            new_pivot = pl[i]

        if not np.isnan(new_pivot):
            prev = center[i - 1] if i > 0 else np.nan
            if np.isnan(prev):
                center[i] = new_pivot
            else:
                center[i] = (prev * 2 + new_pivot) / 3  # weighted smooth
        else:
            center[i] = center[i - 1] if i > 0 else np.nan

    # --- Step 3: ATR ---
    atr = compute_atr(highs, lows, closes, atr_period)

    # --- Step 4: Upper and lower bands ---
    up_band = center - (factor * atr)  # support band (below center)
    dn_band = center + (factor * atr)  # resistance band (above center)

    # --- Step 5: Trailing stop + trend detection ---
    t_up = np.full(n, np.nan)
    t_down = np.full(n, np.nan)
    trend = np.zeros(n, dtype=int)

    for i in range(1, n):
        if np.isnan(up_band[i]) or np.isnan(dn_band[i]):
            t_up[i] = t_up[i - 1]
            t_down[i] = t_down[i - 1]
            trend[i] = trend[i - 1] if trend[i - 1] != 0 else 1
            continue

        # Ratchet up_band upward during uptrend (never drops)
        if not np.isnan(t_up[i - 1]) and closes[i - 1] > t_up[i - 1]:
            t_up[i] = max(up_band[i], t_up[i - 1])
        else:
            t_up[i] = up_band[i]

        # Ratchet dn_band downward during downtrend (never rises)
        if not np.isnan(t_down[i - 1]) and closes[i - 1] < t_down[i - 1]:
            t_down[i] = min(dn_band[i], t_down[i - 1])
        else:
            t_down[i] = dn_band[i]

        # Determine trend
        if closes[i] > (t_down[i - 1] if not np.isnan(t_down[i - 1]) else np.inf):
            trend[i] = 1   # bullish
        elif closes[i] < (t_up[i - 1] if not np.isnan(t_up[i - 1]) else -np.inf):
            trend[i] = -1  # bearish
        else:
            trend[i] = trend[i - 1] if trend[i - 1] != 0 else 1

    # Trailing stop = t_up when bullish, t_down when bearish
    trailing_sl = np.where(trend == 1, t_up, t_down)

    # --- Step 6: Buy/Sell signals (trend flip) ---
    buy_signal = np.zeros(n, dtype=bool)
    sell_signal = np.zeros(n, dtype=bool)
    for i in range(1, n):
        buy_signal[i] = (trend[i] == 1) and (trend[i - 1] == -1)
        sell_signal[i] = (trend[i] == -1) and (trend[i - 1] == 1)

    # --- Build result ---
    result = df.copy()
    result["trend"] = trend
    result["trailing_sl"] = trailing_sl
    result["buy_signal"] = buy_signal
    result["sell_signal"] = sell_signal
    result["atr"] = atr

    return result
