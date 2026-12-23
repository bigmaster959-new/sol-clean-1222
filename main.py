#!/usr/bin/env python3
"""Clean hourly Solana paper bot: dip-buying inside an uptrend.

Protocol agent-fun/bars-replay/v1: newline JSON in (hello, batch,
done), one reply per batch echoing seq. Long only, paper money,
pure standard library, deterministic (no clock/env/randomness).

Idea, deliberately different from breakout/momentum rotation:
* Only symbols whose 21h EMA is rising versus 6 bars ago are
  eligible at all -- dips are bought only inside an uptrend, never
  as falling-knife catches in a downtrend.
* Among eligible symbols the bot buys the deepest short-term dip:
  the 4h return most below zero and the close furthest under its
  10h mean (z-score), provided the 4h drop is not a crash
  (worse than -9% is skipped as news, not a dip).
* It holds at most 3 names, equal-weighted toward a 72% book
  (24% cap each), rebalanced every 8 bars from bar 12 (or after
  warm-up), because hourly dips either bounce or fail quickly.
* Exits are profit-aware: a position up 8% over cost is sold at
  the next rebalance to bank the bounce; a position down 8% from
  cost is stopped out on any bar, guarding the drawdown limit.
* If no dip qualifies, the least-dipped eligible symbol gets a
  6% starter so the bot stays active; if nothing is in an
  uptrend, a 3% probe in the strongest 21h-EMA symbol keeps a
  toe in for a regime turn and the 8-trade minimum.
* Sells fill next open and cannot fund same-reply buys, so buys
  after a selling rebalance wait one bar for the cash to land.
* Slippage is capped at 350 bps past the decision close.
"""

import json
import math
import sys

TREND_EMA = 21
TREND_LOOKBACK = 6
DIP_BARS = 4
MEAN_BARS = 10
CRASH_FLOOR = -0.09
MAX_HOLDINGS = 3
FIRST_SEQ = 12
REBALANCE_EVERY = 8
CAP_WEIGHT = 0.24
BOOK_WEIGHT = 0.72
STARTER_WEIGHT = 0.06
PROBE_WEIGHT = 0.03
TAKE_PROFIT = 1.08
STOP_LOSS = 0.92
SLIPPAGE_BPS = 350
TRIM_BAND = 0.30


