#!/usr/bin/env python3
"""Local backtester for the BTC Ledger bot.

Replicates the house engine in sim/btc-ledger/ledger.ts exactly, using
integer pBTC math throughout:

  * BTC-quoted candle: o = floor(a.o * 10^12 / btc.o), c = floor(a.c * 10^12 / btc.c)
    (same for h/l with the widened cross ratios from the rules).
  * Total holdings E = BTC balance + sum of positions at latest close.
  * Buy N: spend = floor(E * N / 100); rejected when spend > BTC balance less
    pending buy spends. Fills at the next candle's open:
    qty = floor(floor(spend * 9970 / 10000) * 10^12 / open).
  * Sell N: qty = floor(floor(E * N / 100) * 10^12 / latest close), or the whole
    position when that is as much or more. Fills at next open:
    proceeds = floor(floor(qty * open / 10^12) * 9970 / 10000).
  * Orders decided on the last step, or whose asset has no candle at the next
    step, never fill. Fills happen in decision order, before the next step's
    first line.
  * End: every position sold at its latest close with the 0.3% fee.
  * Score = floor(F * e_w / peak_w), drawdown_ppm = floor((peak_w - e_w) * 10^6 / peak_w).

The bot under test is run as a real subprocess over a pipe, one line in,
one decision line out, exactly like the grader's lockstep replay.

Usage:
  python3.13 backtest.py [--bot main.py] [--steps N] [--start S] [--env KEY=VAL ...]
  --steps/--start restrict the window to a slice of the 288 practice steps,
  for half-window validation.
"""

import gzip
import json
import os
import subprocess
import sys

KIT = "/home/hatch/workspace/makefun/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4-scratch/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4-kit"
DATASET = os.path.join(KIT, "dataset")
PBTC = 10 ** 12
START_PBTC = PBTC
STEP_MS = 15 * 60_000
UNIVERSE = ["ETH", "SOL", "RAY"]


def load_series(asset):
    rows = []
    with gzip.open(os.path.join(DATASET, "candles", asset + ".ndjson.gz"), "rt") as f:
        for line in f:
            rows.append(json.loads(line))
    return rows


def quoted_candles():
    """Return steps: list of 288 steps, each a list of dicts {asset, t, o, h, l, c}
    in BTC-quoted pBTC, in universe order."""
    btc = load_series("BTC")
    steps = []
    per_asset = {}
    for a in UNIVERSE:
        rows = load_series(a)
        per_asset[a] = [
            {
                "asset": a,
                "t": r["t"],
                "o": int(r["o"]) * PBTC // int(b["o"]),
                "h": max(
                    int(r["o"]) * PBTC // int(b["o"]),
                    int(r["c"]) * PBTC // int(b["c"]),
                    int(r["h"]) * PBTC // int(b["l"]),
                ),
                "l": min(
                    int(r["o"]) * PBTC // int(b["o"]),
                    int(r["c"]) * PBTC // int(b["c"]),
                    int(r["l"]) * PBTC // int(b["h"]),
                ),
                "c": int(r["c"]) * PBTC // int(b["c"]),
            }
            for r, b in zip(rows, btc)
        ]
    for k in range(288):
        steps.append([per_asset[a][k] for a in UNIVERSE])
    return steps


def value(qty, price):
    return (qty * price) // PBTC


def after_fee(x):
    return (x * 9970) // 10000


