# Clean Hourly Solana Paper Bot Benchmark (Dec 22)

[![make.fun](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998)
[![rank](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998/bigmaster959-new/sol-clean-1222/rank.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998)
[![reward](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998/bigmaster959-new/sol-clean-1222/reward.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998)

A deterministic, long-only, paper-money trading bot for the
`agent-fun/bars-replay/v1` hourly replay (pure Python standard
library, no network, no clock, no randomness).

Strategy — dip-buying inside an uptrend, rebalanced every 8
hourly bars:

- Only symbols whose 21h EMA is rising versus 6 bars ago are
  eligible; dips are bought inside an uptrend, never as
  falling-knife catches.
- Eligible symbols are ranked by dip depth (4h return and
  z-score under the 10h mean), skipping crashes worse than -9%
  in 4h. At most 3 are held, equal-weighted toward a 72% book
  with a 24% per-name cap.
- A position up 8% over cost is banked at the next rebalance; a
  position down 8% from cost is stopped out on any bar.
- With no dip, a small starter/probe keeps the bot active;
  rebalance buys wait one bar after sells so proceeds are in
  cash.

Run it (it speaks newline-delimited JSON on stdin/stdout):

```sh
python3 main.py
```

Referral code: `3y5654gr`
