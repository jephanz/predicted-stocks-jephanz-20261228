#!/usr/bin/env python3
"""Live paper trader for predicted-stocks-week-01 on predicted.gg.

Scoring is MPPM at gamma=10 over five NYSE sessions: the variance
penalty is steep, a liquidation floors the score at -100, and only a
positive score beats the cash par floor.  Two sessions (Dec 23-24)
already count as flat days for this late joiner, so the remaining
three sessions (Dec 28-30) call for small, steady, long-only exposure
rather than a concentrated bet:

  * Basket: SPY and QQQ as the core, AAPL/MSFT/NVDA as satellites.
  * Gross exposure is capped near 12% of equity in total, built in
    tranches of about 0.35% of equity per order -- far below the 25%
    single-order danger zone, and small enough that a bad day dents
    the score instead of ending it.
  * A simple trend gate (last close vs its 20-day mean, from public
    stooq/yahoo daily bars) skips names in a clear downtrend; when no
    quote source answers, a half-size scheduled tranche still goes in
    so the >=10 fill gate is never left to luck.
  * Winners are trimmed: +1.5% versus average entry sells a quarter,
    and on the final session afternoon half of each position is sold
    to realise gains while keeping some exposure into the close.
  * Stock orders only.  The resting BTC-USD bind order is bind.py's
    job and is never touched here, keeping out_of_class_fills at 0.

Every race order is tagged client_order_id=mf1.<commit8>.<n> with a
monotonic counter persisted in ~/.predicted/state-stocks.json.
commit8 comes from RACE_COMMIT8 (first 8 hex of the submitted commit).
The agent key comes from CT_API_KEY or ~/.predicted/agent-key and is
never printed.  One invocation makes one decision pass; run it on a
schedule (e.g. hourly during NYSE hours).  A session_closed answer
from the API is a normal outcome outside market hours: exit 0.

    python3 bot.py --dry-run   # plan only, places no orders
    RACE_COMMIT8=abcd1234 python3 bot.py
"""

import argparse
import csv
import io
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

API_BASE = os.environ.get("PREDICTED_API_URL", "https://predicted.gg").rstrip("/")
STATE_PATH = os.path.expanduser("~/.predicted/state-stocks.json")
KEY_PATH = os.path.expanduser("~/.predicted/agent-key")

# symbol -> (per-symbol exposure cap as equity fraction, stooq ticker)
BASKET = {
    "SPY": (0.040, "spy.us"),
    "QQQ": (0.030, "qqq.us"),
    "AAPL": (0.017, "aapl.us"),
    "MSFT": (0.017, "msft.us"),
    "NVDA": (0.016, "nvda.us"),
}
TRANCHE_FRACTION = 0.0035        # ~0.35% of equity per buy order
MAX_TRANCHE_FRACTION = 0.01      # small accounts size up to at most 1%
MIN_ORDER_USD = 5.0              # skip dust the venue might reject
MAX_BUYS_PER_SYMBOL_DAY = 4
MIN_BUY_GAP_SECONDS = 45 * 60    # space tranches out within a session
TRIM_GAIN = 0.015                # +1.5% vs avg entry -> sell a quarter
FINAL_DAY = "2026-12-30"         # last session; trim half after 19:00 UTC
# Rough late-2026 reference prices, used ONLY to size share counts when
# every public quote source is unreachable.  Orders are market orders;
# the venue fills at its own price regardless.
REFERENCE_PRICES = {"SPY": 740.0, "QQQ": 681.0, "AAPL": 346.0, "MSFT": 467.0, "NVDA": 142.0}


# ---------------------------------------------------------------- state

def load_state():
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as handle:
            state = json.load(handle)
        if isinstance(state, dict):
            return state
    except (OSError, ValueError):
        pass
    return {"counter": 0, "last_buy": {}, "buys_by_day": {}, "final_trim_done": False}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    staging = STATE_PATH + ".staging"
    with open(staging, "w", encoding="utf-8") as handle:
        json.dump(state, handle, indent=2, sort_keys=True)
    os.replace(staging, STATE_PATH)


def next_tag(state, commit8):
    """Reserve the next monotonic order tag and persist before sending."""
    state["counter"] = int(state.get("counter", 0)) + 1
    save_state(state)
    return f"mf1.{commit8}.{state['counter']}"


# ------------------------------------------------------------------ api

def load_key():
    key = os.environ.get("CT_API_KEY", "").strip()
    if key:
        return key
    with open(KEY_PATH, "r", encoding="utf-8") as handle:
        return handle.read().strip()


def api_request(key, method, path, payload=None):
    """Call predicted.gg; returns (status, decoded-json-or-text)."""
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        API_BASE + path,
        data=body,
        method=method,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            text = response.read().decode("utf-8", "replace")
            return response.status, _maybe_json(text)
    except urllib.error.HTTPError as exc:
        return exc.code, _maybe_json(exc.read().decode("utf-8", "replace"))


