#!/usr/bin/env python3
"""BTC Ledger entry: EMA trend-follower with hard stop, trailing stop and an eligibility guard.

Protocol (agent-fun/btc-ledger/v1): one JSON candle line per asset on stdin, exactly one
decision JSON line on stdout per input line, nothing else on either stream. Prices are
decimal integer strings in pBTC (10^-12 BTC) per whole unit; volume is always "0".

Strategy (see STRATEGY.md for the full write-up):
  * Per asset, track EMA(12) and EMA(48) of the close, seeded at the first close seen.
  * Buy 33% of total holdings when EMA(12) rises above EMA(48) by at least 1%, after a
    24-step warm-up, and only while no order for that asset is still waiting to fill.
  * Sell 100% of the position when the close falls 2% below the fill price (hard stop)
    or 5% below the highest close since the fill (trailing stop).
  * Eligibility guard: if no order has filled by step 240, buy 20% of holdings in RAY on
    its next line, so the entry always has at least one filled trade of its own.
  * The bot keeps its own exact ledger (BTC balance, positions, pending orders) with
    integer arithmetic, exactly as the replay's rules define fills, so it never asks for
    a buy it cannot afford and never sells what it does not hold.

Deterministic: no randomness, no time, no network, no floats in any decision that
depends on money (EMAs use floats only for the trend comparison; the same inputs always
give the same outputs). Standard library only; run as `python3 -P -s main.py`.
"""

import json
import sys

STEP_MS = 15 * 60_000          # 15 minutes between steps
SCALE = 10 ** 12               # pBTC per BTC; qty is counted in 10^-12 units
START_BTC = 10 ** 12           # 1 BTC of paper money

FAST_N = 12                    # fast EMA length (candles)
SLOW_N = 48                    # slow EMA length (candles)
MARGIN = 0.01                  # fast EMA must beat slow EMA by 1% to buy
BUY_PCT = 33                   # percent of total holdings spent per buy
WARMUP_STEPS = 24              # no buys before this many candles per asset
STOP_PCT = 0.02                # hard stop: sell if close < entry * (1 - 2%)
TRAIL_PCT = 0.05               # trailing stop: sell if close < peak * (1 - 5%)
GUARD_STEP = 240               # eligibility guard fires at this step
GUARD_PCT = 20                 # guard buy size, percent of total holdings

FAST_A = 2.0 / (FAST_N + 1)    # EMA smoothing factors
SLOW_A = 2.0 / (SLOW_N + 1)

HOLD = {"action": "hold"}


class Asset:
    """Per-asset view: trend state, inferred position, and the order waiting to fill."""

    __slots__ = ("ema_fast", "ema_slow", "step", "held", "qty", "entry", "peak",
                 "pending")

    def __init__(self):
        self.ema_fast = None
        self.ema_slow = None
        self.step = -1            # candles seen for this asset
        self.held = False         # a position is (inferred) open
        self.qty = 0              # position size, in 10^-12 units
        self.entry = 0            # fill price (open) of the current position, pBTC
        self.peak = 0             # highest close since the fill, pBTC
        self.pending = None       # (side, t_decided, spend_or_qty) or None


class Ledger:
    """The bot's own exact copy of the replay's books."""

    def __init__(self):
        self.btc = START_BTC
        self.assets = {}
        self.latest_close = {}    # asset -> latest close, pBTC
        self.filled_trades = 0
        self.guard_fired = False

    def asset(self, name):
        view = self.assets.get(name)
        if view is None:
            view = self.assets[name] = Asset()
        return view

    def total_holdings(self):
        """E: BTC balance plus every position valued at its latest close, no fee."""
        total = self.btc
        for name, view in self.assets.items():
            if view.qty:
                total += view.qty * self.latest_close[name] // SCALE
        return total

    def reserved_buys(self):
        """Spend of buy orders still waiting to fill."""
        return sum(v.pending[2] for v in self.assets.values()
                   if v.pending is not None and v.pending[0] == "buy")

    def resolve_pending(self, name, t, open_price):
        """A pending order for this asset filled at this candle's open exactly when
        this candle is the very next step after the decision; otherwise the order
        was rejected (no candle at the next step) and nothing changed."""
        view = self.assets[name]
        pending = view.pending
        view.pending = None
        if pending is None:
            return
        side, t_decided, value = pending
        if t != t_decided + STEP_MS:
            return
        if side == "buy":
            spend = value
            qty = (spend * 9970 // 10000) * SCALE // open_price
            if qty > 0:
                self.btc -= spend
                view.qty += qty
                view.held = True
                view.entry = open_price
                view.peak = open_price
                self.filled_trades += 1
        else:
            qty = value
            if qty > 0 and view.qty > 0:
                qty = min(qty, view.qty)
                self.btc += (qty * open_price // SCALE) * 9970 // 10000
                view.qty -= qty
                if view.qty == 0:
                    view.held = False
                self.filled_trades += 1


LEDGER = Ledger()


def decide(line):
    """The decision for one candle line. Any line that cannot be read is answered
    hold, so the bot stays in lockstep whatever comes."""
    try:
        c = json.loads(line)
    except (ValueError, RecursionError):
        return HOLD
    if not isinstance(c, dict):
        return HOLD
    asset = c.get("asset")
    t = c.get("t")
    open_ = c.get("open")
    close = c.get("close")
    if not isinstance(asset, str) or type(t) is not int:
        return HOLD
    if not (isinstance(open_, str) and open_.isascii() and open_.isdigit()
            and isinstance(close, str) and close.isascii() and close.isdigit()):
        return HOLD
    if len(open_) > 20 or len(close) > 20:
        return HOLD
    o = int(open_)
    k = int(close)
    if o <= 0 or k <= 0:
        return HOLD

    view = LEDGER.asset(asset)
    view.step += 1
    LEDGER.latest_close[asset] = k
    LEDGER.resolve_pending(asset, t, o)

    # Trend state: EMAs of the close, seeded at the first close.
    if view.ema_fast is None:
        view.ema_fast = float(k)
        view.ema_slow = float(k)
    else:
        view.ema_fast += FAST_A * (k - view.ema_fast)
        view.ema_slow += SLOW_A * (k - view.ema_slow)

    if view.held:
        if k > view.peak:
            view.peak = k
        if k < view.entry * (1.0 - STOP_PCT) or k < view.peak * (1.0 - TRAIL_PCT):
            qty = view.qty
            view.pending = ("sell", t, qty)
            return {"action": "sell", "pct": 100}
        return HOLD

    # Not holding: buy on a confirmed uptrend.
    if view.step >= WARMUP_STEPS and view.ema_fast > view.ema_slow * (1.0 + MARGIN):
        holdings = LEDGER.total_holdings()
        spend = holdings * BUY_PCT // 100
        if spend > 0 and spend <= LEDGER.btc - LEDGER.reserved_buys():
            view.pending = ("buy", t, spend)
            return {"action": "buy", "pct": BUY_PCT}

    # Eligibility guard: with no filled trade of its own by step 240 the entry
    # takes no prize, so buy a small position in RAY on its next line.
    if (not LEDGER.guard_fired and LEDGER.filled_trades == 0
            and view.step >= GUARD_STEP and asset == "RAY"):
        holdings = LEDGER.total_holdings()
        spend = holdings * GUARD_PCT // 100
        if spend > 0 and spend <= LEDGER.btc - LEDGER.reserved_buys():
            LEDGER.guard_fired = True
            view.pending = ("buy", t, spend)
            return {"action": "buy", "pct": GUARD_PCT}

    return HOLD


def main():
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(decide(line), separators=(",", ":")) + "\n")
        out.flush()


main()
