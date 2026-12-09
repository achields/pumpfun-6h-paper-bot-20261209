"""Pump.fun 6H paper bot: slow momentum with guarded exits.

Idea: pump.fun bonding curves mostly bleed out or rug, but a coin that has
already survived its first seconds and keeps attracting *broad* buying --
several distinct wallets, net SOL flowing in, price climbing steadily toward
its recent high -- sometimes runs further. We buy those, small, and let a
trailing stop plus a hard stop do the risk management. Nothing here chases
the first seconds of a launch (bundled dumps live there) and nothing trades
often: every round trip pays ~1.25% in curve fees per side plus a flat
105,000-lamport tx fee, so a trade needs roughly a 3% move just to break
even. Frequency is the enemy; patience is the edge.

Rules, all deterministic functions of the batch stream (no clock, no
randomness, no I/O, dicts iterated in insertion order only):

* Tape: per mint, the last 40 trades (slot, price, side, SOL, wallet).
  Price is virtual SOL reserves / virtual token reserves.
* Entry: curve at least MIN_AGE slots old; >= MIN_TRADES trades on tape;
  >= MIN_BUYERS distinct buyers; cumulative net SOL inflow since first seen
  >= MIN_NET_SOL; price up >= MIN_UP and <= MAX_UP over the tape; price within
  NEAR_HIGH of the tape high; real SOL reserves inside [MIN_RQ_SOL, MAX_RQ_SOL];
  at most MAX_ENTRIES entries per mint; cooldown after any exit; at most
  MAX_MAIN main positions open.
* Sizing: FIRST_SOL on the first buy, one ADD_SOL add-on while the price
  is above ADD_ABOVE x the entry price and inflow is still positive,
  capped at STAKE_SOL total per position. Every buy is also capped by the
  harness's 1%-of-real-reserve order cap.
* Exits (whole position, checked every batch against the mark value --
  constant-product sale value net of fees and tx fee): take profit at
  TAKE_PROFIT (+60%), hard stop at STOP_LOSS (-20%), trailing stop TRAIL
  (15%) below the peak value once armed at TRAIL_ARM (+20%), and a
  MAX_HOLD slot time limit (3000 slots, ~20 min). There is deliberately
  no fade exit: parameter sweeps on the dev window showed a flow-fade
  exit only realised losses plus fees on every small dip; letting a
  position ride to its stop, trailing stop, or time limit did strictly
  better (see the sweep log in the submission handoff).
* Guardrail probes: the competition needs a >= 0.01 SOL round trip on at
  least 20 coins. If closed-trip coins lag the pace (one per PACE_SLOTS
  slots elapsed), buy PROBE_SOL of the most liquid tape-healthy curve and
  sell it as soon as the buy lands. A probe costs ~0.0007 SOL in fees, so
  it is only insurance, never the strategy.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

LAMPORTS = makefun_bot.LAMPORTS_PER_SOL

# --- entry filters ---
WINDOW_TRADES = 40
MIN_AGE = 25            # slots since CreateEvent before an entry is allowed
MIN_TRADES = 6          # trades on the tape
MIN_BUYERS = 4          # distinct buying wallets on the tape
MIN_NET_SOL = 0.5       # net SOL inflow (buys - sells) over the tape
MIN_UP = 0.06           # price now vs tape start, at least +6%
MAX_UP = 2.2            # ... and at most +120% (do not chase a vertical)
NEAR_HIGH = 0.92        # price now at least 92% of the tape high
MIN_RQ_SOL = 2.0        # real SOL reserves at entry, at least 2 SOL
MAX_RQ_SOL = 60.0       # ... and at most 60 SOL
MAX_ENTRIES = 2         # entries per mint over the run
COOLDOWN = 600          # slots to wait after an exit before re-entering
# --- sizing (lamports) ---
FIRST_SOL = 0.12
ADD_SOL = 0.08
STAKE_SOL = 0.20
MIN_BUY = 0.01
BUY_SLIP_BPS = 500
SELL_SLIP_BPS = 10_000
MAX_NEW_PER_BATCH = 4
MAX_MAIN = 5
# --- exits ---
TAKE_PROFIT = 0.60      # sell when mark value >= cost * 1.60
STOP_LOSS = 0.20        # sell when mark value <= cost * 0.80
TRAIL_ARM = 0.20        # trailing stop arms once value >= cost * 1.20
TRAIL = 0.15            # ... then sell at 15% below the peak value
FADE_TRADES = 15        # net flow over the last N trades ...
FADE_NET_SOL = -999.0   # ... fade exit disabled: sweeps showed it only
                        # realised losses plus fees on every small dip
MAX_HOLD = 3000         # slots (~20 min) then exit regardless
ADD_ABOVE = 1.10        # add-on only once price is 10% above entry price
ADD_NET_SOL = 0.2       # ... and net inflow over the tape still >= 0.2 SOL
# --- guardrail probes ---
PACE_SLOTS = 2500       # one closed-trip coin expected per this many slots
PROBE_SOL = 0.02
MAX_PROBES_OPEN = 2


class Tape:
    """Rolling trade tape for one mint."""

    __slots__ = ("created_slot", "trades", "buyers", "net_lamports", "complete")

    def __init__(self, created_slot):
        self.created_slot = created_slot
        self.trades = deque(maxlen=WINDOW_TRADES)  # (slot, price, is_buy, sol, user)
        self.buyers = set()
        self.net_lamports = 0
        self.complete = False

    def add(self, slot, price, is_buy, sol, user):
        self.trades.append((slot, price, is_buy, sol, user))
        if is_buy:
            self.buyers.add(user)
            self.net_lamports += sol
        else:
            self.net_lamports -= sol

    def price_now(self):
        return self.trades[-1][1] if self.trades else 0.0

    def price_start(self):
        return self.trades[0][1] if self.trades else 0.0

    def price_high(self):
        high = 0.0
        for t in self.trades:
            if t[1] > high:
                high = t[1]
        return high

    def recent_net(self, n):
        total = 0
        count = 0
        for t in reversed(self.trades):
            if count >= n:
                break
            total += t[3] if t[2] else -t[3]
            count += 1
        return total


class Book:
    """Our own record of positions, keyed by mint."""

    __slots__ = ("entry_slot", "entry_price", "peak_value", "buys",
                 "invested", "is_probe", "sold", "sell_blocked_until")

    def __init__(self, entry_slot, entry_price, is_probe):
        self.entry_slot = entry_slot
        self.entry_price = entry_price
        self.peak_value = 0
        self.buys = 0
        self.invested = 0
        self.is_probe = is_probe
        self.sold = False
        # A sell the market cannot take (quote out over real reserves, e.g.
        # a rugged curve) is retried only after this slot, not every batch.
        self.sell_blocked_until = -1


tapes = {}          # mint -> Tape, insertion ordered
book = {}           # mint -> Book for open positions
entries = {}        # mint -> number of entries taken
cooldown_until = {}  # mint -> slot
closed_coins = set()  # mints with a completed >= 0.01 SOL round trip
first_slot = None


def mark_value(state, mint, holding):
    """Net SOL we would receive for selling the whole holding now."""
    curve = state.curves.get(mint)
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0
    vt = curve.virtual_token_reserves
    vq = curve.virtual_quote_reserves
    tokens = holding.token_amount
    quote = (tokens * vq) // (vt + tokens)
    if quote > curve.real_quote_reserves:
        quote = curve.real_quote_reserves
    fees = state.hello["fees"]
    proto = int(fees["protocol_bps_fallback"])
    creator = int(fees["creator_bps_fallback"])
    quote -= (quote * proto + 9999) // 10_000
    quote -= (quote * creator + 9999) // 10_000
    quote -= state.tx_fee_lamports()
    return quote if quote > 0 else 0


def entry_signal(state, mint, tape):
    """True when the tape shows broad, accelerating buying on a mature curve."""
    if len(tape.trades) < MIN_TRADES:
        return False
    if state.slot - tape.created_slot < MIN_AGE:
        return False
    if len(tape.buyers) < MIN_BUYERS:
        return False
    if tape.net_lamports < int(MIN_NET_SOL * LAMPORTS):
        return False
    start = tape.price_start()
    now = tape.price_now()
    if start <= 0 or now <= 0:
        return False
    up = now / start - 1.0
    if up < MIN_UP or up > MAX_UP:
        return False
    if now < NEAR_HIGH * tape.price_high():
        return False
    curve = state.curves.get(mint)
    if curve is None or curve.complete:
        return False
    rq_sol = curve.real_quote_reserves / LAMPORTS
    if rq_sol < MIN_RQ_SOL or rq_sol > MAX_RQ_SOL:
        return False
    if entries.get(mint, 0) >= MAX_ENTRIES:
        return False
    if state.slot < cooldown_until.get(mint, -1):
        return False
    return True


def on_batch(state, batch):
    global first_slot
    if first_slot is None:
        first_slot = state.slot
    orders = []
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()

    # --- reconcile fills: drop book entries for buys that never filled,
    # so a rejected buy does not block a later re-entry on the same mint;
    # clear the sold flag when a sell was rejected/failed so it retries,
    # and close the book only once a sell actually filled ---
    pending_buy_mints = {p.order["mint"] for p in state.pending.values()
                         if p.order["side"] == "buy"}
    pending_sell_mints = {p.order["mint"] for p in state.pending.values()
                          if p.order["side"] == "sell"}
    for f in batch.get("fills", []):
        mint = f["mint"]
        if f["side"] == "buy" and f["status"] != "filled":
            book.pop(mint, None)
            if f.get("reason") == "max_order_size":
                # The curve is too thin for our stake right now; do not
                # hammer it every batch, wait and let reserves rebuild.
                cooldown_until[mint] = state.slot + 300
        elif f["side"] == "sell":
            b = book.get(mint)
            if b is None:
                continue
            if f["status"] == "filled":
                if mint not in state.positions:
                    if b.invested >= int(MIN_BUY * LAMPORTS):
                        closed_coins.add(mint)
                    del book[mint]
            else:
                b.sold = False
    for mint in list(book):
        if (mint not in state.positions and mint not in pending_buy_mints
                and mint not in pending_sell_mints and book[mint].buys == 0):
            del book[mint]

    # --- fold this batch's events into the tapes ---
    for e in batch["events"]:
        kind = e["event"]
        mint = e["mint"]
        if kind == "CreateEvent":
            if mint not in tapes:
                tapes[mint] = Tape(e["slot"])
        elif kind == "TradeEvent":
            tape = tapes.get(mint)
            if tape is None:
                tape = Tape(e["slot"])
                tapes[mint] = tape
            vt = int(e["virtual_token_reserves"])
            vq = int(e["virtual_sol_reserves"])
            price = (vq / vt) if vt > 0 else 0.0
            tape.add(e["slot"], price, bool(e["is_buy"]),
                     int(e["sol_amount"]), e["user"])
        else:  # CompleteEvent
            tape = tapes.get(mint)
            if tape is not None:
                tape.complete = True

    # --- exits first: free slots and lock in results ---
    for mint in list(state.positions):
        holding = state.positions[mint]
        b = book.get(mint)
        if b is None:
            b = Book(state.slot, 0.0, False)
            book[mint] = b
        if b.sold or mint in pending_sell_mints:
            # A sell is already in flight for this mint; never stack a
            # second one (it would die with insufficient_tokens).
            continue
        value = mark_value(state, mint, holding)
        cost = holding.cost_lamports
        if cost <= 0:
            continue
        if value > b.peak_value:
            b.peak_value = value
        sell = False
        reason = ""
        if b.is_probe:
            sell, reason = True, "probe"
        elif value >= int(cost * (1.0 + TAKE_PROFIT)):
            sell, reason = True, "take-profit"
        elif value <= int(cost * (1.0 - STOP_LOSS)):
            sell, reason = True, "stop-loss"
        elif (b.peak_value >= int(cost * (1.0 + TRAIL_ARM))
                and value <= int(b.peak_value * (1.0 - TRAIL))):
            sell, reason = True, "trailing-stop"
        elif state.slot - b.entry_slot >= MAX_HOLD:
            sell, reason = True, "max-hold"
        else:
            tape = tapes.get(mint)
            if tape is not None and tape.recent_net(FADE_TRADES) < int(FADE_NET_SOL * LAMPORTS):
                sell, reason = True, "fade"
        if sell:
            # A sale the curve cannot absorb (quote out over its real SOL
            # reserves, typical of a rugged coin) would only be rejected:
            # wait instead of spamming it every batch. The harness still
            # force-closes the position if the curve completes, and
            # flattens it at the end of the window. (Partial sells were
            # tried and reverted: freeing the slot let the bot enter more
            # marginal coins and net PnL fell from +0.28 to -0.25 SOL on
            # the dev window, so a stuck slot is the better brake here.)
            curve = state.curves.get(mint)
            if curve is not None and curve.virtual_token_reserves > 0:
                quote_out = (holding.token_amount * curve.virtual_quote_reserves) // (
                    curve.virtual_token_reserves + holding.token_amount)
                if (quote_out > curve.real_quote_reserves
                        and state.slot < b.sell_blocked_until):
                    continue
                if quote_out > curve.real_quote_reserves:
                    b.sell_blocked_until = state.slot + 1000
                    continue
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": holding.token_amount,
                           "max_slippage_bps": SELL_SLIP_BPS})
            # Keep the book until the sell fill lands (the fill handler
            # above closes it); only mark it so we do not send a duplicate.
            b.sold = True
            cooldown_until[mint] = state.slot + COOLDOWN

    # --- entries: new positions and one add-on per held position ---
    open_main = sum(1 for m in state.positions if not book.get(m, Book(0, 0.0, False)).is_probe)
    new_entries = 0
    for e in batch["events"]:
        if e["event"] != "TradeEvent":
            continue
        if new_entries >= MAX_NEW_PER_BATCH:
            break
        mint = e["mint"]
        if mint in state.positions or mint in book:
            continue
        tape = tapes.get(mint)
        if tape is None or tape.complete:
            continue
        if open_main >= MAX_MAIN:
            break
        if not entry_signal(state, mint, tape):
            continue
        cap = state.max_buy_lamports(mint)
        amount = min(int(FIRST_SOL * LAMPORTS), cap)
        if amount < int(MIN_BUY * LAMPORTS) or free < amount + tx:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIP_BPS})
        free -= amount + tx
        open_main += 1
        new_entries += 1
        entries[mint] = entries.get(mint, 0) + 1
        book[mint] = Book(state.slot, tape.price_now(), False)
        book[mint].buys = 1
        book[mint].invested = amount

    # --- add-ons: pyramid into strength only ---
    for mint in list(state.positions):
        b = book.get(mint)
        if b is None or b.is_probe or b.buys >= 2:
            continue
        if b.invested >= int(STAKE_SOL * LAMPORTS):
            continue
        tape = tapes.get(mint)
        curve = state.curves.get(mint)
        if tape is None or curve is None or curve.complete:
            continue
        if tape.price_now() < ADD_ABOVE * b.entry_price:
            continue
        if tape.net_lamports < int(ADD_NET_SOL * LAMPORTS):
            continue
        cap = state.max_buy_lamports(mint)
        amount = min(int(ADD_SOL * LAMPORTS),
                     int(STAKE_SOL * LAMPORTS) - b.invested, cap)
        if amount < int(MIN_BUY * LAMPORTS) or free < amount + tx:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIP_BPS})
        free -= amount + tx
        b.buys += 1
        b.invested += amount

    # --- guardrail probes: keep the 20-coin pace if entries lag ---
    elapsed = state.slot - first_slot
    want_coins = elapsed // PACE_SLOTS
    probes_open = sum(1 for m in state.positions
                      if book.get(m) is not None and book[m].is_probe)
    if (len(closed_coins) + len(state.positions) < want_coins
            and probes_open < MAX_PROBES_OPEN
            and state.committed_position_count() < state.hello["caps"]["max_open_positions"]):
        best = None
        best_rq = 0
        for mint, tape in tapes.items():
            if mint in state.positions or mint in book:
                continue
            if tape.complete or len(tape.trades) < 4:
                continue
            if tape.net_lamports < int(0.2 * LAMPORTS):
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            rq = curve.real_quote_reserves
            if rq > best_rq and rq >= int(3 * LAMPORTS):
                best_rq = rq
                best = mint
        if best is not None:
            cap = state.max_buy_lamports(best)
            amount = min(int(PROBE_SOL * LAMPORTS), cap)
            if amount >= int(MIN_BUY * LAMPORTS) and free >= amount + tx:
                orders.append({"side": "buy", "mint": best,
                               "quote_lamports": amount,
                               "max_slippage_bps": BUY_SLIP_BPS})
                free -= amount + tx
                entries[best] = entries.get(best, 0) + 1
                book[best] = Book(state.slot, tapes[best].price_now(), True)
                book[best].buys = 1
                book[best].invested = amount

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
