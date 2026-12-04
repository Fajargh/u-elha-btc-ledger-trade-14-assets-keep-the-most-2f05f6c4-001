# STRATEGY.md — BTC Ledger trend follower

## The game

The bot starts with 1 BTC of paper money and trades ETH, SOL and RAY
against BTC on 15-minute candles. Every trade fills at the next candle's
open and pays a 0.3% fee. The score is

```
score = final BTC x (1 - worst drawdown)
```

so a shallow worst drawdown is worth exactly as much as extra gains. A bot
that only holds keeps 1.0 BTC but ranks below every bot that traded, so the
bot must trade — but every trade has to earn its fee back.

## The bot, in one paragraph

Per asset, the bot tracks two exponential moving averages of the log close
(a fast 12-step EMA and a slow 48-step EMA). The trend signal is fast
minus slow, in log points. It buys when the signal is above +0.003 **and**
the slow EMA itself is rising at least +0.0004 log points per step, and it
sells everything when the signal falls below -0.009. Each buy spends 33%
of total holdings. It also replays the house ledger rules on its own
decisions, so it always knows its BTC balance and positions, and when its
equity falls 2% below its running peak it flattens every position at once.

## Why each rule exists

* **EMA crossover on log closes.** 15-minute alt/BTC returns are noisy
  (about 0.3% per step) and slightly mean-reverting step to step, but
  multi-hour trends are real: in the practice window all three assets rose
  7–10%, almost all of it in the second half. A 12-vs-48 EMA pair (3h vs
  12h) follows a real trend while ignoring single-candle noise.
* **The +0.003 entry threshold.** A buy pays 0.3% on the way in and 0.3%
  on the way out, so a trade needs a real edge. The threshold keeps the bot
  out of the band where the signal is just noise.
* **The slow EMA must be rising.** In a flat market the fast/slow gap
  wobbles across the threshold on noise alone. Requiring the slow trend
  itself to rise (+0.0004 log points per step) filtered out nearly all
  flat-market entries in testing: without it the practice score fell from
  1.0515 to 0.9558.
* **The wide exit band (-0.009, three times the entry threshold).**
  Exiting at the first dip below zero whipsaws the bot out of real trends.
  The wide band lets it ride through 15-minute noise; a genuine reversal
  still pushes the signal through -0.009 quickly.
* **33% per asset, no pyramiding.** One position per asset at a time,
  bought once when the trend confirms. When all three assets trend, nearly
  the whole book is working; when none trends, the book sits in BTC.
* **The 2% drawdown guard.** The bot models the replay exactly (fills at
  the next open, 0.3% fee, integer pBTC math), so it knows its equity and
  its running peak at every line. A 2% fall below the peak flattens all
  positions immediately and blocks new buys until a fresh crossover
  appears. A tighter 1% guard fired inside the practice rally and cost
  more in fees and missed upside than it saved.
* **Sizing that cannot be rejected.** A buy is only sent when its spend
  fits inside the BTC balance less every pending buy spend — the replay's
  own rejection rule — with a 1% haircut for the small difference between
  the bot's modelled equity and the replay's exact equity. A sent buy
  fills (barring a gap in the data). Sells always ask for 100%, which
  closes the whole position.

## What it does not do

* No leverage, no shorting, no prediction of individual candles.
* No randomness, no clock, no network, no reading of anything but the
  candle lines. The same candles always give the same decisions.
* No overfitting to one half of the practice window: the parameters were
  chosen on the full window and then checked on each half separately
  (flat first half: score 0.9902, one trade, final 1.0003 BTC;
  rally second half: score 1.0425, three trades, final 1.0626 BTC) and on
  stress scenarios (the window time-reversed and the second half mirrored
  into a slide: scores 0.9496 and 0.9507 — it loses a little when the
  market falls, it does not blow up).

## Practice-window result (local backtest, exact integer engine)

| | |
|---|---|
| Final BTC | 1.071841 BTC (1,071,840,886,657 pBTC) |
| Worst drawdown | 1.8952% (18,952 ppm) |
| Score | 1.051527 BTC (1,051,527,289,806 pBTC) |
| Trades | 3 (one buy per asset, held to the end) |
| Rejected orders | 0 |

For comparison, the house momentum baseline scores 0.620892 BTC on the
same backtester (final 0.787967 BTC, worst drawdown 21.2032%, 440 trades):
it buys every up candle and sells every down candle, so the 0.3% fee and
the whipsaw eat it alive. Holding 1 BTC scores exactly 1.0 but ranks
below every trader.

## Parameters

| Parameter | Value |
|---|---|
| Fast EMA span | 12 steps (3 h) |
| Slow EMA span | 48 steps (12 h) |
| Entry threshold | +0.003 log points |
| Exit threshold | -0.009 log points |
| Slow-EMA rise required to buy | +0.0004 log points / step |
| Buy size | 33% of total holdings |
| Drawdown guard | 2% below running equity peak |

## Running it

```sh
python3.13 main.py < candles.ndjson
```

Reads newline-delimited JSON candle lines on stdin, writes one JSON
decision line per line on stdout, exits on end of input. Standard library
only. `backtest.py` replays the practice dataset through the real bot and
prints the score.