class DipBot:
    def __init__(self, hello):
        self.hello = hello
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.symbols = list(self.meta)
        self.quote_scale = hello["capital"]["quote_scale"]
        self.warmup = int(hello.get("warmup_bars", 0))
        self.start_seq = max(self.warmup, FIRST_SEQ)
        self.closes = {s: [] for s in self.symbols}
        self.last_close = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}
        self.deferred = None
        self.fills = 0
        self.counter = 0

    def next_id(self):
        self.counter += 1
        return "d%d" % self.counter

    def position_value(self, symbol):
        pos = self.positions.get(symbol)
        close = self.last_close.get(symbol)
        if not pos or close is None:
            return 0
        meta = self.meta[symbol]
        return pos[0] * close * 10 ** self.quote_scale // 10 ** (
            meta["qty_scale"] + meta["price_scale"]
        )

    def ema_series(self, symbol, span):
        hist = self.closes[symbol]
        if not hist:
            return []
        alpha = 2.0 / (span + 1)
        out = [hist[0]]
        for price in hist[1:]:
            out.append(alpha * price + (1.0 - alpha) * out[-1])
        return out

    def trend_rising(self, symbol):
        series = self.ema_series(symbol, TREND_EMA)
        if len(series) < TREND_LOOKBACK + 1:
            return False
        return series[-1] > series[-1 - TREND_LOOKBACK]

    def ret(self, symbol, bars):
        hist = self.closes[symbol]
        if len(hist) < 2:
            return 0.0
        back = min(bars, len(hist) - 1)
        then = hist[-1 - back]
        return hist[-1] / then - 1.0 if then > 0 else 0.0

    def zscore(self, symbol):
        hist = self.closes[symbol][-MEAN_BARS:]
        if len(hist) < 4:
            return 0.0
        mean = sum(hist) / len(hist)
        var = sum((p - mean) ** 2 for p in hist) / len(hist)
        sd = math.sqrt(var)
        return (hist[-1] - mean) / sd if sd > 0 else 0.0

    def dip_ranking(self):
        rows = []
        for symbol in self.symbols:
            if symbol not in self.last_close or len(self.closes[symbol]) < 6:
                continue
            dip = self.ret(symbol, DIP_BARS)
            z = self.zscore(symbol)
            # More negative = deeper dip = higher rank score.
            score = -(dip * 6.0 + z * 0.35)
            rows.append({
                "symbol": symbol,
                "score": score,
                "dip": dip,
                "eligible": self.trend_rising(symbol) and dip > CRASH_FLOOR,
            })
        rows.sort(key=lambda r: (-r["score"], r["symbol"]))
        return rows

    def targets(self):
        rows = self.dip_ranking()
        if not rows:
            return {}
        dips = [r for r in rows if r["eligible"] and r["dip"] < -0.004]
        picked = dips[:MAX_HOLDINGS]
        if picked:
            weight = min(CAP_WEIGHT, BOOK_WEIGHT / len(picked))
            return {r["symbol"]: weight for r in picked}
        eligible = [r for r in rows if r["eligible"]]
        if eligible:
            return {eligible[0]["symbol"]: STARTER_WEIGHT}
        strongest = max(rows, key=lambda r: self.ret(r["symbol"], TREND_EMA))
        return {strongest["symbol"]: PROBE_WEIGHT}

    def buy_orders(self, target):
        orders = []
        floor = int(self.hello["fees"]["min_notional_quote_units"])
        cash = self.cash
        for symbol in sorted(target, key=lambda s: (-target[s], s)):
            need = int(target[symbol] * self.equity) - self.position_value(symbol)
            amount = min(need, cash)
            if amount >= max(floor, self.equity // 300):
                orders.append({
                    "side": "buy",
                    "client_id": self.next_id(),
                    "symbol": symbol,
                    "notional_quote_units": str(amount),
                    "max_slippage_bps": SLIPPAGE_BPS,
                })
                cash -= amount
        return orders

    def sell_order(self, symbol, qty):
        return {
            "side": "sell",
            "client_id": self.next_id(),
            "symbol": symbol,
            "qty": str(qty),
            "max_slippage_bps": SLIPPAGE_BPS,
        }

    def rebalance(self):
        target = self.targets()
        sells = []
        for symbol in sorted(self.positions):
            qty, cost = self.positions[symbol]
            value = self.position_value(symbol)
            goal = int(target.get(symbol, 0.0) * self.equity)
            banked = cost > 0 and value >= TAKE_PROFIT * cost
            if symbol not in target or banked or goal < self.equity // 50:
                # Sub-2% goals are starter/probe remnants: exit
                # fully rather than trimming toward dust.
                sells.append(self.sell_order(symbol, qty))
            elif value > goal * (1.0 + TRIM_BAND) and value - goal > self.equity // 300:
                excess = (value - goal) * qty // value if value else 0
                if 0 < excess < qty:
                    sells.append(self.sell_order(symbol, excess))
        if sells:
            self.deferred = target
            return sells
        return self.buy_orders(target)

    def stop_losses(self):
        sells = []
        for symbol in sorted(self.positions):
            qty, cost = self.positions[symbol]
            if cost > 0 and self.position_value(symbol) <= STOP_LOSS * cost:
                sells.append(self.sell_order(symbol, qty))
        return sells

    def on_batch(self, batch):
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            close = int(bar["c"])
            self.last_close[symbol] = close
            if symbol in self.closes:
                self.closes[symbol].append(float(close))
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {
            p["symbol"]: (int(p["qty"]), int(p["cost_quote_units"]))
            for p in account["positions"]
        }
        self.fills += sum(1 for f in batch["fills"] if f["status"] == "filled")
        seq = batch["seq"]
        if seq < self.warmup:
            return []
        if self.deferred is not None:
            target, self.deferred = self.deferred, None
            return self.buy_orders(target)
        if seq >= self.start_seq and (seq - self.start_seq) % REBALANCE_EVERY == 0:
            return self.rebalance()
        stops = self.stop_losses()
        if stops:
            return stops
        if seq - self.start_seq >= 36 and self.fills < 8:
            for row in self.dip_ranking():
                if row["symbol"] not in self.positions:
                    return self.buy_orders({row["symbol"]: 0.025})
        return []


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
            bot = DipBot(msg)
        elif kind == "batch" and bot is not None:
            orders = bot.on_batch(msg)
            cap = int(bot.hello["caps"]["max_orders_per_bar"])
            reply = {"type": "reply", "seq": msg["seq"], "orders": orders[:cap]}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
