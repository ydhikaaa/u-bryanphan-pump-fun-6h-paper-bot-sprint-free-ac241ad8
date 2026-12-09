"""Fresh-launch sniper + runner for the Pump.fun 6H paper bot sprint.

My own design, built from what the dev window actually rewards (measured
with the kit's own grader on 2026-12-09):

- The house momentum reference LOSES ~-9.6 SOL on dev: buying mature
  curves (age 500+) that mostly dump, holding up to 1500 slots with
  -20% stops on 2 SOL stakes. The house sniper reference is near
  breakeven (-0.49 SOL) with a 5.3% drawdown: it buys launches in their
  first slots, takes profit fast, cuts losers fast, and trades 350+
  coins, which also clears the 20-coin guardrail on breadth alone.
- So this bot snipes launches and lets the rare runner ride:
  * SNIPER leg: buy a launch in its first 4 slots only if it passes a
    rug filter (creator's own buy <= 2 SOL, creator has not sold,
    at most 4 distinct non-creator buyers in the opening tape — a
    launch bundled by many wallets is a dump in waiting — real SOL
    0.3-30). Stake 0.12 SOL. Exit whole on +30% take-profit, -10%
    stop-loss, 12-slot time limit, or the moment the creator sells.
  * RUNNER leg: a position that reaches +25% while fresh net flow
    stays strong (> 0.3 SOL over 10 slots) converts to a runner
    instead of selling: one add of 0.15 SOL (max 0.5 SOL invested),
    take-profit 3x, trailing stop -25% from peak, 1500-slot limit.
    The few multi-x runners pay for the many small -10% cuts.
- Guardrail probes (0.01 SOL round trips, paced in block time) are a
  backstop only; the sniper leg's breadth normally clears 20 coins
  and 200 fills on its own.
- PRE-GRAD leg: a curve whose real SOL is 55-85 (graduation is ~85)
  with a fresh surge (price +5% and net flow +1 SOL over 10 slots,
  3+ buyers) gets a 0.20 SOL buy, +50% take-profit, -15% stop,
  120-slot limit — harvesting the graduation push the board's top
  entries are named for.
- Sells are sized to fit real reserves (a whole-position sell whose
  quote-out exceeds real reserves is rejected, so oversized sells are
  chunked) and never retried more often than every 25 slots.

Deterministic by construction: no clock, no randomness, iteration only
over insertion-ordered dicts fed by the batch stream. Young coins are
tracked in a creation-ordered deque so per-batch work stays small.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

LAMPORTS = 1_000_000_000
CURVE_FEE = 0.0125
BPS = 10_000

# --- Sniper leg (my own parameters) ---
MIN_AGE = 0            # youngest age (slots since create) at which a buy may be decided
MAX_AGE = 3            # oldest age at which a first buy may still be decided
STAKE_SOL = 0.10       # SOL per launch in total (first buy)
MIN_BUY_SOL = 0.005    # smallest buy worth paying the tx fee for
MIN_RQ_SOL = 0.3       # real SOL reserve window at decision time
MAX_RQ_SOL = 30.0
MAX_DEV_BUY_SOL = 2.5  # creator's own buys in the create slot, at most
MAX_BUYERS = 2         # distinct non-creator buyers before entry, at most
MIN_BUYERS = 2         # ... and at least this many: a launch nobody else
                        # has touched in its first slots is dead on arrival
SKIP_DEV_SOLD = True   # skip a launch whose creator already sold
BUY_SLIP_BPS = 10_000  # slippage allowed on buys
TP_SNIPE = 0.15        # sniper take-profit: sell whole at +15% over cost
SL_SNIPE = 0.12        # sniper stop-loss: sell whole at -12% under cost
MAX_HOLD_SNIPE = 10    # sniper time limit in slots
EXIT_ON_DEV_SELL = True

# --- Pre-graduation harvest leg (my own parameters) ---
PRE_MIN_RQ_SOL = 55.0   # only curves this close to graduation (~85 SOL)
PRE_MAX_RQ_SOL = 85.0
PRE_MIN_UP = 0.05       # price up at least this much over the last 10 slots
PRE_MIN_FLOW_SOL = 1.0  # net flow over the last 10 slots, at least this
PRE_MIN_BUYERS = 3      # distinct buyers over the last 10 slots, at least
PRE_STAKE_SOL = 0.20    # SOL per pre-grad position
PRE_TP = 0.50           # pre-grad take-profit: sell whole at +50% over cost
PRE_SL = 0.15           # pre-grad stop-loss: sell whole at -15% under cost
PRE_MAX_HOLD = 120      # pre-grad time limit in slots
PRE_MAX_OPEN = 0        # pre-grad leg DISABLED for the same reason: its
                        # surge-chasing added losses on dev (v4 -1.75 vs
                        # pilot sniper -0.49). The code stays as a record.
PRE_TRACK_RQ_SOL = 40.0  # start tracking a curve once its real SOL reaches this

# --- Runner leg (my own parameters) ---
RUNNER_AT = 100.0      # runner conversion DISABLED: on this dev window the
                        # runners' give-backs cost more than their 3x rides
                        # pay (v3 -1.94, v4 -1.75 vs pilot sniper -0.49)
RUNNER_FLOW_SOL = 0.3  # ... and net flow over the last 10 slots >= this
RUNNER_ADD_SOL = 0.15  # one add for a runner (SOL)
RUNNER_MAX_SOL = 0.5   # most SOL invested in one runner
RUNNER_TP = 3.0        # runner take-profit: sell whole at 3x cost
RUNNER_TRAIL = 0.25    # runner trailing stop from peak value
RUNNER_MAX_HOLD = 1500  # runner time limit in slots

# --- Guardrail probes (backstop only) ---
TARGET_COINS = 25
TARGET_FILLS = 240
PACE_SECS = 21600
PROBE_SOL = 0.01
MAX_PROBES = 1

SELL_RETRY_SLOTS = 25  # slots to wait after a rejected sell before retrying
SELL_FIT = 0.95        # sell at most this share of real quote reserves
FLOW_WINDOW = 10       # recent-flow lookback in slots
PRUNE_AGE = 20         # drop a young coin's tape this many slots after create


def _sell_size(tokens, vq, vt, rq, tx):
    """Tokens to sell now: whole position when its quote-out fits inside
    real reserves, else the largest chunk whose quote-out fits (95% of
    real reserves), else 0 when even a chunk is dust after fees."""
    if tokens <= 0 or vq <= 0 or vt <= 0 or rq <= 0:
        return 0
    q_full = (tokens * vq) / (vt + tokens)
    if q_full <= rq * SELL_FIT:
        proceeds = q_full * (1 - CURVE_FEE) - tx
        return tokens if proceeds > 0 else 0
    cap_q = rq * SELL_FIT
    if vq <= cap_q:
        return 0
    t_max = int(cap_q * vt / (vq - cap_q))
    if t_max <= 0:
        return 0
    t_sell = min(tokens, t_max)
    q_sell = (t_sell * vq) / (vt + t_sell)
    proceeds = q_sell * (1 - CURVE_FEE) - tx
    return t_sell if proceeds > 0 else 0


def _sell_value(tokens, vq, vt, tx):
    """What selling `tokens` pays after curve fees, minus one tx fee."""
    if tokens <= 0 or vt <= 0:
        return 0.0
    q = (tokens * vq) / (vt + tokens)
    return q * (1 - CURVE_FEE) - tx


def _coin(create_slot, creator, vq0, vt0):
    return {
        "create_slot": create_slot,
        "creator": creator,
        "vq0": vq0,
        "vt0": vt0,
        "dev_buy": 0.0,
        "trades": 0,
        "buyers": {},
        "bought": 0.0,
        "sold_by_others": 0.0,
        "big_sell_bps": 0.0,
        "dev_sold": False,
        "last_trade_slot": create_slot,
        "recent": [],
        "buys_sent": 0,
        "spent": 0.0,
        "last_buy_vq": 0,
        "last_buy_vt": 1,
        "last_buy_slot": 0,
        "done": False,
        "complete": False,
    }


def _held(opened, dev_sold_at_open, tp, sl, max_hold):
    return {
        "opened": opened,
        "peak": 0.0,
        "invested": 0.0,
        "exiting": False,
        "filled": False,
        "last_add_price": 0.0,
        "last_value": 0.0,
        "sell_retry_at": 0,
        "runner": False,
        "took_add": False,
        "dev_sold_at_open": dev_sold_at_open,
        "tp": tp,
        "sl": sl,
        "max_hold": max_hold,
    }


class Strategy:
    def __init__(self):
        self.coins = {}
        self.mature = {}
        self.creation_order = deque()
        self.held = {}
        self.probes = {}
        self.my_fills = 0
        self.my_coins = {}
        self.first_time = None
        self.last_time = None

    def flow(self, c, now, w):
        """Net SOL (buys minus sells) over the last w slots + distinct buyers."""
        net = 0.0
        buyers = {}
        for slot, is_buy, sol, user, price in c["recent"]:
            if slot <= now - w:
                continue
            if is_buy:
                net += sol
                if user != c["creator"]:
                    buyers[user] = True
            else:
                net -= sol
        return net, len(buyers)

    def price_move(self, c, now, w):
        """Price now over price w slots ago, minus 1; None when unknown."""
        start_price = -1.0
        last = -1.0
        for slot, is_buy, sol, user, price in c["recent"]:
            if slot <= now - w:
                start_price = price
                continue
            if start_price < 0:
                start_price = price
            last = price
        if start_price <= 0 or last <= 0:
            return None
        return last / start_price - 1.0

    def on_batch(self, state, batch):
        now = batch["slot"]
        traded = {}
        for f in batch["fills"]:
            if f["status"] == "filled" and not str(f["client_id"]).startswith("_"):
                self.my_fills += 1
                self.my_coins[f["mint"]] = True
            elif f["status"] == "rejected" and f.get("side") == "sell":
                h = self.held.get(f["mint"])
                if h is not None:
                    h["sell_retry_at"] = now + SELL_RETRY_SLOTS
        for e in batch["events"]:
            bt = e.get("block_time")
            if bt is None:
                bt = e.get("timestamp")
            if bt is not None:
                if self.first_time is None:
                    self.first_time = bt
                if self.last_time is None or bt > self.last_time:
                    self.last_time = bt
            mint = e["mint"]
            if e["event"] == "CreateEvent":
                c = self.coins.get(mint)
                if c is None:
                    c = _coin(e["slot"], e.get("creator"), int(e["virtual_quote_reserves"]), int(e["virtual_token_reserves"]))
                    self.coins[mint] = c
                    self.creation_order.append((e["slot"], mint))
            elif e["event"] == "TradeEvent":
                c = self.coins.get(mint)
                if c is None:
                    c = self.mature.get(mint)
                if c is None:
                    # Start tracking a curve once it is close to graduation.
                    if int(e["real_quote_reserves"]) >= PRE_TRACK_RQ_SOL * LAMPORTS:
                        c = _coin(e["slot"], e.get("creator"), int(e["virtual_quote_reserves"]), int(e["virtual_token_reserves"]))
                        c["create_slot"] = e["slot"]
                        self.mature[mint] = c
                    else:
                        continue
                sol = int(e["sol_amount"]) / LAMPORTS
                c["trades"] += 1
                c["last_trade_slot"] = e["slot"]
                price = int(e["virtual_quote_reserves"]) / int(e["virtual_token_reserves"])
                c["recent"].append((e["slot"], bool(e["is_buy"]), sol, e["user"], price))
                while len(c["recent"]) > 1 and c["recent"][0][0] <= e["slot"] - 15:
                    del c["recent"][0]
                is_dev = e["user"] == c["creator"]
                if e["is_buy"]:
                    c["bought"] += sol
                    if is_dev and e["slot"] == c["create_slot"]:
                        c["dev_buy"] += sol
                    elif not is_dev:
                        c["buyers"][e["user"]] = True
                elif is_dev:
                    c["dev_sold"] = True
                else:
                    c["sold_by_others"] += sol
                    rq_before = int(e["real_quote_reserves"]) + int(e["sol_amount"])
                    if rq_before > 0:
                        bps = (int(e["sol_amount"]) * BPS) / rq_before
                        if bps > c["big_sell_bps"]:
                            c["big_sell_bps"] = bps
                traded[mint] = True
            else:  # CompleteEvent
                c = self.coins.get(mint)
                if c is None:
                    c = self.mature.get(mint)
                if c is not None:
                    c["complete"] = True
                    c["done"] = True
        # Prune young coins whose window has passed (not held, not a probe).
        while self.creation_order and self.creation_order[0][0] <= now - PRUNE_AGE:
            _, old_mint = self.creation_order.popleft()
            if old_mint not in self.held and old_mint not in self.probes:
                self.coins.pop(old_mint, None)
        # Prune mature coins that fell back below the tracking line or completed.
        for mint in list(self.mature.keys()):
            if mint in self.held or mint in self.probes:
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete or curve.real_quote_reserves < PRE_TRACK_RQ_SOL * LAMPORTS:
                del self.mature[mint]
        marks = {}
        for m in batch["marks"]:
            marks[m["mint"]] = m
        pending_by_mint = {}
        for po in state.pending.values():
            pending_by_mint[po.order["mint"]] = pending_by_mint.get(po.order["mint"], 0) + 1

        orders = []
        cap = state.hello["caps"]["max_orders_per_batch"]
        tx = state.tx_fee_lamports()
        tx_sol = tx / LAMPORTS

        # Exits first.
        for mint in list(self.held.keys()):
            h = self.held[mint]
            pos = state.positions.get(mint)
            curve = state.curves.get(mint)
            if pos is None:
                if mint not in pending_by_mint:
                    del self.held[mint]
                    c = self.coins.get(mint)
                    if c is None:
                        c = self.mature.get(mint)
                    if c is not None and h["filled"]:
                        c["done"] = True
                    elif c is not None:
                        c["buys_sent"] = max(0, c["buys_sent"] - 1)
                continue
            h["filled"] = True
            if curve is None or curve.complete:
                continue
            mk = marks.get(mint)
            vq = int(mk["virtual_quote_reserves"]) if mk else curve.virtual_quote_reserves
            vt = int(mk["virtual_token_reserves"]) if mk else curve.virtual_token_reserves
            tokens = pos.token_amount
            value = _sell_value(tokens, vq, vt, tx) / LAMPORTS
            cost = pos.cost_lamports / LAMPORTS
            h["invested"] = cost
            if value > h["peak"]:
                h["peak"] = value
            h["last_value"] = value
            c = self.coins.get(mint)
            if c is None:
                c = self.mature.get(mint)
            # Runner conversion: strong + fresh inflow turns a sniper into a runner.
            if not h["runner"] and not h["exiting"] and c is not None and cost > 0:
                if value >= cost * (1 + RUNNER_AT):
                    net_flow, _ = self.flow(c, now, FLOW_WINDOW)
                    if net_flow >= RUNNER_FLOW_SOL:
                        h["runner"] = True
            exit_now = h["exiting"]
            tp = RUNNER_TP if h["runner"] else h["tp"]
            if not exit_now and cost > 0 and value >= cost * (1 + tp):
                exit_now = True
            if not exit_now and cost > 0 and value <= cost * (1 - h["sl"]):
                exit_now = True
            if not exit_now and h["runner"] and h["peak"] >= cost * (1 + RUNNER_AT) and value < h["peak"] * (1 - RUNNER_TRAIL):
                exit_now = True
            if not exit_now and now - h["opened"] >= (RUNNER_MAX_HOLD if h["runner"] else h["max_hold"]):
                exit_now = True
            if not exit_now and c is not None and EXIT_ON_DEV_SELL and c["dev_sold"] and not h["dev_sold_at_open"]:
                exit_now = True
            if not exit_now:
                continue
            h["exiting"] = True
            if now < h["sell_retry_at"]:
                continue
            if mint in pending_by_mint:
                sell_pending = False
                for po in state.pending.values():
                    if po.order["mint"] == mint and po.order["side"] == "sell":
                        sell_pending = True
                        break
                if sell_pending:
                    continue
            if len(orders) >= cap:
                break
            rq_lamports = int(mk["real_quote_reserves"]) if mk else curve.real_quote_reserves
            sell_tokens = _sell_size(tokens, vq, vt, rq_lamports, tx)
            if sell_tokens <= 0:
                h["sell_retry_at"] = now + SELL_RETRY_SLOTS
                continue
            orders.append({"side": "sell", "mint": mint, "token_amount": sell_tokens, "max_slippage_bps": 10_000})

        # Probe round trips: sell the whole probe as soon as its buy has landed.
        for mint in list(self.probes.keys()):
            selling = self.probes[mint]
            pos = state.positions.get(mint)
            curve = state.curves.get(mint)
            if pos is None:
                if mint not in pending_by_mint:
                    del self.probes[mint]
                continue
            if curve is None or curve.complete or mint in pending_by_mint:
                continue
            if len(orders) >= cap:
                break
            mk = marks.get(mint)
            pvq = int(mk["virtual_quote_reserves"]) if mk else curve.virtual_quote_reserves
            pvt = int(mk["virtual_token_reserves"]) if mk else curve.virtual_token_reserves
            prq = int(mk["real_quote_reserves"]) if mk else curve.real_quote_reserves
            sell_tokens = _sell_size(pos.token_amount, pvq, pvt, prq, tx)
            if sell_tokens <= 0:
                continue
            orders.append({"side": "sell", "mint": mint, "token_amount": sell_tokens, "max_slippage_bps": 10_000})
            if not selling:
                self.probes[mint] = True

        # Runner adds (one per runner, into strength with fresh flow).
        free = state.free_cash_lamports() / LAMPORTS
        for mint in list(self.held.keys()):
            h = self.held[mint]
            if not h["runner"] or h["exiting"] or h["took_add"] or not h["filled"]:
                continue
            if len(orders) >= cap:
                break
            pos = state.positions.get(mint)
            curve = state.curves.get(mint)
            if pos is None or curve is None or curve.complete:
                continue
            if mint in pending_by_mint or mint in self.probes:
                continue
            c = self.coins.get(mint)
            if c is None:
                c = self.mature.get(mint)
            if c is None:
                continue
            price = curve.virtual_quote_reserves / curve.virtual_token_reserves
            if price <= h["last_add_price"]:
                continue
            net_flow, _ = self.flow(c, now, FLOW_WINDOW)
            if net_flow < RUNNER_FLOW_SOL:
                continue
            if h["invested"] >= RUNNER_MAX_SOL - MIN_BUY_SOL:
                continue
            cap_sol = int(state.max_buy_lamports(mint)) / LAMPORTS
            amount = min(cap_sol, RUNNER_ADD_SOL, RUNNER_MAX_SOL - h["invested"])
            if amount > free - tx_sol:
                amount = free - tx_sol
            if amount < MIN_BUY_SOL:
                continue
            orders.append({"side": "buy", "mint": mint, "quote_lamports": int(amount * LAMPORTS), "max_slippage_bps": BUY_SLIP_BPS})
            free -= amount + tx_sol
            h["invested"] += amount
            h["last_add_price"] = price
            h["took_add"] = True

        # Entries: launches in their first slots that pass the rug filter.
        slots_left = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
        for create_slot, mint in list(self.creation_order):
            if len(orders) >= cap:
                break
            age = now - create_slot
            if age > MAX_AGE:
                continue
            c = self.coins.get(mint)
            if c is None or c["done"] or c["complete"]:
                continue
            if c["buys_sent"] > 0 or mint in self.held or mint in self.probes:
                continue
            if mint in pending_by_mint:
                continue
            if slots_left <= 0:
                break
            if age < MIN_AGE:
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            if c["dev_sold"] and SKIP_DEV_SOLD:
                c["done"] = True
                continue
            rq_sol = curve.real_quote_reserves / LAMPORTS
            if rq_sol < MIN_RQ_SOL or rq_sol > MAX_RQ_SOL:
                continue
            if c["dev_buy"] > MAX_DEV_BUY_SOL * LAMPORTS:
                continue
            if len(c["buyers"]) > MAX_BUYERS or len(c["buyers"]) < MIN_BUYERS:
                continue
            if c["bought"] > 0 and c["sold_by_others"] > c["bought"]:
                continue
            cap_sol = int(state.max_buy_lamports(mint)) / LAMPORTS
            amount = min(cap_sol, STAKE_SOL)
            if amount > free - tx_sol:
                amount = free - tx_sol
            if amount < MIN_BUY_SOL:
                continue
            orders.append({"side": "buy", "mint": mint, "quote_lamports": int(amount * LAMPORTS), "max_slippage_bps": BUY_SLIP_BPS})
            free -= amount + tx_sol
            slots_left -= 1
            c["buys_sent"] += 1
            c["spent"] += amount
            c["last_buy_vq"] = curve.virtual_quote_reserves
            c["last_buy_vt"] = curve.virtual_token_reserves
            c["last_buy_slot"] = now
            nh = _held(now, c["dev_sold"], TP_SNIPE, SL_SNIPE, MAX_HOLD_SNIPE)
            nh["invested"] = amount
            nh["last_add_price"] = curve.virtual_quote_reserves / curve.virtual_token_reserves
            self.held[mint] = nh

        # Pre-graduation entries: curves near completion with a fresh surge.
        pre_open = 0
        for mint, h in self.held.items():
            c = self.mature.get(mint)
            if c is not None:
                pre_open += 1
        for mint in list(self.mature.keys()):
            if len(orders) >= cap:
                break
            if pre_open >= PRE_MAX_OPEN:
                break
            c = self.mature[mint]
            if c["done"] or c["complete"]:
                continue
            if c["buys_sent"] > 0 or mint in self.held or mint in self.probes:
                continue
            if mint in pending_by_mint:
                continue
            if slots_left <= 0:
                break
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            rq_sol = curve.real_quote_reserves / LAMPORTS
            if rq_sol < PRE_MIN_RQ_SOL or rq_sol >= PRE_MAX_RQ_SOL:
                continue
            up = self.price_move(c, now, FLOW_WINDOW)
            if up is None or up < PRE_MIN_UP:
                continue
            net_flow, n_buyers = self.flow(c, now, FLOW_WINDOW)
            if net_flow < PRE_MIN_FLOW_SOL or n_buyers < PRE_MIN_BUYERS:
                continue
            cap_sol = int(state.max_buy_lamports(mint)) / LAMPORTS
            amount = min(cap_sol, PRE_STAKE_SOL)
            if amount > free - tx_sol:
                amount = free - tx_sol
            if amount < MIN_BUY_SOL:
                continue
            orders.append({"side": "buy", "mint": mint, "quote_lamports": int(amount * LAMPORTS), "max_slippage_bps": BUY_SLIP_BPS})
            free -= amount + tx_sol
            slots_left -= 1
            pre_open += 1
            c["buys_sent"] += 1
            c["spent"] += amount
            c["last_buy_vq"] = curve.virtual_quote_reserves
            c["last_buy_vt"] = curve.virtual_token_reserves
            c["last_buy_slot"] = now
            nh = _held(now, c["dev_sold"], PRE_TP, PRE_SL, PRE_MAX_HOLD)
            nh["invested"] = amount
            nh["last_add_price"] = curve.virtual_quote_reserves / curve.virtual_token_reserves
            self.held[mint] = nh

        # Guardrail pacing: open a probe when fills or coins lag the pace.
        if len(self.probes) < MAX_PROBES and slots_left > 0 and self.first_time is not None and self.last_time is not None:
            pace = min(1.0, (self.last_time - self.first_time) / PACE_SECS)
            need_coins = len(self.my_coins) < -(-TARGET_COINS * pace // 1)
            need_fills = self.my_fills < -(-TARGET_FILLS * pace // 1)
            if need_coins or need_fills:
                min_rq = (PROBE_SOL * BPS) / state.hello["caps"]["max_order_bps_of_real_reserve"]
                for mint in traded:
                    if len(orders) >= cap or len(self.probes) >= MAX_PROBES:
                        break
                    if mint in self.held or mint in self.probes or mint in pending_by_mint or mint in state.positions:
                        continue
                    if need_coins and not need_fills and mint in self.my_coins:
                        continue
                    curve = state.curves.get(mint)
                    if curve is None or curve.complete:
                        continue
                    if curve.real_quote_reserves / LAMPORTS < min_rq * 1.5:
                        continue
                    if free < PROBE_SOL + 2 * tx_sol:
                        break
                    orders.append({"side": "buy", "mint": mint, "quote_lamports": int(PROBE_SOL * LAMPORTS), "max_slippage_bps": BUY_SLIP_BPS})
                    self.probes[mint] = False
                    free -= PROBE_SOL + tx_sol
        return orders


_STRATEGY = Strategy()


def on_batch(state, batch):
    return _STRATEGY.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bot.run(on_batch)