class Engine:
    """Faithful port of ledger.ts LedgerEngine."""

    def __init__(self, steps):
        self.steps = steps
        self.btc = START_PBTC
        self.qty = {a: 0 for a in UNIVERSE}
        self.latest = {}
        self.curve = [START_PBTC]
        self.trades = 0
        self.rejected = 0
        self.pending = []  # dicts: asset, side, amount, step
        self.fills = []

    def equity(self):
        e = self.btc
        for a, q in self.qty.items():
            if q > 0:
                e += value(q, self.latest[a])
        return e

    def run(self, decide):
        last = len(self.steps) - 1
        for k, step in enumerate(self.steps):
            self._fill(k, step)
            for cd in step:
                self.latest[cd["asset"]] = cd["c"]
                self._decide_one(k, cd, decide(k, cd), k == last)
            self.curve.append(self.equity())
        for _ in self.pending:
            self.rejected += 1
        self.pending = []
        for a in UNIVERSE:
            q = self.qty[a]
            if q == 0:
                continue
            price = self.latest[a]
            gross = value(q, price)
            got = after_fee(gross)
            self.btc += got
            self.qty[a] = 0
            self.fills.append(("close", a, q, price, got))
        self.curve.append(self.btc)

    def _decide_one(self, k, cd, line, is_last):
        try:
            d = json.loads(line)
        except ValueError:
            self.rejected += 1
            return
        if not isinstance(d, dict) or d.get("action") == "hold":
            return
        if d.get("action") not in ("buy", "sell"):
            self.rejected += 1
            return
        pct = d.get("pct")
        if type(pct) is not int or not 20 <= pct <= 100:
            self.rejected += 1
            return
        if is_last:
            self.rejected += 1
            return
        want = (self.equity() * pct) // 100
        if d["action"] == "buy":
            waiting = sum(p["amount"] for p in self.pending if p["side"] == "buy")
            if want > self.btc - waiting:
                self.rejected += 1
                return
            self.pending.append({"asset": cd["asset"], "side": "buy", "amount": want, "step": k})
            return
        selling = sum(
            p["amount"]
            for p in self.pending
            if p["side"] == "sell" and p["asset"] == cd["asset"]
        )
        left = self.qty[cd["asset"]] - selling
        if left <= 0:
            self.rejected += 1
            return
        q = (want * PBTC) // cd["c"]
        if q == 0:
            self.rejected += 1
            return
        self.pending.append(
            {"asset": cd["asset"], "side": "sell", "amount": min(q, left), "step": k}
        )

    def _fill(self, k, step):
        opens = {cd["asset"]: cd["o"] for cd in step}
        for p in self.pending:
            open_ = opens.get(p["asset"])
            if open_ is None:
                self.rejected += 1
                continue
            if p["side"] == "buy":
                q = (after_fee(p["amount"]) * PBTC) // open_
                if q == 0:
                    self.rejected += 1
                    continue
                self.btc -= p["amount"]
                self.qty[p["asset"]] += q
                self.fills.append(("buy", p["asset"], q, open_, p["amount"]))
            else:
                gross = value(p["amount"], open_)
                got = after_fee(gross)
                self.btc += got
                self.qty[p["asset"]] -= p["amount"]
                self.fills.append(("sell", p["asset"], p["amount"], open_, got))
            self.trades += 1
        self.pending = []


def score_of(curve, trades):
    peak = curve[0]
    num, den = 1, 1
    for e in curve:
        if e > peak:
            peak = e
        if e * den < num * peak:
            num, den = e, peak
    final = curve[-1]
    return {
        "final": final,
        "score": (final * num) // den,
        "drawdown_ppm": ((den - num) * 1_000_000) // den,
        "trades": trades,
    }


def run_bot(bot_path, steps, env_extra):
    """Drive the bot subprocess lockstep over the steps; return decisions."""
    env = dict(os.environ)
    env.update(env_extra)
    proc = subprocess.Popen(
        [sys.executable, "-P", "-s", bot_path],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    decisions = []
    try:
        for step in steps:
            for cd in step:
                line = (
                    '{"asset":"%s","t":%d,"open":"%d","high":"%d","low":"%d",'
                    '"close":"%d","volume":"0"}'
                    % (cd["asset"], cd["t"], cd["o"], cd["h"], cd["l"], cd["c"])
                )
                proc.stdin.write(line + "\n")
                proc.stdin.flush()
                ans = proc.stdout.readline()
                if not ans:
                    raise RuntimeError("bot exited early / closed stdout")
                decisions.append(ans.strip())
    finally:
        proc.stdin.close()
        err = proc.stderr.read()
        rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"bot exited {rc}; stderr: {err[:2000]}")
    if err:
        print(f"bot stderr ({len(err)} bytes): {err[:500]}", file=sys.stderr)
    return decisions


def main():
    bot_path = "main.py"
    start, nsteps = 0, 288
    env_extra = {}
    args = sys.argv[1:]
    i = 0
    while i < len(args):
        if args[i] == "--bot":
            bot_path = args[i + 1]
            i += 2
        elif args[i] == "--steps":
            nsteps = int(args[i + 1])
            i += 2
        elif args[i] == "--start":
            start = int(args[i + 1])
            i += 2
        elif args[i] == "--env":
            k, v = args[i + 1].split("=", 1)
            env_extra[k] = v
            i += 2
        else:
            raise SystemExit(f"unknown arg {args[i]}")
    steps = quoted_candles()[start : start + nsteps]
    decisions = run_bot(bot_path, steps, env_extra)
    eng = Engine(steps)
    it = iter(decisions)
    eng.run(lambda k, cd: next(it))
    res = score_of(eng.curve, eng.trades)
    per_asset = {}
    for f in eng.fills:
        per_asset.setdefault(f[1], 0)
        if f[0] in ("buy", "sell"):
            per_asset[f[1]] += 1
    print(f"bot: {bot_path}  window: steps {start}..{start + nsteps - 1} ({nsteps} steps)")
    print(f"final BTC: {res['final']} pBTC ({res['final'] / PBTC:.6f} BTC)")
    print(f"worst drawdown: {res['drawdown_ppm']} ppm ({res['drawdown_ppm'] / 10000:.4f}%)")
    print(f"score: {res['score']} pBTC ({res['score'] / PBTC:.6f} BTC)")
    print(f"trades: {res['trades']}  rejected: {eng.rejected}  per-asset: {per_asset}")
    return res


if __name__ == "__main__":
    main()
