"""
hyperliquid_client.py — Talk to Hyperliquid
=============================================
Two jobs:
  1. Fetch candle data (read-only, no key needed)
  2. Place/close orders (needs private key)
"""

import time
import logging
import requests

import pandas as pd

logger = logging.getLogger(__name__)

HL_INFO_URL = "https://api.hyperliquid.xyz/info"


# ---------------------------------------------------------------
# READ: Candles and prices (no private key needed)
# ---------------------------------------------------------------

def fetch_candles(symbol="BTC", interval="4h", lookback_bars=300):
    """
    Fetch OHLCV candles from Hyperliquid.

    Returns a DataFrame with columns: open, high, low, close, volume
    Indexed by timestamp (UTC).
    """
    interval_ms = {
        "1m": 60_000, "5m": 300_000, "15m": 900_000,
        "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000,
    }

    ms_per_bar = interval_ms.get(interval, 14_400_000)
    end_time = int(time.time() * 1000)
    start_time = end_time - (lookback_bars * ms_per_bar)

    resp = requests.post(HL_INFO_URL, json={
        "type": "candleSnapshot",
        "req": {
            "coin": symbol,
            "interval": interval,
            "startTime": start_time,
            "endTime": end_time,
        }
    }, timeout=30)
    resp.raise_for_status()
    data = resp.json()

    if not data:
        raise ValueError(f"No candle data for {symbol} {interval}")

    rows = []
    for c in data:
        rows.append({
            "timestamp": pd.to_datetime(c["t"], unit="ms", utc=True),
            "open": float(c["o"]),
            "high": float(c["h"]),
            "low": float(c["l"]),
            "close": float(c["c"]),
            "volume": float(c["v"]),
        })

    df = pd.DataFrame(rows).set_index("timestamp").sort_index()
    return df


def get_mid_price(symbol="BTC"):
    """Get current mid price."""
    resp = requests.post(HL_INFO_URL, json={"type": "allMids"}, timeout=10)
    resp.raise_for_status()
    price = float(resp.json().get(symbol, 0))
    if price == 0:
        raise ValueError(f"No price for {symbol}")
    return price


def get_position(address, symbol):
    """
    Get current position for a symbol.
    Returns dict with size, entry_price, pnl — or None if no position.
    """
    resp = requests.post(HL_INFO_URL, json={
        "type": "clearinghouseState",
        "user": address,
    }, timeout=10)
    resp.raise_for_status()
    state = resp.json()

    for pos in state.get("assetPositions", []):
        p = pos.get("position", {})
        if p.get("coin") == symbol and float(p.get("szi", 0)) != 0:
            return {
                "size": float(p["szi"]),
                "entry_price": float(p.get("entryPx", 0)),
                "pnl": float(p.get("unrealizedPnl", 0)),
            }
    return None


# ---------------------------------------------------------------
# WRITE: Orders (needs private key + SDK)
# ---------------------------------------------------------------

# Size and price decimal rules for Hyperliquid
SZ_DECIMALS = {"BTC": 5, "ETH": 4, "SOL": 2, "DOGE": 0, "WIF": 1, "PEPE": 0}
PX_DECIMALS = {"BTC": 1, "ETH": 2, "SOL": 3, "DOGE": 5, "WIF": 4, "PEPE": 8}


def create_exchange(private_key, mainnet=True):
    """
    Create Hyperliquid exchange client.
    Returns (exchange, wallet_address).

    Needs: pip install hyperliquid-python-sdk eth-account
    """
    from hyperliquid.exchange import Exchange
    from hyperliquid.utils import constants
    from eth_account import Account

    account = Account.from_key(private_key)
    url = constants.MAINNET_API_URL if mainnet else constants.TESTNET_API_URL
    exchange = Exchange(account, url)

    return exchange, account.address


def open_position(exchange, symbol, is_buy, size_usd, leverage=5, slippage_bps=50):
    """
    Open a new position. Buys or sells at market price.

    Parameters
    ----------
    exchange   : from create_exchange()
    symbol     : "BTC", "ETH", etc
    is_buy     : True = long, False = short
    size_usd   : position size in dollars
    leverage   : leverage multiplier
    slippage_bps : max slippage (50 = 0.5%)
    """
    mid = get_mid_price(symbol)
    size = round(size_usd / mid, SZ_DECIMALS.get(symbol, 3))

    exchange.update_leverage(leverage, symbol)

    # IOC limit order with slippage = market order behavior
    slip = slippage_bps / 10000
    px = round(mid * (1 + slip) if is_buy else mid * (1 - slip), PX_DECIMALS.get(symbol, 2))

    result = exchange.order(symbol, is_buy, size, px, {"limit": {"tif": "Ioc"}})
    side = "LONG" if is_buy else "SHORT"
    logger.info(f"Opened {side} {symbol}: {size} @ ~{px}")
    return result


def close_all(exchange, address, symbol, slippage_bps=50):
    """Close entire position for a symbol."""
    pos = get_position(address, symbol)
    if pos is None:
        logger.info(f"No position to close for {symbol}")
        return None

    size = abs(pos["size"])
    is_buy = pos["size"] < 0  # short → buy to close, long → sell to close

    mid = get_mid_price(symbol)
    slip = slippage_bps / 10000
    px = round(mid * (1 + slip) if is_buy else mid * (1 - slip), PX_DECIMALS.get(symbol, 2))

    result = exchange.order(symbol, is_buy, size, px, {"limit": {"tif": "Ioc"}}, reduce_only=True)
    logger.info(f"Closed {symbol} position: {size}")
    return result


def set_stop_loss(exchange, address, symbol, is_long, stop_price):
    """
    Place a stop-loss order on Hyperliquid using trigger order.

    Parameters
    ----------
    exchange   : from create_exchange()
    address    : wallet address (needed to look up position size)
    symbol     : coin symbol
    is_long    : True if protecting a long (stop sells), False if protecting short (stop buys)
    stop_price : trigger price
    """
    # Get actual position size so the stop closes the exact amount
    pos = get_position(address, symbol)
    if pos is None:
        logger.warning(f"No position found for {symbol}, can't set stop")
        return None

    size = abs(pos["size"])
    is_buy = not is_long  # long → sell stop, short → buy stop
    trigger_px = round(stop_price, PX_DECIMALS.get(symbol, 2))

    order_type = {
        "trigger": {
            "triggerPx": str(trigger_px),
            "isMarket": True,
            "tpsl": "sl",
        }
    }

    # Limit price with slippage for the fill
    slip = 0.01  # 1% slippage allowance
    limit_px = round(
        trigger_px * (1 - slip) if is_long else trigger_px * (1 + slip),
        PX_DECIMALS.get(symbol, 2),
    )

    result = exchange.order(
        symbol, is_buy, size, limit_px, order_type, reduce_only=True
    )
    logger.info(f"Stop loss set for {symbol} at {trigger_px} (size: {size})")
    return result


def cancel_all_orders(exchange, symbol):
    """Cancel all open orders for a symbol (including trigger/stop orders)."""
    try:
        result = exchange.cancel_all_orders(symbol)
        logger.info(f"Cancelled all orders for {symbol}")
        return result
    except Exception as e:
        logger.warning(f"Cancel orders failed: {e}")
        return None
