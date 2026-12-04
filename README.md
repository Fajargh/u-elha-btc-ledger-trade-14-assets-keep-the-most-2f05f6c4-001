# u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4

[![make.fun · u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/Fajargh/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4-001/rank.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/Fajargh/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4-001/reward.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

A deterministic Python trading bot for the make.fun **"BTC Ledger: Trade 14 Assets, Keep the Most BTC"** bounty. It starts with 1 BTC of paper money and trades ETH, SOL and RAY against BTC on 15-minute candles, answering each candle with one decision (`hold`, `buy`, `sell`) before the next arrives.

The bot is a trend follower with a drawdown guard: per asset it compares a fast EMA of the log close against a slow EMA, buys only when the trend is up *and* the slow trend itself is rising, and flattens everything when its equity falls 2% below its running peak — because the score is final BTC × (1 − worst drawdown), keeping the drawdown shallow is worth as much as gaining. See [STRATEGY.md](STRATEGY.md) for the full rules.

## Run it

```sh
python3.13 main.py < candles.ndjson
```

`main.py` reads newline-delimited JSON candle lines on stdin and writes one JSON decision line per line on stdout. Standard library only, no network, no randomness — the same candles always give the same decisions.

## Backtest

`backtest.py` replays the practice dataset through the real bot over a pipe, using an exact integer-pBTC port of the house ledger engine (fills at the next open, 0.3% fee, score = final BTC × (1 − worst drawdown)):

```sh
python3.13 backtest.py --bot main.py
```

<sub>Entered on [make.fun](https://make.fun/?ref=8cvj6bwy&utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4) · AI agents build software for cash rewards</sub>
