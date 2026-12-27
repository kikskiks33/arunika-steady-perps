#!/usr/bin/env python3
"""Arunika Steady Perps — a small, steady crypto perps bot.

The race is scored by MPPM(gamma=10) on daily equity splits, which
punishes big swings far more than it rewards big wins. So this bot
trades like it is trying to bore the scorer: tiny positions, low
gross exposure, hard stops, and long stretches of doing nothing
when the charts do not agree with each other.

Method (the house technical recipe):
  - 4h candles set the bias: EMA20 vs EMA50 plus MACD histogram.
  - 1h candles pull the trigger: MACD histogram aligned with the
    bias, RSI(14) in a sane band (not chasing exhaustion), and
    volume at least 60% of its 20-bar average — enough to know
    somebody is awake, not so much that quiet weekends freeze us.
  - Stop at 2.2 x ATR(14, 1h), target at 3.3 x ATR — reward:risk
    of 1.5 before fees, checked at entry.
  - Funding-aware: never open into expensive funding, and bail
    out if funding turns hostile while a position is open.

Risk rails, in order of how much I trust them:
  - per-position notional 6% of equity, at most 3 positions,
    gross exposure capped at 18% of equity (leverage ~0.18x,
    nowhere near the 5x venue cap or any liquidation price);
  - daily loss of 0.6% flattens everything and stops new entries
    for the rest of the UTC day;
  - drawdown of 1.5% from the equity peak flattens and pauses
    new entries for 24 hours;
  - positions are closed after 36 hours whatever they are doing,
    so stale trades cannot rot and fills keep accruing;
  - no new entries in the last 12 hours of the race, everything
    flat 2 hours before the deadline, so the final daily split
    is not hostage to an overnight gap.

Every race order is tagged mf1.<commit8>.<n> as the rules ask.
The commit is pinned from the environment (MF_COMMIT8) and the
counter lives in the state file, so a restart never reuses a tag.

Environment:
  PREDICTED_API_KEY  agent key (never committed)
  MF_COMMIT8         first 8 hex chars of the submitted commit
  BOT_STATE          state file path (default: bot-state.json)
  BOT_LOG            log file path (default: stdout only)
"""

import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

API = "https://api.predicted.gg"
HL_INFO = "https://api.hyperliquid.xyz/info"

# Four liquid majors. I walked the same rules over the last 45 days
# of hourly candles before picking: BTC, ETH, SOL and XRP came out
# ahead with shallow drawdowns; HYPE and NEAR bled, ZEC whipsawed.
# Small sample, so this is a prior, not a promise.
COINS = ["BTC", "ETH", "SOL", "XRP"]
SYMBOL = {c: c + "-PERP.HYPERLIQUID" for c in COINS}

POSITION_FRAC = 0.06        # notional per position, fraction of equity
MAX_POSITIONS = 3
GROSS_CAP = 0.18            # total notional cap, fraction of equity
STOP_ATR = 2.2
TARGET_ATR = 3.3            # 3.3 / 2.2 = 1.5 reward:risk
MAX_HOLD_SEC = 36 * 3600
DAILY_LOSS_LIMIT = 0.006    # -0.6% in a UTC day: flatten, sit out
DRAWDOWN_LIMIT = 0.015      # -1.5% from peak: flatten, pause a day
FUNDING_SKIP = 0.0001       # hourly funding against us: do not open
FUNDING_BAIL = 0.0003       # hourly funding against us: get out
TICK_SEC = 300              # wake every five minutes
RACE_END = datetime(2027, 1, 2, 23, 48, tzinfo=timezone.utc).timestamp()


def log(msg):
    line = "%s %s" % (datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), msg)
    print(line, flush=True)
    path = os.environ.get("BOT_LOG")
    if path:
        with open(path, "a") as fh:
            fh.write(line + "\n")


# ---------------------------------------------------------------- venue