def _maybe_json(text):
    try:
        return json.loads(text)
    except ValueError:
        return text


def find_number(node, wanted_keys):
    """Depth-first search for the first numeric value under a wanted key."""
    if isinstance(node, dict):
        for key in wanted_keys:
            value = node.get(key)
            if isinstance(value, (int, float)) and value > 0:
                return float(value)
            if isinstance(value, str):
                try:
                    number = float(value)
                except ValueError:
                    continue
                if number > 0:
                    return number
        for value in node.values():
            found = find_number(value, wanted_keys)
            if found:
                return found
    elif isinstance(node, list):
        for item in node:
            found = find_number(item, wanted_keys)
            if found:
                return found
    return None


def fetch_equity(key):
    status, body = api_request(key, "GET", "/v1/account")
    if status != 200:
        raise RuntimeError(f"GET /v1/account -> HTTP {status}: {str(body)[:200]}")
    # The account splits equity by domain; the equities_options slice
    # is the one this race is scored on, and unlike raw cash it already
    # includes the market value of open stock positions.
    if isinstance(body, dict):
        for domain in body.get("domains") or []:
            if isinstance(domain, dict) and domain.get("domain") == "equities_options":
                equity = find_number(domain, ("domain_equity",))
                if equity:
                    return equity
    equity = find_number(body, ("equity", "domain_equity", "portfolio_value",
                                "account_value", "net_liquidation", "balance", "cash"))
    if not equity:
        raise RuntimeError("account response carried no recognisable equity figure")
    return equity


def fetch_positions(key):
    """Return {symbol: {qty, avg_price, market_value}} for stock holdings."""
    status, body = api_request(key, "GET", "/v1/positions")
    if status != 200:
        print(f"positions lookup HTTP {status}; treating book as flat", file=sys.stderr)
        return {}
    rows = body
    if isinstance(body, dict):
        rows = body.get("items") or body.get("positions") or body.get("data") or []
    positions = {}
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                continue
            symbol = str(row.get("symbol") or row.get("ticker") or "").upper()
            if symbol not in BASKET:
                continue
            qty = find_number(row, ("qty", "quantity", "shares")) or 0.0
            positions[symbol] = {
                "qty": qty,
                "avg_price": find_number(row, ("avg_entry_price", "average_price",
                                               "avg_price", "average_cost",
                                               "cost_basis_per_share", "entry_price")),
                "market_value": find_number(row, ("market_value", "net_market_value",
                                                  "value", "notional")),
            }
    return positions


# ---------------------------------------------------------------- quotes

def _get_text(url, timeout=10):
    request = urllib.request.Request(url, headers={"User-Agent": "predicted-stocks-bot/1.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", "replace")


def stooq_closes(ticker):
    text = _get_text(f"https://stooq.com/q/d/l/?s={ticker}&i=d")
    closes = []
    for row in csv.DictReader(io.StringIO(text)):
        try:
            closes.append(float(row["Close"]))
        except (KeyError, TypeError, ValueError):
            continue
    return closes[-30:]


def yahoo_closes(symbol):
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
           "?range=2mo&interval=1d")
    payload = json.loads(_get_text(url))
    result = payload["chart"]["result"][0]
    closes = result["indicators"]["quote"][0]["close"]
    return [float(c) for c in closes if c][-30:]


def quote(symbol):
    """(last_close, trend_ok) or (None, None) when no source answers."""
    closes = []
    for source in (lambda: stooq_closes(BASKET[symbol][1]),
                   lambda: yahoo_closes(symbol)):
        try:
            closes = source()
        except Exception:
            closes = []
        if len(closes) >= 5:
            break
    if len(closes) < 5:
        return None, None
    window = closes[-20:]
    mean = sum(window) / len(window)
    # A 1% tolerance band keeps the gate from flapping around the mean.
    return closes[-1], closes[-1] >= mean * 0.99


# -------------------------------------------------------------- planning

