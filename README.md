# Two-Buyer Launch Sniper

[![Competition](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/competitions/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![Rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/ydhikaaa/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/rank.svg)](https://make.fun/competitions/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![Reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/ydhikaaa/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/reward.svg)](https://make.fun/competitions/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

A Pump.fun 6H paper-trading bot for the `pumpfun-replay/v2` harness.
It snipes fresh launches and banks small, fast wins — the dev window
rewards breadth and discipline, not big stakes on mature curves.

## Strategy

- **Launch sniper (the whole game):** buy a launch in its first 3
  slots, 0.10 SOL, only when exactly 2 distinct non-creator buyers
  have already piled in (real interest, but not a bundle — a launch
  bundled by many wallets is a dump in waiting), the creator's own buy
  is at most 2.5 SOL, the creator has not sold, and real SOL is
  0.3–30. Exit whole on +15% take-profit, −12% stop-loss, a 10-slot
  time limit, or the moment the creator sells.
- **Guardrail probes (backstop only):** 0.01 SOL round trips, paced in
  block time, keep the 20-coin / 200-fill minimums safe when the
  sniper leg is quiet.
- **Deterministic:** no clock, no randomness, insertion-ordered state
  only. The same batches reproduce byte-for-byte.

## Dev-window calibration (kit `grade-local`, `--driver process`)

| version | net PnL | trips | win rate | drawdown |
| --- | --- | --- | --- | --- |
| mature-curve momentum | −9.33 SOL | 101 | 13.9% | 94.4% |
| house momentum pilot | −9.61 SOL | 86 | 5.8% | 96.4% |
| sniper + runner + pre-grad | −1.75 SOL | 523 | 9.6% | 23.1% |
| pure sniper (this entry) | **−0.13 SOL** | 238 | 16.8% | 2.2% |

Guardrails met on dev: 178 coins hold a round trip ≥ 0.01 SOL over
222 round trips, max drawdown 2.2%, 0 rejected orders. The house
sniper pilot scores −0.49 SOL on the same window; this entry beats it
on the buyer filter (exactly 2 outside buyers) and keeps the same
fast bank/cut discipline. The runner and pre-graduation legs were
tested and dropped — on dev their give-backs cost more than their
3x rides pay.

## Run

```sh
python3.13 main.py
```

Entrypoint is `main.py` (Python 3.13) at the repo root, using the
kit-mandated `vendor/makefun_bot.py` shim. License: MIT.
