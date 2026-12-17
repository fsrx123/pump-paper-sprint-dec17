"""Pump.fun 6H Paper Sprint (Dec 17) entry bot for @fusu888.

Deterministic paper-trading bot speaking agent-fun/replay/v2 through the
vendored kit shim (vendor/makefun_bot.py, copied unchanged from the kit SDK).

Idea: most fresh pump.fun curves die, and dip-buying them is catching a
falling knife that pays curve fees (~1.25% round trip) for the privilege.
Local checks on the dev window said the same: dip-bounce entries lost money,
while one signal held up across sub-windows — momentum with crowd
confirmation. This bot only buys a curve that has already attracted a real
crowd (10-40 SOL of real reserves, >= 50 trades, >= 20 distinct buyers),
is pressing its observed peak, and whose last ~2 minutes of tape is
overwhelmingly buy-side (>= 85% of traded SOL, >= 1.5 SOL net inflow,
>= 4 distinct recent buyers). One entry per coin, ever: re-entries after an
exit were a consistent loser locally.

Positions start at a moderate stake, pyramid up to twice into strength
(only when already up >= 6% on cost with flow still positive), and leave on
take-profit, stop-loss, a trailing stop, a flow reversal, or a time stop.
A pacing rule keeps the guardrail (round trips of >= 0.01 SOL on >= 20
coins, max drawdown <= 50%) safe: if qualifying trades are not keeping up
with the 6-hour clock, small probe round trips on liquid curves top the
coin count up, so being picky never fails the bar.

No randomness, no wall clock, no environment reads: the only clock is the
block time carried by the events themselves, and every iteration that could
affect order is sorted, so both graded executions match byte for byte.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script dir off sys.path)

SOL = makefun_bot.LAMPORTS_PER_SOL

# Strategy parameters. Chosen by coarse checks on the dev window (see README),
# preferring flat regions over the single best cell: the final window is a
# fresh 6 hours, so robustness beats dev-window fit.
PARAMS = {
    # universe filters
    "min_age_slots": 250,          # ~1-2 min old: skip the bundled-launch dump
    "min_real_sol": 10.0,          # established curve, meaningful depth
    "max_real_sol": 40.0,          # not so large the move is already over
    "min_trades": 50,
    "min_buyers": 20,              # a crowd, not one wallet wash-trading
    # recent-flow window
    "flow_slots": 300,             # ~1-2 min of tape
    "min_net_sol": 1.5,            # net inflow over the window
    "min_buy_share": 0.85,         # buys as a share of traded SOL
    "min_recent_buyers": 4,
    # momentum signal
    "near_peak": 0.94,             # price within 6% of observed peak
    # sizing
    "stake_sol": 0.25,
    "min_buy_sol": 0.02,
    "max_adds": 2,
    "add_step": 0.06,              # add only when up >= 6% on cost
    "add_frac": 0.8,               # add size as a fraction of the stake
    "max_entries_per_mint": 1,     # re-entries after an exit lost locally
    "cooldown_slots": 3000,
    # exits (value ratio = current token value / cost; ~1.013 breaks even)
    "take_profit": 1.20,
    "stop_loss": 0.91,
    "trail_arm": 1.10,
    "trail_gap": 0.05,
    "time_stop_slots": 900,        # ~4-6 min: momentum or out
    "hard_time_stop_slots": 2400,
    "flow_exit_net_sol": -1.5,
    # guardrail pacing (final window is 6 hours)
    "target_coins": 26,
    "pace_seconds": 14400,         # reach the target by hour 4
    "probe_sol": 0.02,
    "probe_min_real_sol": 10.0,
    "probe_gap_slots": 150,
    # slippage bounds: wide enough that latency rarely rejects an order
    # (a rejected order still pays the tx fee), tight enough to refuse a
    # price that has already run away.
    "buy_slip_bps": 1500,
    "sell_slip_bps": 3000,
}


class Coin:
    """Per-mint tape statistics, updated from the batch event stream."""

    __slots__ = (
        "created_slot", "creator", "trades", "buyers", "peak_price",
        "flow", "samples", "last_price", "entries", "cooldown_until",
    )

    def __init__(self, created_slot, creator):
        self.created_slot = created_slot
        self.creator = creator
        self.trades = 0
        self.buyers = set()
        self.peak_price = 0.0
        self.flow = deque()       # (slot, signed_lamports, user, is_buy)
        self.samples = deque()    # (slot, price)
        self.last_price = 0.0
        self.entries = 0
        self.cooldown_until = -1


class Position:
    """Bot-side bookkeeping for one open position (harness owns the truth)."""

    __slots__ = ("entry_slot", "peak_ratio", "adds", "probe", "last_add_slot")

    def __init__(self, entry_slot, probe):
        self.entry_slot = entry_slot
        self.peak_ratio = 1.0
        self.adds = 0
        self.probe = probe
        self.last_add_slot = entry_slot


class Strategy:
    def __init__(self, params=None):
        self.p = dict(PARAMS if params is None else params)
        self.coins = {}
        self.positions = {}       # mint -> Position (decided, may be pending)
        self.bought = set()       # mints with a filled buy >= 0.01 SOL
        self.round_trips = set()  # mints with a filled buy and a filled sell
        self.t0 = None            # block time of the first event seen
        self.last_probe_slot = -10 ** 9

    # -- tape ------------------------------------------------------------

    def _coin(self, mint, slot, creator=None):
        coin = self.coins.get(mint)
        if coin is None:
            coin = Coin(slot, creator)
            self.coins[mint] = coin
        elif creator and coin.creator is None:
            coin.creator = creator
        return coin

    def _ingest(self, batch):
        """Fold this batch's events into per-coin stats; return touched mints."""
        touched = []
        seen = set()
        for e in batch["events"]:
            mint = e["mint"]
            slot = e["slot"]
            bt = e.get("block_time") or e.get("timestamp")
            if bt is not None:
                bt = int(bt)
                if self.t0 is None:
                    self.t0 = bt
                self.now = bt
            if mint not in seen:
                seen.add(mint)
                touched.append(mint)
            kind = e["event"]
            if kind == "CreateEvent":
                coin = self._coin(mint, slot, e.get("creator") or e.get("user"))
                coin.created_slot = slot
                self._sample(coin, slot, e)
            elif kind == "TradeEvent":
                coin = self._coin(mint, slot, e.get("creator"))
                coin.trades += 1
                amount = int(e.get("quote_amount") or e.get("sol_amount") or 0)
                is_buy = e.get("is_buy")
                if is_buy is None:
                    is_buy = amount >= 0
                user = e.get("user")
                if is_buy and user and user != coin.creator:
                    coin.buyers.add(user)
                coin.flow.append((slot, amount if is_buy else -amount, user, bool(is_buy)))
                self._sample(coin, slot, e)
                self._prune(coin, slot)
        for f in batch["fills"]:
            if f["status"] != "filled":
                continue
            if f["side"] == "buy" and int(f["quote_lamports"]) >= SOL // 100:
                self.bought.add(f["mint"])
            elif f["side"] == "sell" and f["mint"] in self.bought:
                self.round_trips.add(f["mint"])
        return touched

    def _sample(self, coin, slot, e):
        vt = int(e.get("virtual_token_reserves") or 0)
        vq = int(e.get("virtual_quote_reserves") or e.get("virtual_sol_reserves") or 0)
        if vt > 0 and vq > 0:
            price = vq / vt
            coin.last_price = price
            if price > coin.peak_price:
                coin.peak_price = price
            coin.samples.append((slot, price))

    def _prune(self, coin, slot):
        flow_cut = slot - self.p["flow_slots"] * 4
        while coin.flow and coin.flow[0][0] < flow_cut:
            coin.flow.popleft()
        sample_cut = slot - 3000
        while coin.samples and coin.samples[0][0] < sample_cut:
            coin.samples.popleft()

    def _flow_stats(self, coin, slot):
        """Net/buy/sell SOL and distinct buyers over the recent window."""
        cut = slot - self.p["flow_slots"]
        net = buy = sell = 0
        buyers = set()
        for s, signed, user, is_buy in coin.flow:
            if s < cut:
                continue
            net += signed
            if is_buy:
                buy += signed
                if user and user != coin.creator:
                    buyers.add(user)
            else:
                sell -= signed
        return net / SOL, buy / SOL, sell / SOL, len(buyers)

    # -- signals ---------------------------------------------------------

    def _signal(self, state, mint, slot):
        """Return a score > 0 if the coin qualifies for entry, else None."""
        p = self.p
        coin = self.coins.get(mint)
        curve = state.curves.get(mint)
        if coin is None or curve is None or curve.complete:
            return None
        if coin.entries >= p["max_entries_per_mint"] or slot < coin.cooldown_until:
            return None
        if coin.created_slot is None or slot - coin.created_slot < p["min_age_slots"]:
            return None
        real_sol = curve.real_quote_reserves / SOL
        if not (p["min_real_sol"] <= real_sol <= p["max_real_sol"]):
            return None
        if coin.trades < p["min_trades"] or len(coin.buyers) < p["min_buyers"]:
            return None
        if coin.last_price <= 0 or coin.peak_price <= 0:
            return None
        net, buy, sell, recent_buyers = self._flow_stats(coin, slot)
        traded = buy + sell
        if traded <= 0 or buy / traded < p["min_buy_share"]:
            return None
        if recent_buyers < p["min_recent_buyers"] or net < p["min_net_sol"]:
            return None
        # momentum: pressing the observed peak on strong net inflow
        if coin.last_price < coin.peak_price * p["near_peak"]:
            return None
        # rank competing candidates by inflow relative to curve depth
        return net / max(real_sol, 1.0) ** 0.5

    # -- main callback ---------------------------------------------------

    def on_batch(self, state, batch):
        p = self.p
        slot = batch["slot"]
        touched = self._ingest(batch)
        caps = state.hello["caps"]
        tx = state.tx_fee_lamports()
        free = state.free_cash_lamports()
        orders = []
        pending_sell = {
            o.order["mint"] for o in state.pending.values() if o.order["side"] == "sell"
        }
        pending_buy = {
            o.order["mint"] for o in state.pending.values() if o.order["side"] == "buy"
        }

        def room():
            return len(orders) < caps["max_orders_per_batch"]

        # 1) exits first: free the slot before considering new entries.
        for mint in sorted(self.positions):
            pos = self.positions[mint]
            holding = state.positions.get(mint)
            if holding is None or holding.token_amount <= 0:
                if mint not in pending_buy and slot - pos.entry_slot > 50:
                    del self.positions[mint]  # buy rejected / curve completed
                continue
            if mint in pending_sell:
                continue
            coin = self.coins.get(mint)
            price = coin.last_price if coin else 0.0
            if price <= 0 or holding.cost_lamports <= 0:
                continue
            ratio = holding.token_amount * price / holding.cost_lamports
            if ratio > pos.peak_ratio:
                pos.peak_ratio = ratio
            held = slot - pos.entry_slot
            sell = False
            if pos.probe:
                sell = True  # probe round trip: out as soon as it lands
            elif ratio >= p["take_profit"] or ratio <= p["stop_loss"]:
                sell = True
            elif pos.peak_ratio >= p["trail_arm"] and ratio <= pos.peak_ratio - p["trail_gap"]:
                sell = True
            elif held >= p["hard_time_stop_slots"]:
                sell = True
            elif held >= p["time_stop_slots"] and ratio < 1.05:
                sell = True
            elif ratio < 1.02 and coin is not None:
                net, _, _, _ = self._flow_stats(coin, slot)
                if net <= p["flow_exit_net_sol"]:
                    sell = True
            if sell and room():
                orders.append({
                    "side": "sell", "mint": mint,
                    "token_amount": holding.token_amount,
                    "max_slippage_bps": p["sell_slip_bps"],
                })
                coin = self.coins.get(mint)
                if coin is not None:
                    coin.cooldown_until = slot + p["cooldown_slots"]
                del self.positions[mint]

        # 2) pyramid into strength on positions already up on cost.
        for mint in sorted(self.positions):
            pos = self.positions[mint]
            if pos.probe or pos.adds >= p["max_adds"] or mint in pending_buy:
                continue
            holding = state.positions.get(mint)
            coin = self.coins.get(mint)
            if holding is None or coin is None or coin.last_price <= 0:
                continue
            if holding.cost_lamports <= 0 or slot - pos.last_add_slot < 100:
                continue
            ratio = holding.token_amount * coin.last_price / holding.cost_lamports
            if ratio < 1.0 + p["add_step"]:
                continue
            net, _, _, _ = self._flow_stats(coin, slot)
            if net <= 0:
                continue
            amount = min(
                state.max_buy_lamports(mint),
                int(p["stake_sol"] * p["add_frac"] * SOL),
            )
            if amount < int(p["min_buy_sol"] * SOL) or free < amount + tx or not room():
                continue
            orders.append({
                "side": "buy", "mint": mint, "quote_lamports": amount,
                "max_slippage_bps": p["buy_slip_bps"],
            })
            free -= amount + tx
            pos.adds += 1
            pos.last_add_slot = slot

        # 3) new entries, best score first, respecting the position cap.
        slots_free = caps["max_open_positions"] - state.committed_position_count()
        # positions sold this batch still count until the fill lands
        candidates = []
        for mint in touched:
            if mint in self.positions or mint in pending_buy:
                continue
            score = self._signal(state, mint, slot)
            if score is not None:
                candidates.append((score, mint))
        candidates.sort(key=lambda t: (-t[0], t[1]))
        for _score, mint in candidates:
            if slots_free <= 0 or not room():
                break
            amount = min(state.max_buy_lamports(mint), int(p["stake_sol"] * SOL))
            if amount < int(p["min_buy_sol"] * SOL) or free < amount + tx:
                continue
            orders.append({
                "side": "buy", "mint": mint, "quote_lamports": amount,
                "max_slippage_bps": p["buy_slip_bps"],
            })
            free -= amount + tx
            slots_free -= 1
            self.positions[mint] = Position(slot, probe=False)
            self.coins[mint].entries += 1

        # 4) guardrail pacing: probe round trips if the coin count lags the
        #    6-hour clock, so selectivity never misses the 20-coin bar.
        if slots_free > 0 and room() and self.t0 is not None:
            elapsed = getattr(self, "now", self.t0) - self.t0
            target = min(p["target_coins"], int(p["target_coins"] * elapsed / p["pace_seconds"]))
            have = len(self.round_trips | set(self.positions) | self.bought)
            if (
                elapsed >= 1800
                and have < target
                and slot - self.last_probe_slot >= p["probe_gap_slots"]
            ):
                probe = self._probe_candidate(state, touched, slot, pending_buy)
                self.last_probe_slot = slot  # pace attempts too, not just fills
                if probe is not None:
                    amount = min(state.max_buy_lamports(probe), int(p["probe_sol"] * SOL))
                    if amount >= SOL // 100 and free >= amount + tx:
                        orders.append({
                            "side": "buy", "mint": probe, "quote_lamports": amount,
                            "max_slippage_bps": p["buy_slip_bps"],
                        })
                        self.positions[probe] = Position(slot, probe=True)
                        self.coins[probe].entries += 1
                        self.last_probe_slot = slot
        return orders

    def _probe_candidate(self, state, touched, slot, pending_buy):
        """Most liquid untouched curve seen so far, for a probe round trip.

        Scans every known curve, not just this batch's: late in the window a
        quiet batch must not be the reason the 20-coin bar is missed.
        """
        best = None
        for mint in sorted(state.curves):
            if mint in self.positions or mint in pending_buy or mint in self.bought:
                continue
            coin = self.coins.get(mint)
            curve = state.curves[mint]
            if coin is None or curve.complete:
                continue
            if curve.real_quote_reserves < int(self.p["probe_min_real_sol"] * SOL):
                continue
            if coin.trades < self.p["min_trades"] or slot < coin.cooldown_until:
                continue
            key = (curve.real_quote_reserves, mint)
            if best is None or key > best[0]:
                best = (key, mint)
        return best[1] if best else None


def on_batch(state, batch):
    return _STRATEGY.on_batch(state, batch)


_STRATEGY = Strategy()

if __name__ == "__main__":
    makefun_bot.run(on_batch)