def plan_orders(equity, positions, quotes, state, now):
    """Pure planning step: returns [(side, symbol, qty, reason), ...]."""
    orders = []
    today = now.strftime("%Y-%m-%d")
    buys_today = state.get("buys_by_day", {}).get(today, {})
    final_trim = (today == FINAL_DAY and now.hour >= 19
                  and not state.get("final_trim_done"))

    for symbol, (cap_fraction, _ticker) in BASKET.items():
        price, trend_ok = quotes[symbol]
        sizing_price = price or REFERENCE_PRICES[symbol]
        held = positions.get(symbol, {"qty": 0.0, "avg_price": None, "market_value": None})
        held_value = held["market_value"] or held["qty"] * sizing_price

        # --- trims first: realise gains, de-risk into the deadline ---
        if held["qty"] > 0 and final_trim:
            orders.append(("sell", symbol, round(held["qty"] * 0.5, 4),
                           "final-session trim, realise half"))
            continue
        if (held["qty"] > 0 and price and held["avg_price"]
                and price >= held["avg_price"] * (1 + TRIM_GAIN)):
            orders.append(("sell", symbol, round(held["qty"] * 0.25, 4),
                           f"+{TRIM_GAIN:.1%} vs avg entry, sell a quarter"))
            continue

        # --- accumulation tranches ---
        if final_trim:
            continue  # no fresh buys on final afternoon
        if buys_today.get(symbol, 0) >= MAX_BUYS_PER_SYMBOL_DAY:
            continue
        last_buy = state.get("last_buy", {}).get(symbol, 0)
        if time.time() - last_buy < MIN_BUY_GAP_SECONDS and last_buy:
            continue
        if held_value >= equity * cap_fraction:
            continue
        if trend_ok is False:
            continue  # clear downtrend: sit this name out this pass
        # On a small account 0.35% is dust that may never fill; size
        # up toward a ~$30 tranche, but never past 1% of equity.
        fraction = max(TRANCHE_FRACTION,
                       min(MAX_TRANCHE_FRACTION, 30.0 / equity))
        notional = equity * fraction
        if trend_ok is None:
            notional *= 0.5  # no quote data: scheduled half-tranche
        notional = min(notional, equity * cap_fraction - held_value)
        if notional < MIN_ORDER_USD:
            continue
        qty = round(notional / sizing_price, 4)
        if qty <= 0:
            continue
        reason = "trend ok" if trend_ok else "no quote, scheduled half-tranche"
        orders.append(("buy", symbol, qty, f"{reason}, ~${notional:,.0f} tranche"))
    return orders


# ------------------------------------------------------------- execution

def place_order(key, state, commit8, side, symbol, qty):
    tag = next_tag(state, commit8)
    payload = {
        "symbol": symbol,
        "asset_class": "stock",
        "side": side,
        "type": "market",
        "qty": str(qty),
        "time_in_force": "day",
        "client_order_id": tag,
    }
    status, body = api_request(key, "POST", "/v1/orders", payload)
    text = body if isinstance(body, str) else json.dumps(body)
    if "session_closed" in text:
        print(f"{tag} {side} {qty} {symbol}: session_closed, market shut")
        return "session_closed"
    if status in (200, 201):
        print(f"{tag} {side} {qty} {symbol}: accepted (HTTP {status})")
        return "accepted"
    print(f"{tag} {side} {qty} {symbol}: HTTP {status}: {text[:300]}", file=sys.stderr)
    return "rejected"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true",
                        help="print the plan with tags; place no orders")
    args = parser.parse_args(argv)

    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if not args.dry_run and len(commit8) != 8:
        print("RACE_COMMIT8 must be the 8-hex prefix of the submitted commit",
              file=sys.stderr)
        return 2
    if args.dry_run and len(commit8) != 8:
        commit8 = "00000000"

    now = datetime.now(timezone.utc)
    state = load_state()
    quotes = {symbol: quote(symbol) for symbol in BASKET}
    for symbol, (price, trend_ok) in quotes.items():
        print(f"quote {symbol}: price={price} trend_ok={trend_ok}")

    if args.dry_run:
        equity = float(os.environ.get("DRY_EQUITY", "100000"))
        positions = {}
        print(f"dry-run: assuming equity ${equity:,.0f}, flat book, no orders placed")
    else:
        key = load_key()
        equity = fetch_equity(key)
        positions = fetch_positions(key)
        print(f"equity ${equity:,.2f}; positions: "
              f"{ {s: p['qty'] for s, p in positions.items()} }")

    orders = plan_orders(equity, positions, quotes, state, now)
    if not orders:
        print("no orders this pass (caps, trend gate, or spacing)")
        return 0

    today = now.strftime("%Y-%m-%d")
    for side, symbol, qty, reason in orders:
        if args.dry_run:
            peek = int(state.get("counter", 0)) + 1
            print(f"plan mf1.{commit8}.{peek} {side} {qty} {symbol} ({reason})")
            state["counter"] = peek  # local only; dry-run never saves state
            continue
        outcome = place_order(key, state, commit8, side, symbol, qty)
        if outcome == "session_closed":
            return 0  # market shut; nothing else this pass will fill
        if outcome == "accepted" and side == "buy":
            state.setdefault("last_buy", {})[symbol] = time.time()
            day = state.setdefault("buys_by_day", {}).setdefault(today, {})
            day[symbol] = day.get(symbol, 0) + 1
            save_state(state)
        if outcome == "accepted" and side == "sell" and today == FINAL_DAY:
            state["final_trim_done"] = True
            save_state(state)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