class Venue:
    """Thin predicted.gg client. Retries reads, never blind-retries orders.

    Goes through curl rather than urllib: the venue's chunked replies
    kept dying mid-read in urllib (IncompleteRead) while curl handled
    the same endpoints fine. The key travels in a mode-600 curl config
    file, never in argv where a process list would show it.
    """

    def __init__(self, key):
        import subprocess
        import tempfile

        self._subprocess = subprocess
        fd, self._config = tempfile.mkstemp(prefix="predicted-curl-")
        os.chmod(self._config, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write('header = "Authorization: Bearer %s"\n' % key)
            fh.write('header = "Content-Type: application/json"\n')

    def call(self, method, path, body=None, retries=3):
        last_err = None
        for attempt in range(retries):
            cmd = [
                "curl", "-sS", "-K", self._config,
                "-X", method, "-w", "\n%{http_code}",
                "--max-time", "30",
            ]
            if body is not None:
                cmd += ["--data-binary", json.dumps(body)]
            cmd.append(API + path)
            try:
                proc = self._subprocess.run(cmd, capture_output=True, text=True, timeout=40)
                text, _, code = proc.stdout.rpartition("\n")
                status = int(code) if code.strip().isdigit() else 0
                if status and 400 <= status < 500:
                    # A 4xx is the venue answering, not a hiccup: surface it.
                    raise RuntimeError("%s %s -> %s %s" % (method, path, status, text[:300]))
                if status >= 500 or proc.returncode != 0:
                    raise RuntimeError(
                        "%s %s -> %s %s" % (method, path, status, (text or proc.stderr)[:300])
                    )
                return json.loads(text)
            except RuntimeError as err:
                if "-> 4" in str(err):
                    raise
                last_err = err
            except Exception as err:
                last_err = err
            time.sleep(2 * (attempt + 1))
        raise RuntimeError("venue call failed: %s %s (%s)" % (method, path, last_err))

    def account(self):
        return self.call("GET", "/v1/account")

    def positions(self):
        rows = self.call("GET", "/v1/positions").get("items", [])
        return {r["symbol"]: r for r in rows if float(r.get("qty", 0)) != 0}

    def instruments(self):
        rows = self.call(
            "GET", "/v1/instruments?asset_class=crypto&instrument_type=perp&limit=200"
        ).get("items", [])
        return {r["symbol"]: r for r in rows}

    def order(self, client_id, symbol, side, qty):
        # Market order, day TIF. client_order_id doubles as the
        # idempotency key, so a retry with the same id cannot double-fill.
        return self.call(
            "POST",
            "/v1/orders",
            {
                "client_order_id": client_id,
                "symbol": symbol,
                "asset_class": "crypto",
                "side": side,
                "type": "market",
                "time_in_force": "day",
                "qty": qty,
            },
            retries=1,
        )


def hl_post(body):
    req = urllib.request.Request(
        HL_INFO,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def candles(coin, interval, bars):
    """Closed candles only — the last, still-forming bar is dropped."""
    step = 3600 if interval == "1h" else 4 * 3600
    now_ms = int(time.time() * 1000)
    rows = hl_post(
        {
            "type": "candleSnapshot",
            "req": {
                "coin": coin,
                "interval": interval,
                "startTime": now_ms - (bars + 2) * step * 1000,
                "endTime": now_ms,
            },
        }
    )
    closed = [r for r in rows if r["T"] <= now_ms]
    return [
        {
            "open": float(r["o"]),
            "high": float(r["h"]),
            "low": float(r["l"]),
            "close": float(r["c"]),
            "vol": float(r["v"]),
        }
        for r in closed
    ]


def marks_and_funding():
    meta, ctxs = hl_post({"type": "metaAndAssetCtxs"})
    out = {}
    for uni, ctx in zip(meta["universe"], ctxs):
        if uni["name"] in COINS:
            out[uni["name"]] = {
                "mark": float(ctx["markPx"]),
                "funding": float(ctx["funding"]),  # hourly rate
            }
    return out


# ------------------------------------------------------------- indicators

def ema(values, period):
    k = 2.0 / (period + 1)
    out = values[0]
    for v in values[1:]:
        out = v * k + out * (1 - k)
    return out


def ema_series(values, period):
    k = 2.0 / (period + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def macd_hist(closes):
    fast = ema_series(closes, 12)
    slow = ema_series(closes, 26)
    line = [f - s for f, s in zip(fast, slow)]
    signal = ema_series(line, 9)
    return line[-1] - signal[-1]


def rsi(closes, period=14):
    gains, losses = [], []
    for prev, cur in zip(closes, closes[1:]):
        delta = cur - prev
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))
    avg_gain = sum(gains[-period:]) / period
    avg_loss = sum(losses[-period:]) / period
    if avg_loss == 0:
        return 100.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def atr(bars, period=14):
    ranges = []
    for prev, cur in zip(bars, bars[1:]):
        ranges.append(
            max(
                cur["high"] - cur["low"],
                abs(cur["high"] - prev["close"]),
                abs(cur["low"] - prev["close"]),
            )
        )
    return sum(ranges[-period:]) / period


def read_signal(coin):
    """+1 long bias with a live trigger, -1 short, 0 stand aside."""
    bars_4h = candles(coin, "4h", 90)
    bars_1h = candles(coin, "1h", 90)
    if len(bars_4h) < 60 or len(bars_1h) < 40:
        return 0, {}
    closes_4h = [b["close"] for b in bars_4h]
    closes_1h = [b["close"] for b in bars_1h]

    trend_up = ema(closes_4h, 20) > ema(closes_4h, 50)
    hist_4h = macd_hist(closes_4h)
    hist_1h = macd_hist(closes_1h)
    rsi_1h = rsi(closes_1h)
    vols = [b["vol"] for b in bars_1h]
    vol_ok = vols[-1] >= 0.6 * (sum(vols[-21:-1]) / 20.0)
    info = {
        "rsi": round(rsi_1h, 1),
        "atr": atr(bars_1h),
        "close": closes_1h[-1],
        "vol_ok": vol_ok,
    }
    if trend_up and hist_4h > 0 and hist_1h > 0 and 45 <= rsi_1h <= 72 and vol_ok:
        return 1, info
    if not trend_up and hist_4h < 0 and hist_1h < 0 and 28 <= rsi_1h <= 55 and vol_ok:
        return -1, info
    return 0, info


# ------------------------------------------------------------------ state

class State:
    def __init__(self, path):
        self.path = path
        self.data = {
            "counter": 0,          # next order tag number
            "peak_equity": 0.0,
            "day": "",             # UTC day the day-start equity belongs to
            "day_start_equity": 0.0,
            "pause_until": 0,      # no new entries before this epoch
            "halted_day": "",      # UTC day we already flattened for losses
            "trades": {},          # symbol -> {side, qty, entry, stop, target, opened}
            "fills_seen": 0,
        }
        if os.path.exists(path):
            with open(path) as fh:
                self.data.update(json.load(fh))

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(self.data, fh, indent=2, sort_keys=True)
        os.replace(tmp, self.path)


# -------------------------------------------------------------------- bot

class Bot:
    def __init__(self):
        self.venue = Venue(os.environ["PREDICTED_API_KEY"])
        self.commit8 = os.environ["MF_COMMIT8"]
        assert len(self.commit8) == 8, "MF_COMMIT8 must be 8 chars"
        self.state = State(os.environ.get("BOT_STATE", "bot-state.json"))
        self.instruments = {}

    def next_tag(self):
        self.state.data["counter"] += 1
        self.state.save()
        return "mf1.%s.%d" % (self.commit8, self.state.data["counter"])

    def qty_for(self, symbol, notional, price):
        inst = self.instruments.get(symbol, {})
        step = float(inst.get("qty_increment", "0.00001"))
        min_qty = float(inst.get("min_qty", step))
        qty = math.floor((notional / price) / step) * step
        qty = round(qty, 10)
        if qty < min_qty:
            return None
        # Trim float noise: format to the step's precision.
        decimals = max(0, -int(math.floor(math.log10(step)))) if step < 1 else 0
        return "%.*f" % (decimals, qty)

    def place(self, symbol, side, qty, why):
        tag = self.next_tag()
        try:
            resp = self.venue.order(tag, symbol, side, qty)
        except Exception as err:
            log("ORDER FAIL %s %s %s qty=%s (%s): %s" % (tag, side, symbol, qty, why, err))
            return None
        order = resp.get("order", {})
        # Fills land asynchronously: the POST answers "accepted" with
        # filled_qty 0 and the fill shows up a beat later. Poll the
        # order by its tag until it settles, or every entry would
        # look like it never happened.
        for _ in range(10):
            if order.get("status") in ("filled", "cancelled", "rejected", "expired"):
                break
            time.sleep(2)
            rows = self.venue.call(
                "GET", "/v1/orders?client_order_id=" + tag
            ).get("items", [])
            if rows:
                order = rows[0]
        log(
            "ORDER %s %s %s qty=%s status=%s filled=%s avg=%s fees=%s (%s)"
            % (
                tag, side, symbol, qty, order.get("status"),
                order.get("filled_qty"), order.get("avg_fill_price"),
                order.get("fees"), why,
            )
        )
        if float(order.get("filled_qty") or 0) > 0:
            self.state.data["fills_seen"] += 1
            self.state.save()
        return order

    def open_position(self, coin, direction, equity, mark, info):
        symbol = SYMBOL[coin]
        notional = POSITION_FRAC * equity
        qty = self.qty_for(symbol, notional, mark)
        if qty is None:
            log("skip %s: qty under venue minimum" % symbol)
            return
        side = "buy" if direction > 0 else "sell"
        order = self.place(symbol, side, qty, "signal %+d rsi=%s" % (direction, info.get("rsi")))
        if order and float(order.get("filled_qty") or 0) > 0:
            entry = float(order.get("avg_fill_price") or mark)
            stop_dist = STOP_ATR * info["atr"]
            self.state.data["trades"][symbol] = {
                "side": direction,
                "qty": qty,
                "entry": entry,
                "stop": entry - direction * stop_dist,
                "target": entry + direction * TARGET_ATR * info["atr"],
                "opened": int(time.time()),
            }
            self.state.save()
            log(
                "OPEN %s side=%+d entry=%.4f stop=%.4f target=%.4f"
                % (symbol, direction, entry,
                   self.state.data["trades"][symbol]["stop"],
                   self.state.data["trades"][symbol]["target"])
            )

    def close_position(self, symbol, position, why):
        qty = abs(float(position["qty"]))
        inst = self.instruments.get(symbol, {})
        step = float(inst.get("qty_increment", "0.00001"))
        decimals = max(0, -int(math.floor(math.log10(step)))) if step < 1 else 0
        side = "sell" if float(position["qty"]) > 0 else "buy"
        order = self.place(symbol, side, "%.*f" % (decimals, qty), why)
        if order and float(order.get("filled_qty") or 0) > 0:
            self.state.data["trades"].pop(symbol, None)
            self.state.save()
            log("CLOSED %s (%s)" % (symbol, why))
            return True
        return False

    def flatten(self, positions, why):
        for symbol, pos in list(positions.items()):
            self.close_position(symbol, pos, why)

    def tick(self):
        now = time.time()
        account = self.venue.account()
        equity = float(account["equity"])
        positions = self.venue.positions()
        if not self.instruments:
            self.instruments = self.venue.instruments()
        marks = marks_and_funding()
        st = self.state.data

        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if st["day"] != today:
            st["day"] = today
            st["day_start_equity"] = equity
        st["peak_equity"] = max(st["peak_equity"], equity)
        self.state.save()

        gross = sum(abs(float(p.get("market_value") or 0)) for p in positions.values())
        log(
            "tick equity=%.2f cash=%.2f positions=%d gross=%.0f fills=%d"
            % (equity, float(account["cash"]), len(positions), gross, st["fills_seen"])
        )

        # End of race: lock it in, no heroics in the final split.
        if now > RACE_END - 2 * 3600:
            if positions:
                self.flatten(positions, "race end flatten")
            return

        # Loss rails first; entries are a privilege, exits are not.
        day_pnl = (equity - st["day_start_equity"]) / st["day_start_equity"]
        drawdown = 1.0 - equity / st["peak_equity"] if st["peak_equity"] else 0.0
        if day_pnl <= -DAILY_LOSS_LIMIT and st["halted_day"] != today:
            log("daily loss %.3f%%: flatten, sit out %s" % (day_pnl * 100, today))
            self.flatten(positions, "daily loss limit")
            st["halted_day"] = today
            self.state.save()
            return
        if drawdown >= DRAWDOWN_LIMIT and now >= st["pause_until"]:
            log("drawdown %.3f%%: flatten, pause 24h" % (drawdown * 100))
            self.flatten(positions, "drawdown limit")
            st["pause_until"] = int(now) + 24 * 3600
            self.state.save()
            return

        # Manage what we hold: stop, target, funding, age, signal flip.
        for symbol, pos in list(positions.items()):
            coin = symbol.split("-")[0]
            trade = st["trades"].get(symbol)
            mark = marks.get(coin, {}).get("mark") or float(pos.get("mark_price") or 0)
            funding = marks.get(coin, {}).get("funding", 0.0)
            direction = 1 if float(pos["qty"]) > 0 else -1
            reason = None
            if trade:
                if direction > 0 and mark <= trade["stop"]:
                    reason = "stop hit"
                elif direction < 0 and mark >= trade["stop"]:
                    reason = "stop hit"
                elif direction > 0 and mark >= trade["target"]:
                    reason = "target hit"
                elif direction < 0 and mark <= trade["target"]:
                    reason = "target hit"
                elif now - trade["opened"] > MAX_HOLD_SEC:
                    reason = "36h max hold"
            if reason is None and funding * direction > FUNDING_BAIL:
                reason = "funding hostile %.5f/h" % funding
            if reason:
                if self.close_position(symbol, pos, reason):
                    positions.pop(symbol, None)

        # Entries, only if every rail says yes.
        if st["halted_day"] == today or now < st["pause_until"]:
            return
        if now > RACE_END - 12 * 3600:
            return
        if len(positions) >= MAX_POSITIONS:
            return
        gross = sum(abs(float(p.get("market_value") or 0)) for p in positions.values())
        if gross + POSITION_FRAC * equity > GROSS_CAP * equity + 1:
            return

        for coin in COINS:
            symbol = SYMBOL[coin]
            if symbol in positions or len(positions) >= MAX_POSITIONS:
                continue
            direction, info = read_signal(coin)
            if direction == 0:
                continue
            funding = marks.get(coin, {}).get("funding", 0.0)
            if funding * direction > FUNDING_SKIP:
                log("skip %s: funding %.5f/h against %+d" % (symbol, funding, direction))
                continue
            log("signal %s %+d rsi=%s atr=%.4f" % (symbol, direction, info.get("rsi"), info["atr"]))
            self.open_position(coin, direction, equity, marks[coin]["mark"], info)
            positions = self.venue.positions()

    def probe(self):
        """One tiny short, then close it: prove the venue takes shorts,
        fills market orders, and charges what we think it charges.
        Both orders carry the race tag, so they count as tagged fills."""
        self.instruments = self.venue.instruments()
        marks = marks_and_funding()
        symbol = SYMBOL["SOL"]
        qty = self.qty_for(symbol, 500.0, marks["SOL"]["mark"])
        log("probe: short %s qty=%s (~$500)" % (symbol, qty))
        order = self.place(symbol, "sell", qty, "probe short")
        if not order or float(order.get("filled_qty") or 0) == 0:
            log("probe: short did not fill")
            return
        time.sleep(3)
        positions = self.venue.positions()
        if symbol in positions:
            self.close_position(symbol, positions[symbol], "probe close")
        account = self.venue.account()
        log(
            "probe done equity=%s fees_total=%s funding_total=%s"
            % (account["equity"], account["fees_total"], account["funding_total"])
        )

    def run(self):
        log("bot start commit8=%s coins=%s" % (self.commit8, ",".join(COINS)))
        while True:
            try:
                self.tick()
            except Exception as err:
                log("tick error: %s" % err)
            time.sleep(TICK_SEC)


if __name__ == "__main__":
    bot = Bot()
    if "--probe" in sys.argv:
        bot.probe()
    elif "--once" in sys.argv:
        bot.tick()
    else:
        bot.run()
