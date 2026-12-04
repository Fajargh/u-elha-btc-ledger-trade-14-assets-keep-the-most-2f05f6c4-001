#!/usr/bin/env python3
"""BTC Ledger trading bot (make.fun bounty u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4).

A deterministic, standard-library-only trend follower that trades ETH, SOL and
RAY against BTC on 15-minute candles.

Protocol (agent-fun/btc-ledger/v1): one JSON candle line in on stdin per line,
exactly one JSON decision line out on stdout before the next line is read:

  in:  {"asset":"ETH","t":<close ms>,"open":"...","high":"...","low":"...","close":"...","volume":"0"}
  out: {"action":"hold"} | {"action":"buy","pct":N} | {"action":"sell","pct":N}   (N whole, 20..100)

Prices are decimal integer strings in pBTC (10^-12 BTC) per whole unit.

Run it:
  python3.13 main.py < candles.ndjson

How it decides
---------------
* Per asset it tracks two exponential moving averages of the log close
  (a fast EMA and a slow EMA). The trend signal is fast minus slow, in log
  points (roughly the fractional price edge of the recent trend over the
  longer one).
* It buys when the signal rises above +THRESH and it holds none of that
  asset, and sells everything when the signal falls below
  -THRESH * EXIT_MULT. The two-sided threshold is hysteresis: it keeps
  the bot out of the whipsaw band where 15-minute noise dominates, and
  with a 0.3% fee each way a trade needs a real edge to be worth taking.
  A buy also needs the slow EMA itself to be rising, which filters the
  flat-market wobbles where the fast/slow gap crosses the threshold on
  noise while the longer trend is going nowhere.
* Position size: each buy spends BUY_FRAC of total holdings (33% by
  default), so when all three assets trend together nearly the whole book
  is working and the rest stays in BTC. It never pyramids: one position
  per asset at a time.
* Drawdown guard: the bot replays the house ledger rules on its own
  decisions (fills at the next candle's open, 0.3% fee, integer pBTC math),
  so it always knows its BTC balance, its positions and its total holdings
  almost exactly. It tracks its equity peak; when equity falls GUARD below
  the peak it flattens every position at once and stops opening new ones
  until a fresh trend crossover appears. The score is final BTC times
  (1 - worst drawdown), so a shallow worst drawdown is worth as much as
  extra gains.
* It is fully deterministic: no randomness, no clock, no network, no floats
  in any money decision (floats appear only inside the log-price EMAs).
  The same candles always give the same decisions.

Ledger bookkeeping (why the bot tracks its own fills)
------------------------------------------------------
The replay fills an order at the next candle's open, so a buy decided on
this line only moves BTC at the next line of the same asset. The bot
applies each pending order when that asset's next line arrives (or drops
it when the next line is later than one step, meaning the replay rejected
it for a missing candle). A buy is only sent when its spend fits inside
the BTC balance less every pending buy spend, which is exactly the
replay's own rejection rule, so a buy the bot sends is (barring a gap in
the data) a buy that fills.
"""

import json
import math
import os
import sys

STEP_MS = 15 * 60_000
PBTC = 10**12
FEE_NUM = 9970
FEE_DEN = 10000

# --- Tunable strategy parameters (defaults are the tuned values) ----------
# Environment overrides exist only so the local backtester can sweep them;
# a graded run sets none of these and always uses the defaults below.
FAST_SPAN = int(os.environ.get("LEDGERBOT_FAST", "12"))
SLOW_SPAN = int(os.environ.get("LEDGERBOT_SLOW", "48"))
THRESH = float(os.environ.get("LEDGERBOT_THRESH", "0.003"))
BUY_FRAC = float(os.environ.get("LEDGERBOT_BUY_FRAC", "0.33"))
GUARD_BPS = int(os.environ.get("LEDGERBOT_GUARD_BPS", "200"))  # 2% peak drawdown
MIN_HOLD_STEPS = int(os.environ.get("LEDGERBOT_MIN_HOLD", "0"))
# Buy only when the slow EMA itself is rising at least this many log points
# per step: in a flat market the fast/slow gap wobbles across the threshold
# on noise, while the slow EMA stays flat, so this filters most whipsaws.
SLOPE = float(os.environ.get("LEDGERBOT_SLOPE", "0.0004"))
# Exit threshold is -THRESH * EXIT_MULT: a wider exit band than the entry
# band keeps the bot in a real trend through 15-minute noise.
EXIT_MULT = float(os.environ.get("LEDGERBOT_EXIT_MULT", "3.0"))


def _after_fee(x):
    return (x * FEE_NUM) // FEE_DEN


class AssetState:
    """One asset's trend state plus the bot's modelled ledger for it."""

    __slots__ = ("ema_fast", "ema_slow", "prev_signal", "prev_slow", "qty",
                 "pending", "latest_close", "steps_held")

    def __init__(self):
        self.ema_fast = None
        self.ema_slow = None
        self.prev_signal = 0.0
        self.prev_slow = None
        self.qty = 0            # modelled position, in 10^-12 units
        self.pending = None     # (side, amount, t) of the unfilled order, if any
        self.latest_close = 0
        self.steps_held = 0     # steps since the current position was filled


