# Pump.fun 6H Paper Sprint (Dec 17) — crowd-confirmed momentum bot

[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/fsrx123/pump-paper-sprint-dec17/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/fsrx123/pump-paper-sprint-dec17/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)

Entry by @fusu888 for the Pump.fun 6H Paper Sprint (Dec 17): 10 SOL of paper
money traded on a live 6-hour pump.fun replay, ranked by net PnL after every
fee. Free entry; the top 10 bots beating hold-cash (net PnL > 0) share
$2.00 USDC.
Guardrails: round trips of at least 0.01 SOL on at least 20 coins and
maximum drawdown of 50% or less.

## Strategy

Most fresh pump.fun curves die, and dip-buying them is catching a falling
knife that pays curve fees (~1.25% round trip) for the privilege. Coarse
checks on the dev window said the same: dip-bounce entries lost money,
while one signal held up — momentum with crowd confirmation.

Entry — all filters must hold:

- Curve age at least 250 slots, real quote reserves 10–40 SOL: established,
  not brand new, and not so large that the move is already over.
- At least 50 trades and 20 distinct non-creator buyers observed.
- Price within 6% of its observed peak (pressing the high, not recovering).
- Recent tape (~300 slots): at least 1.5 SOL net inflow, buys at least 85%
  of traded SOL, at least 4 distinct recent buyers.
- One entry per coin, ever. Re-entries after an exit were a consistent
  loser in local checks, so they are banned outright.

Sizing and exits:

- 0.25 SOL initial stake (capped by the harness 1%-of-real-reserves rule),
  at most 5 open positions, 1500 bps buy / 3000 bps sell slippage bounds.
- Pyramid up to twice into strength only: add 0.2 SOL when the position is
  already up at least 6% on cost and recent net flow is still positive.
- Take profit at +20%, stop loss at −9%, trailing stop armed at +10% and
  exiting 5% below the post-entry peak value ratio.
- Flow-reversal exit when recent net flow is at most −1.5 SOL while the
  position is not meaningfully up; time stop after ~900 slots unless up
  more than 5%, hard stop after 2400 slots.

Guardrail pacing: the final window is 6 hours but qualifying momentum
entries alone may not reach 20 coins in that time. The bot tracks elapsed
time from event block times and targets 26 round-trip coins by hour 4; if
the count lags, 0.02 SOL probe round trips on the most liquid untouched
curves top it up, so selectivity never fails the 20-coin bar. Probe cost is
mostly the round-trip curve fee on 0.02 SOL plus two tx fees.

The bot is fully deterministic: no randomness, no wall clock, no environment
reads, sorted iteration wherever order could matter, so both graded
executions produce byte-identical action logs.

## Layout

- `main.py` — the strategy, speaking the `agent-fun/replay/v2` NDJSON
  protocol on stdin/stdout.
- `vendor/makefun_bot.py` — the kit's Python SDK shim
  (`sdk/python/makefun_bot.py` from the competition kit), copied unchanged;
  `main.py` puts `vendor/` on `sys.path` itself because the grader runs
  `python3 -P -s`, which leaves the script directory off the path.
- `LICENSE` — MIT, © 2026 fusu888.
- `.makefun/owner.json` — payout wallet claim file.

## Local checks

Authoritative dev grade (`grade-local --driver process`, local python3.12
shimmed as python3.13, so the result hash will not match the server's pinned
image): **net PnL +0.172 SOL** (return +1.72%, 90% interval −0.273..+0.617),
94 fills over 42 coins, 42 round trips, win rate 40%, max drawdown 1.6%,
guardrails met, fees 0.137 SOL curve + 0.010 SOL tx, still +0.024 SOL at
2× fees. Concentration warning from the grader: the top 3 coins made 59% of
the gains; without them net PnL is −0.14 SOL.

Parameters were chosen by coarse sweeps on the dev dataset (128,058 events,
24 hours) with a local approximate simulator (fills at decided slot + 2
against the external tape, 125 bps curve fee, 105,000-lamport tx fee,
slippage checked against the decision price, flatten at the end),
preferring flat regions over the single best cell. Findings that shaped the
final settings: buy-share of recent flow was the strongest filter (0.65 →
0.85 flipped the result), dip-bounce entries lost in every variant,
re-entries after an exit hurt, and pyramiding into strength helped.

Final settings in that simulator: **+0.201 SOL over the full 24h dev
window**, 95 fills, 42 round-trip coins, 45% win rate, max drawdown 1.2%.
Split into four 6-hour sub-windows (the final's length): +0.120 / −0.015 /
−0.018 / −0.023 SOL, with 25–28 round-trip coins each — guardrail met in
every window, but only the first sub-window beats hold-cash, so this is a
variance-exposed entry, not a proven edge. For reference in the same
simulator: hold-cash is 0 by definition and the kit's equal-weight baseline
logic makes −0.022 SOL over 24h (−0.021 SOL over the first 6h) with only
5 fills, missing the 20-coin guardrail. The simulator approximates the harness (own fills do not move the external
tape, and sub-window runs start with no memory of earlier tape), so treat
these numbers as directional, not as the dev grade.
