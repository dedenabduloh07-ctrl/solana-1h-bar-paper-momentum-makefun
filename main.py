"""Deterministic paper-trading bot for hourly Solana bars (bars-replay/v1).

Strategy in one paragraph: every twelve bars, rank the universe by a
volatility-normalised blend of slow momentum (12h/24h log returns) minus a
short-horizon reversal term (3h/6h), hold the top four names at equal
weight, and scale total exposure by market breadth (the share of symbols
above their 12h-ago close): mostly cash in a broad decline, up to ~85%
invested in a broad advance. Rebalance bands keep turnover (and therefore
fees) low, a 7% trailing stop exits a holding between rebalances, and
pending buys are completed on later bars once sell proceeds land. No
network, no clock, no randomness: the same bars always produce the same
orders.
"""

import json
import math
import statistics
import sys

WARM_BARS = 13          # need a 12h lookback before the first decision
REBAL_EVERY = 12         # bars between target recomputations
TOP_N = 4
BAND = 0.10             # min |target - current| weight to trade
BAND_LATE = 0.02        # tighter band late, to clear the minimum-trades bar
EXPO_LOW, EXPO_MID, EXPO_HIGH = 0.15, 0.45, 0.85
TRAIL_STOP = 0.93       # sell if close falls 7% below its peak since entry
MAX_SLIPPAGE_BPS = 400


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.symbols = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.max_weight = hello["caps"]["max_weight_bps"] / 10000.0
        self.max_orders = hello["caps"]["max_orders_per_bar"]
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.warmup = int(hello.get("warmup_bars", 0))
        self.closes = {s: [] for s in self.symbols}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}       # symbol -> qty (int, qty_scale units)
        self.target = {}          # symbol -> target weight of equity
        self.peaks = {}           # symbol -> peak close since entry
        self.seq = -1
        self.bars_seen = 0
        self.orders_sent = 0
        self.next_id = 1

    # -- accounting helpers -------------------------------------------------
    def value(self, symbol, qty):
        if qty <= 0 or not self.closes[symbol]:
            return 0
        s = self.symbols[symbol]
        price = self.closes[symbol][-1]
        return qty * price * 10 ** self.quote_scale // 10 ** (
            s["qty_scale"] + s["price_scale"]
        )

    def weights_now(self):
        if self.equity <= 0:
            return {}
        return {
            s: self.value(s, q) / self.equity
            for s, q in self.positions.items()
            if q > 0
        }

    # -- signal -------------------------------------------------------------
    def score(self, closes):
        rets = [
            math.log(closes[i] / closes[i - 1])
            for i in range(max(1, len(closes) - 36), len(closes))
        ]
        vol = max(statistics.pstdev(rets) if len(rets) > 2 else 0.01, 0.002)

        def mom(k):
            return math.log(closes[-1] / closes[-1 - k]) / (vol * math.sqrt(k))

        slow = 0.5 * mom(12) + 0.5 * mom(24) if len(closes) > 24 else mom(12)
        fast = 0.6 * mom(3) + 0.4 * mom(6)
        return slow - 0.4 * fast

    def compute_target(self):
        breadth = sum(
            1 for cs in self.closes.values() if len(cs) > 12 and cs[-1] > cs[-13]
        ) / max(len(self.closes), 1)
        expo = EXPO_LOW if breadth < 0.3 else EXPO_MID if breadth < 0.55 else EXPO_HIGH
        ranked = sorted(self.symbols, key=lambda s: -self.score(self.closes[s]))
        picks = ranked[:TOP_N]
        w = min(self.max_weight, expo / len(picks))
        return {s: w for s in picks}

    # -- order construction ---------------------------------------------------
    def make_order(self, side, symbol, amount):
        # Wire order: side, client_id, symbol, amount field, slippage cap.
        amount_key = "notional_quote_units" if side == "buy" else "qty"
        order = {
            "side": side,
            "client_id": f"o{self.next_id}",
            "symbol": symbol,
            amount_key: str(int(amount)),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }
        self.next_id += 1
        return order

    def decide(self):
        if self.seq < self.warmup or self.bars_seen < WARM_BARS:
            return []
        is_rebal = (self.bars_seen - WARM_BARS) % REBAL_EVERY == 0
        if is_rebal:
            self.target = self.compute_target()
        band = BAND_LATE if (self.seq >= 40 and self.orders_sent < 8) else BAND
        cur = self.weights_now()
        orders = []

        # Trailing stops first: they override the stored target.
        stopped = set()
        for s, q in list(self.positions.items()):
            if q <= 0 or not self.closes[s]:
                continue
            peak = max(self.peaks.get(s, self.closes[s][-1]), self.closes[s][-1])
            self.peaks[s] = peak
            if self.closes[s][-1] < peak * TRAIL_STOP:
                stopped.add(s)
                orders.append(self.make_order("sell", s, q))
                self.target.pop(s, None)

        if is_rebal:
            for s, q in list(self.positions.items()):
                if q <= 0 or s in stopped:
                    continue
                t = self.target.get(s, 0.0)
                if cur.get(s, 0.0) - t > band:
                    held_value = self.value(s, q)
                    if held_value <= 0:
                        continue
                    sell_value = (cur[s] - t) * self.equity
                    qty = q if t == 0 else int(q * sell_value / held_value)
                    if qty > 0 and sell_value >= self.min_notional:
                        orders.append(self.make_order("sell", s, qty))

        # Buys: on rebalance bars, plus completion of pending target buys
        # once cash from earlier sells has landed.
        cash = self.cash
        for s, t in sorted(self.target.items()):
            if s in stopped:
                continue
            diff = t - cur.get(s, 0.0)
            if diff <= band:
                continue
            spend = int(min(diff * self.equity, cash))
            room = int(self.max_weight * self.equity) - self.value(
                s, self.positions.get(s, 0)
            )
            spend = min(spend, room)
            if spend >= self.min_notional:
                orders.append(self.make_order("buy", s, spend))
                cash -= spend
                self.peaks.setdefault(s, self.closes[s][-1])

        orders = orders[: self.max_orders]
        self.orders_sent += len(orders)
        return orders

    # -- wire -----------------------------------------------------------------
    def on_batch(self, batch):
        self.seq = batch["seq"]
        for bar in batch["bars"]:
            sym = bar["symbol"]
            if sym in self.closes:
                self.closes[sym].append(int(bar["c"]))
        self.bars_seen += 1
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {
            p["symbol"]: int(p["qty"]) for p in account["positions"]
        }
        for s in list(self.peaks):
            if self.positions.get(s, 0) <= 0:
                del self.peaks[s]
        return self.decide()


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            orders = bot.on_batch(msg)
            out.write(
                json.dumps(
                    {"type": "reply", "seq": msg["seq"], "orders": orders},
                    separators=(",", ":"),
                )
                + "\n"
            )
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