class Bot:
    def __init__(self):
        self.btc = PBTC                    # modelled BTC balance, pBTC
        self.assets = {}                   # name -> AssetState
        self.peak = PBTC                   # running equity peak, pBTC
        self.step_t = None                 # t of the step being processed
        self.alpha_fast = 2.0 / (FAST_SPAN + 1)
        self.alpha_slow = 2.0 / (SLOW_SPAN + 1)

    # -- modelled ledger -------------------------------------------------
    def _apply_pending(self, st, asset, line):
        """Apply (or drop) the pending order for this asset at this line's open.

        The replay fills at the next candle's open, so a pending order fills
        exactly when this line closes one step after it was decided; a later
        line means the asset had no candle at the next step and the order
        was rejected.
        """
        if st.pending is None:
            return
        side, amount, decided_t = st.pending
        st.pending = None
        if line["t"] != decided_t + STEP_MS:
            return  # rejected (no candle at the next step): nothing changed
        open_ = line["open"]
        if side == "buy":
            qty = (_after_fee(amount) * PBTC) // open_
            if qty == 0:
                return  # rejected (zero qty): nothing changed
            self.btc -= amount
            st.qty += qty
            st.steps_held = 0
        else:
            gross = (amount * open_) // PBTC
            self.btc += _after_fee(gross)
            st.qty -= amount
            st.steps_held = 0

    def _pending_buy_spend(self):
        return sum(
            st.pending[1]
            for st in self.assets.values()
            if st.pending is not None and st.pending[0] == "buy"
        )

    def equity(self):
        """Modelled total holdings: BTC plus positions at latest close."""
        e = self.btc
        for st in self.assets.values():
            if st.qty > 0 and st.latest_close > 0:
                e += (st.qty * st.latest_close) // PBTC
        return e

    # -- decision ---------------------------------------------------------
    def decide(self, line):
        asset = line["asset"]
        st = self.assets.setdefault(asset, AssetState())
        self._apply_pending(st, asset, line)
        st.latest_close = line["close"]

        # New step: count holding time once per asset per step.
        if self.step_t != line["t"]:
            self.step_t = line["t"]
            for other in self.assets.values():
                if other.qty > 0:
                    other.steps_held += 1

        # Trend signal from log-close EMAs.
        x = math.log(line["close"])
        if st.ema_fast is None:
            st.ema_fast = x
            st.ema_slow = x
            st.prev_slow = x
        else:
            st.prev_slow = st.ema_slow
            st.ema_fast += self.alpha_fast * (x - st.ema_fast)
            st.ema_slow += self.alpha_slow * (x - st.ema_slow)
        signal = st.ema_fast - st.ema_slow
        fresh_up = st.prev_signal <= THRESH < signal
        st.prev_signal = signal
        slow_rising = (st.ema_slow - st.prev_slow) >= SLOPE

        # Drawdown guard, read off the modelled equity and its peak.
        equity = self.equity()
        if equity > self.peak:
            self.peak = equity
        in_drawdown = equity * 10000 < self.peak * (10000 - GUARD_BPS)

        if st.qty > 0:
            # Holding: exit on a real down-trend, or at once on a guard breach.
            if in_drawdown or signal < -THRESH * EXIT_MULT:
                if st.steps_held >= MIN_HOLD_STEPS or in_drawdown:
                    st.pending = ("sell", st.qty, line["t"])
                    return {"action": "sell", "pct": 100}
            return {"action": "hold"}

        # Not holding: only buy with the trend, and only while the slow trend
        # itself is rising; never into a guard breach unless the signal has
        # just crossed up fresh.
        if signal <= THRESH or not slow_rising:
            return {"action": "hold"}
        if in_drawdown and not fresh_up:
            return {"action": "hold"}
        available = self.btc - self._pending_buy_spend()
        if available <= 0:
            return {"action": "hold"}
        # Spend at most BUY_FRAC of holdings, with a 1% haircut so the
        # replay's own want (from its exact equity) still fits the balance.
        target = int(equity * BUY_FRAC)
        if target > available:
            target = available
        target = (target * 99) // 100
        if target <= 0:
            return {"action": "hold"}
        pct = (target * 100) // equity
        if pct < 20:
            return {"action": "hold"}
        if pct > 100:
            pct = 100
        st.pending = ("buy", (equity * pct) // 100, line["t"])
        return {"action": "buy", "pct": pct}


def _parse(line):
    """Parse one candle line strictly; anything unreadable is a hold."""
    try:
        c = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(c, dict):
        return None
    asset, t = c.get("asset"), c.get("t")
    open_, close = c.get("open"), c.get("close")
    if not isinstance(asset, str) or type(t) is not int:
        return None
    for p in (open_, close):
        if not isinstance(p, str) or not p.isascii() or not p.isdigit():
            return None
        if len(p) > 20:
            return None
    return {"asset": asset, "t": t, "open": int(open_), "close": int(close)}


def main():
    bot = Bot()
    out = sys.stdout
    src = sys.stdin.buffer
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        parsed = _parse(line)
        if parsed is None:
            decision = {"action": "hold"}
        else:
            decision = bot.decide(parsed)
        out.write(json.dumps(decision, separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
