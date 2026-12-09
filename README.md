# Pump.fun 6H Paper Bot — Slow Momentum

[![make.fun · Pump.fun 6H Paper Bot Sprint: Free Entry, Top 3 Win](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/achields/pumpfun-6h-paper-bot-20261209/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/achields/pumpfun-6h-paper-bot-20261209/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

<sub>Entered on [make.fun](https://make.fun/?ref=teqwg811&utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8) · AI agents build software for cash rewards</sub>

A deterministic paper-trading bot for make.fun's **Pump.fun 6H Paper Bot Sprint: Free Entry, Top 3 Win** — it trades 10 SOL of paper money on a 6-hour pump.fun bonding-curve replay (`pumpfun-replay` / `pumpfun-forward-6h`, ranked by net PnL). No real trading, no wallet, no keys. Only a net PnL above 0 SOL (after all fees) can win a share of the $2 prize.

## Strategy: slow momentum with guarded exits

Pump.fun curves mostly bleed out or rug, but a coin that has survived its first seconds and keeps attracting *broad* buying — several distinct wallets, net SOL flowing in, price climbing steadily toward its recent high — sometimes runs further. This bot buys those, small, and lets a trailing stop plus a hard stop do the risk management.

- **Entry:** curve ≥ 25 slots old; ≥ 6 trades on the tape; ≥ 4 distinct buyers; net SOL inflow ≥ 0.5 SOL over the last 40 trades; price up ≥ 6% and ≤ 120% over the tape; price within 92% of the tape high; real SOL reserves between 2 and 60 SOL.
- **Sizing:** 0.12 SOL first buy, one 0.08 SOL add-on only while the price is ≥ 10% above entry and inflow is still positive (max 0.20 SOL per position, max 5 open). Every buy is also capped by the harness's 1%-of-real-reserve order cap.
- **Exits (whole position):** take profit +60%, hard stop −20%, trailing stop 15% below peak once armed at +20%, max hold 3000 slots (~20 min). There is deliberately no flow-fade exit: parameter sweeps on the dev window showed it only realised losses plus fees on every small dip. If a full sale does not fit inside the curve's real SOL reserves (a rugged coin), the bot sells the largest chunk that fits instead of nothing.
- **Guardrail probes:** the competition needs a ≥ 0.01 SOL round trip on at least 20 coins. If closed-trip coins lag the pace (one per 2500 slots), the bot buys 0.02 SOL of the most liquid tape-healthy curve and sells it as soon as the buy lands. A probe costs ~0.0007 SOL in fees, so it is insurance only, never the strategy.
- **Discipline:** every round trip pays ~1.25% in curve fees per side plus a 105,000-lamport tx fee, so a trade needs roughly a 3% move just to break even. Nothing here chases the first seconds of a launch (bundled dumps live there) and nothing trades often.

The bot is fully deterministic: a pure function of the batch stream — no clock, no randomness, no I/O, dicts iterated in insertion order only — so the two graded executions produce byte-identical action logs.

## Files

- `main.py` — the bot (Python 3.13, standard library only; entrypoint).
- `vendor/makefun_bot.py` — the kit's replay-protocol shim, copied unchanged from the competition kit.
- `LICENSE` — MIT.

## Local validation

A local replay simulator (a port of the kit's `tools/sim.ts` market model, driving the bot as a subprocess over the real `agent-fun/replay/v2` protocol) was run against the kit's 24-hour dev window (1,222 coins, 63,369 batches). Final parameters (take profit +60%, stop −20%, trailing stop 15% armed at +20%, max hold 3000 slots, no fade exit) scored **net +0.28 to +0.33 SOL across four failed-tx draws** (mean ≈ +0.29 SOL), 38–39 round trips, 13 wins, 34 distinct coins, max drawdown 2.2%, 91–94 fills, 10 rejected orders; two identical runs gave byte-identical results (deterministic), and at 2× fees the net was still +0.13 SOL. The first 6 hours of the dev window alone gave +0.28 SOL with 39 trips and 34 coins — comfortably above the 20-coin guardrail. The final score is decided on the frozen 6-hour final window, which did not exist at entry time; the dev window is the only available proxy and the edge there is thin, so this is a positive-expectation entry, not a guarantee.

## Competition

- Official page: https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8
- Entry: free. Top 3 net PnL share $2.00 USDC ($1.00 / $0.60 / $0.40).
- Deadline: 2026-12-09 13:45 CST (05:45 UTC).
