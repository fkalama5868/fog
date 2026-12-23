#!/usr/bin/env python3
"""Day-trading maths: analyze, size, backtest, paper. Standard library only.

Never contacts a broker or exchange and has no way to place a real order.
Every command prints JSON; errors go to stderr with exit code 2.
"""
import argparse
import csv
import json
import math
import os
import re
import sys
from collections import Counter
from datetime import datetime, time, timedelta, timezone
from decimal import ROUND_FLOOR, Decimal
from zoneinfo import ZoneInfo

ALIASES = {
    "ts": ("timestamp", "datetime", "date", "time", "t"),
    "open": ("open", "o"), "high": ("high", "h"), "low": ("low", "l"),
    "close": ("close", "c"), "volume": ("volume", "vol", "v"),
}


class TraderError(Exception):
    pass


# ---------- data ----------

def parse_time(value, tz):
    text = str(value).strip()
    if re.fullmatch(r"\d+(\.\d+)?", text):
        number = float(text)
        return datetime.fromtimestamp(number / 1000 if number > 1e11 else number, tz)
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise TraderError(f"Unreadable timestamp: {text!r}") from None
    return dt.replace(tzinfo=tz) if dt.tzinfo is None else dt.astimezone(tz)


def parse_session(text):
    if not text:
        return None
    try:
        start, end = (time.fromisoformat(p) for p in text.split("-"))
    except ValueError:
        raise TraderError("--session must look like 09:30-16:00") from None
    if start == end:
        raise TraderError("--session start and end are the same")
    return start, end


def load_bars(path, tz, session=None, now=None):
    """Return (closed bars oldest first, interval, warnings)."""
    with open(path, encoding="utf-8-sig", newline="") as f:
        if path.lower().endswith(".json"):
            rows = json.load(f)
            if isinstance(rows, dict):
                rows = next((rows[k] for k in ("data", "candles", "bars") if k in rows), None)
        else:
            rows = list(csv.DictReader(f))
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
        raise TraderError("No candles found; expected CSV with headers or a JSON list of objects")

    names = {str(k).strip().lower(): k for k in rows[0]}
    cols = {}
    for field, options in ALIASES.items():
        cols[field] = next((names[o] for o in options if o in names), None)
        if cols[field] is None:
            raise TraderError(f"Missing {field} column; found {sorted(names)}")

    by_time = {}
    for n, row in enumerate(rows, 1):
        try:
            bar = {k: float(row[cols[k]]) for k in ("open", "high", "low", "close", "volume")}
        except (TypeError, ValueError, KeyError):
            raise TraderError(f"Candle {n} has a missing or non-numeric value") from None
        if not all(math.isfinite(v) for v in bar.values()) or bar["low"] <= 0 or bar["volume"] < 0:
            raise TraderError(f"Candle {n} has an impossible value")
        if bar["high"] < max(bar["open"], bar["close"]) or bar["low"] > min(bar["open"], bar["close"]):
            raise TraderError(f"Candle {n} has a high/low that does not contain its open/close")
        bar["ts"] = parse_time(row[cols["ts"]], tz)
        by_time[bar["ts"].timestamp()] = bar
    warnings = []
    if len(by_time) < len(rows):
        warnings.append(f"Dropped {len(rows) - len(by_time)} duplicate candles")
    bars = [by_time[k] for k in sorted(by_time)]
    if len(bars) < 2:
        raise TraderError("Need at least 2 candles")

    gaps = Counter(b["ts"].timestamp() - a["ts"].timestamp() for a, b in zip(bars, bars[1:]))
    interval = timedelta(seconds=gaps.most_common(1)[0][0])
    if interval >= timedelta(days=1):
        raise TraderError("These are daily or longer candles; day trading needs intraday data")

    now = now or datetime.now(timezone.utc)
    if bars[-1]["ts"] > now:
        raise TraderError("Last candle is in the future; check the time zone (--tz)")
    if bars[-1]["ts"].timestamp() + interval.total_seconds() > now.timestamp():
        bars.pop()
        warnings.append("Dropped the last candle because it is still forming")
    if session:
        if session[0] < session[1]:
            bars = [b for b in bars if session[0] <= b["ts"].time() < session[1]]
        else:
            bars = [b for b in bars if b["ts"].time() >= session[0] or b["ts"].time() < session[1]]
    if not bars:
        raise TraderError("No closed candles left after filtering")

    empty = sum(b["volume"] == 0 for b in bars)
    if empty / len(bars) > 0.05:
        warnings.append(f"{empty} of {len(bars)} candles have no volume: too illiquid (or volume is not "
                        "supplied), so VWAP, ATR and relative volume are unreliable")
    start = session[0] if session else time(0)
    overnight = bool(session) and session[0] > session[1]
    missing = 0
    for i, b in enumerate(bars):
        # An overnight session belongs to the date it ends on, as futures exchanges do.
        opened = b["ts"].date() - timedelta(days=int(overnight and b["ts"].time() < start))
        b["day"] = opened + timedelta(days=int(overnight))
        b["first"] = i == 0 or bars[i - 1]["day"] != b["day"]
        b["from_open"] = b["ts"].timestamp() - datetime.combine(opened, start, tz).timestamp()
        if b["first"]:
            complete = b["from_open"] < interval.total_seconds()
        else:
            step = (b["ts"].timestamp() - bars[i - 1]["ts"].timestamp()) / interval.total_seconds()
            missing += max(0, round(step) - 1)
        b["complete"] = complete
    if missing:
        warnings.append(f"{missing} candles are missing inside sessions")
    return bars, interval, warnings


# ---------- indicators (None until warmed up) ----------

def smooth(values, period, alpha):
    out = [None] * len(values)
    if len(values) < period:
        return out
    level = sum(values[:period]) / period
    out[period - 1] = level
    for i in range(period, len(values)):
        level += alpha * (values[i] - level)
        out[i] = level
    return out


def ema(values, period):
    return smooth(values, period, 2 / (period + 1))


def rsi(closes, period=14):
    moves = [b - a for a, b in zip(closes, closes[1:])]
    up = smooth([max(m, 0) for m in moves], period, 1 / period)
    down = smooth([max(-m, 0) for m in moves], period, 1 / period)
    out = [None]
    for u, d in zip(up, down):
        out.append(None if u is None else 50.0 if u + d == 0 else 100 * u / (u + d))
    return out


def atr(bars, period=14):
    ranges = []
    for i, b in enumerate(bars):
        hi, lo = b["high"], b["low"]
        if not b["first"]:  # an overnight gap is not intraday volatility
            hi, lo = max(hi, bars[i - 1]["close"]), min(lo, bars[i - 1]["close"])
        ranges.append(hi - lo)
    return smooth(ranges, period, 1 / period)


def vwap(bars):
    out, pv, vol = [], 0.0, 0.0
    for b in bars:
        if b["first"]:
            pv = vol = 0.0
        pv += (b["high"] + b["low"] + b["close"]) / 3 * b["volume"]
        vol += b["volume"]
        out.append(pv / vol if vol else None)
    return out


# ---------- analyze ----------

def rounded(x):
    return None if x is None else float(f"{x:.8g}")


def analyze(bars, interval, warnings, now, opening_minutes=30):
    closes = [b["close"] for b in bars]
    last = bars[-1]
    fast, slow = ema(closes, 9), ema(closes, 21)
    vw, vol = vwap(bars)[-1], atr(bars)[-1]
    warnings = list(warnings)

    votes = {}
    if vw is not None:
        votes["close_vs_vwap"] = (closes[-1] > vw) - (closes[-1] < vw)
    if slow[-1] is not None:
        votes["ema9_vs_ema21"] = (fast[-1] > slow[-1]) - (fast[-1] < slow[-1])
    if len(slow) > 5 and slow[-6] is not None:
        votes["ema21_slope_5_bars"] = (slow[-1] > slow[-6]) - (slow[-1] < slow[-6])
    if len(votes) < 3:
        bias = "insufficient data"
    else:
        bias = {3: "up", -3: "down"}.get(sum(votes.values()), "mixed")

    today = [b for b in bars if b["day"] == last["day"]]
    previous = [b for b in bars if b["day"] < last["day"]]
    prior = [b for b in previous if b["day"] == previous[-1]["day"]] if previous else []
    if prior and not prior[0]["complete"]:
        prior = []
        warnings.append("Prior session is only partly covered, so its high/low are omitted")
    opening = [b for b in today if b["from_open"] < opening_minutes * 60]
    end_from_open = last["from_open"] + interval.total_seconds()
    opening_ok = last["complete"] and end_from_open >= opening_minutes * 60 and opening
    if not last["complete"]:
        warnings.append("Data starts mid-session: VWAP and session high/low cover only the "
                        "candles supplied, and the opening range is unknown")
    if len(bars) < 50:
        warnings.append("Fewer than 50 candles: EMA, RSI and ATR are still settling")
    age = (now - last["ts"].astimezone(timezone.utc) - interval).total_seconds() / 60
    if age > 2 * interval.total_seconds() / 60:
        warnings.append(f"Stale: last candle closed {age:.0f} minutes ago")

    base = [b["volume"] for b in bars[-21:-1]]
    average = sum(base) / len(base) if base else 0
    return {
        "last_closed_bar": last["ts"].isoformat(),
        "minutes_since_close": round(age, 1),
        "interval_minutes": interval.total_seconds() / 60,
        "bars": len(bars),
        "close": closes[-1],
        "bias": bias,
        "bias_votes": votes,
        "ema9": rounded(fast[-1]), "ema21": rounded(slow[-1]), "rsi14": rounded(rsi(closes)[-1]),
        "atr14": rounded(vol), "atr_pct": rounded(vol / closes[-1] * 100) if vol else None,
        "relative_volume_20": rounded(last["volume"] / average) if average else None,
        "levels": {
            "vwap": rounded(vw),
            "session_high": max(b["high"] for b in today),
            "session_low": min(b["low"] for b in today),
            "opening_range_high": max(b["high"] for b in opening) if opening_ok else None,
            "opening_range_low": min(b["low"] for b in opening) if opening_ok else None,
            "prior_session_high": max(b["high"] for b in prior) if prior else None,
            "prior_session_low": min(b["low"] for b in prior) if prior else None,
        },
        "warnings": warnings,
    }


# ---------- size ----------

def floor_step(quantity, step):
    q, s = Decimal(repr(quantity)), Decimal(str(step))
    return float((q / s).to_integral_value(ROUND_FLOOR) * s)


def position_size(equity, risk_pct, entry, stop, target=None, fee_bps=0.0, slip_bps=0.0,
                  max_leverage=1.0, qty_step=1.0, multiplier=1.0, used_notional=0.0):
    """Size so that a stop-out, after costs, loses at most risk_pct of equity."""
    for name, v in (("equity", equity), ("risk-pct", risk_pct), ("entry", entry), ("stop", stop),
                    ("max-leverage", max_leverage), ("qty-step", qty_step), ("multiplier", multiplier)):
        if not (math.isfinite(v) and v > 0):
            raise TraderError(f"{name} must be a positive number")
    if risk_pct > 100 or not (0 <= fee_bps < 10000 and 0 <= slip_bps < 10000):
        raise TraderError("risk-pct must be at most 100; costs must be 0 to 10000 bps")
    if entry == stop:
        raise TraderError("entry and stop are the same price")
    side = 1 if entry > stop else -1
    if target is not None and (not math.isfinite(target) or target <= 0 or (target - entry) * side <= 0):
        raise TraderError(f"For a {'long' if side > 0 else 'short'}, the target is on the wrong side of entry")
    fee, slip = fee_bps / 1e4, slip_bps / 1e4
    # Slippage on entry and on the stop; a target is a limit order, so only entry slips.
    loss = (abs(entry - stop) + (entry + stop) * (fee + slip)) * multiplier
    by_risk = equity * risk_pct / 100 / loss
    room = max(0.0, equity * max_leverage - used_notional)
    by_notional = room / (entry * multiplier)
    qty = floor_step(min(by_risk, by_notional), qty_step)
    out = {
        "side": "long" if side > 0 else "short", "quantity": qty,
        "limited_by": "risk" if by_risk <= by_notional else "max leverage",
        "notional": rounded(qty * entry * multiplier),
        "loss_at_stop": rounded(qty * loss),
        "loss_at_stop_pct": rounded(qty * loss / equity * 100),
        "costs_share_of_loss_pct": rounded((1 - abs(entry - stop) * multiplier / loss) * 100),
        "warnings": [],
    }
    if target is not None:
        gain = (abs(target - entry) - entry * (fee + slip) - target * fee) * multiplier
        out["profit_at_target"] = rounded(qty * gain)
        out["net_reward_to_risk"] = rounded(gain / loss)
        out["breakeven_win_rate_pct"] = rounded(100 * loss / (gain + loss)) if gain > 0 else None
        if gain <= 0:
            out["warnings"].append("Costs exceed the profit at target: this trade cannot make money")
        elif gain < loss:
            out["warnings"].append("After costs the reward is smaller than the risk")
    if qty == 0:
        out["warnings"].append("Quantity rounds to zero: too small for this account and stop")
    if risk_pct > 1:
        out["warnings"].append("Risking over 1% per trade: ordinary losing streaks become deep drawdowns")
    if fee_bps == 0 and slip_bps == 0:
        out["warnings"].append("Costs are set to zero, so results are optimistic")
    return out


# ---------- backtest ----------

def make_signals(bars, strategy, opening_minutes):
    """+1/-1 decided at each bar's close, using only that bar and earlier ones."""
    n, sig = len(bars), [0] * len(bars)
    closes = [b["close"] for b in bars]
    if strategy == "ema-cross":
        fast, slow = ema(closes, 9), ema(closes, 21)
        for i in range(1, n):
            if slow[i - 1] is not None:
                now, before = fast[i] > slow[i], fast[i - 1] > slow[i - 1]
                sig[i] = 0 if now == before else 1 if now else -1
    elif strategy == "vwap-reversion":
        vw, vol, strength = vwap(bars), atr(bars), rsi(closes)
        for i in range(n):
            if None in (vw[i], vol[i], strength[i]) or not bars[i]["complete"]:
                continue
            stretch = (closes[i] - vw[i]) / vol[i] if vol[i] else 0
            sig[i] = 1 if stretch < -2 and strength[i] < 30 else -1 if stretch > 2 and strength[i] > 70 else 0
    elif strategy == "orb":
        hi = lo = None
        done = False
        for i, b in enumerate(bars):
            if b["first"]:
                hi, lo, done = -math.inf, math.inf, False
            if b["from_open"] < opening_minutes * 60:
                hi, lo = max(hi, b["high"]), min(lo, b["low"])
            elif b["complete"] and not done and hi > lo:
                sig[i] = 1 if b["close"] > hi else -1 if b["close"] < lo else 0
                done = sig[i] != 0
    return sig


def exit_on_bar(side, stop, target, bar):
    """(price, reason) or None. If a bar touches both, assume the stop came first."""
    if (bar["open"] - stop) * side <= 0:
        return bar["open"], "stop (gapped)"
    if target is not None and (bar["open"] - target) * side >= 0:
        return target, "target"
    if (bar["low"] if side > 0 else bar["high"]) * side <= stop * side:
        return stop, "stop"
    if target is not None and (bar["high"] if side > 0 else bar["low"]) * side >= target * side:
        return target, "target"
    return None


def trade_stats(trades):
    if not trades:
        return {"trades": 0}
    pnl = [t["pnl"] for t in trades]
    r = [t["r"] for t in trades]
    mean = sum(r) / len(r)
    losses = -sum(p for p in pnl if p < 0)
    out = {
        "trades": len(trades), "win_rate_pct": round(100 * sum(p > 0 for p in pnl) / len(pnl), 1),
        "average_r": round(mean, 3), "net_pnl": round(sum(pnl), 2),
        "profit_factor": round(sum(p for p in pnl if p > 0) / losses, 2) if losses else None,
    }
    if len(r) > 1:
        error = math.sqrt(sum((x - mean) ** 2 for x in r) / (len(r) - 1) / len(r))
        out["average_r_95pct_range"] = [round(mean - 1.96 * error, 3), round(mean + 1.96 * error, 3)]
    return out


def backtest(bars, warnings, strategy, equity, risk_pct, fee_bps, slip_bps, stop_atr=1.5,
             target_r=2.0, max_leverage=1.0, qty_step=1.0, multiplier=1.0, opening_minutes=30,
             long_only=False):
    if stop_atr <= 0 or target_r <= 0:
        raise TraderError("stop-atr and target-r must be positive")
    sig, vol = make_signals(bars, strategy, opening_minutes), atr(bars)
    fee, slip = fee_bps / 1e4, slip_bps / 1e4
    cash = peak = equity
    drawdown, costs, skipped = 0.0, 0.0, 0
    trades, pos = [], None
    for i, bar in enumerate(bars):
        last_of_day = i == len(bars) - 1 or bars[i + 1]["first"]
        if pos is None and i and not bar["first"] and not last_of_day and sig[i - 1] and vol[i - 1]:
            side = sig[i - 1]
            entry = bar["open"]
            stop = entry - side * stop_atr * vol[i - 1]
            target = entry + side * target_r * stop_atr * vol[i - 1]
            if not (long_only and side < 0) and stop > 0 and target > 0 and cash > 0:
                size = position_size(cash, risk_pct, entry, stop, None, fee_bps, slip_bps,
                                     max_leverage, qty_step, multiplier)
                if size["quantity"]:
                    pos = dict(side=side, entry=entry, stop=stop, target=target,
                               qty=size["quantity"], risk=size["loss_at_stop"], ts=bar["ts"])
                else:
                    skipped += 1
        if pos is None:
            continue
        hit = exit_on_bar(pos["side"], pos["stop"], pos["target"], bar)
        if hit is None and last_of_day:
            hit = bar["close"], "session end"
        units = pos["qty"] * multiplier
        if hit:
            price, reason = hit
            cost = units * (pos["entry"] * (fee + slip) + price * (fee + (0 if reason == "target" else slip)))
            pnl = (price - pos["entry"]) * pos["side"] * units - cost
            cash += pnl
            costs += cost
            trades.append({"entry_time": pos["ts"].isoformat(), "exit_time": bar["ts"].isoformat(),
                           "side": "long" if pos["side"] > 0 else "short", "quantity": pos["qty"],
                           "entry": rounded(pos["entry"]), "exit": rounded(price), "reason": reason,
                           "pnl": round(pnl, 4), "r": round(pnl / pos["risk"], 4)})
            pos = None
            marked = cash
        else:
            marked = cash + (bar["close"] - pos["entry"]) * pos["side"] * units
        peak = max(peak, marked)
        drawdown = max(drawdown, (peak - marked) / peak)

    middle = bars[len(bars) // 2]["ts"]
    halves = [[t for t in trades if (datetime.fromisoformat(t["entry_time"]) < middle) == first]
              for first in (True, False)]
    stats = trade_stats(trades)
    warnings = list(warnings)
    if len(trades) < 100:
        warnings.append(f"Only {len(trades)} trades: too few to tell skill from luck")
    if len({b["day"] for b in bars}) < 60:
        warnings.append("Under 60 sessions: likely covers only one kind of market")
    if stats.get("average_r_95pct_range", [0])[0] <= 0:
        warnings.append("No demonstrated edge: average R is not reliably above zero")
    if fee_bps == 0 and slip_bps == 0:
        warnings.append("Costs are set to zero, so results are optimistic")
    if skipped:
        warnings.append(f"Skipped {skipped} signals because the size rounded to zero")
    return {
        "strategy": strategy, "from": bars[0]["ts"].isoformat(), "to": bars[-1]["ts"].isoformat(),
        "bars": len(bars), "sessions": len({b["day"] for b in bars}),
        "settings": {"risk_pct": risk_pct, "fee_bps": fee_bps, "slippage_bps": slip_bps,
                     "stop_atr": stop_atr, "target_r": target_r, "max_leverage": max_leverage},
        "start_equity": equity, "end_equity": round(cash, 2),
        "return_pct": round((cash / equity - 1) * 100, 3),
        "buy_and_hold_pct": round((bars[-1]["close"] / bars[0]["open"] - 1) * 100, 3),
        "max_drawdown_pct": round(drawdown * 100, 3), "total_costs": round(costs, 2),
        "overall": stats, "first_half": trade_stats(halves[0]), "second_half": trade_stats(halves[1]),
        "warnings": warnings, "trade_list": trades,
    }


# ---------- paper ----------

def read_journal(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        raise TraderError(f"No paper journal at {path}; run 'paper init' first") from None


def write_journal(path, journal):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as f:
        json.dump(journal, f, indent=2)
        f.write("\n")
    os.replace(temporary, path)


def paper_equity(j):
    return j["settings"]["start_equity"] + sum(t["pnl"] for t in j["closed"])


def paper_open(j, symbol, entry, stop, target, reason, when, qty_step=1.0, multiplier=1.0, risk_pct=None):
    s = j["settings"]
    equity = paper_equity(j)
    if len(j["open"]) >= s["max_positions"]:
        raise TraderError(f"Refused: already at the limit of {s['max_positions']} open positions")
    if any(p["symbol"] == symbol for p in j["open"]):
        raise TraderError(f"Refused: {symbol} is already open; adding to a position is not supported")
    used = sum(p["quantity"] * p["entry"] * p["multiplier"] for p in j["open"])
    size = position_size(equity, risk_pct or s["risk_pct"], entry, stop, target, s["fee_bps"],
                         s["slippage_bps"], s["max_leverage"], qty_step, multiplier, used)
    if not size["quantity"]:
        raise TraderError("Refused: quantity rounds to zero (risk budget or remaining leverage too small)")
    tz = ZoneInfo(s["tz"])
    day = when.astimezone(tz).date()
    today = sum(t["pnl"] for t in j["closed"]
                if datetime.fromisoformat(t["exit_time"]).astimezone(tz).date() == day)
    worst = -today + sum(p["risk"] for p in j["open"]) + size["loss_at_stop"]
    limit = (equity - today) * s["daily_loss_pct"] / 100
    if worst > limit:
        raise TraderError(f"Refused: if every open stop is hit, today's loss would be {worst:.2f}, "
                          f"over the daily limit of {limit:.2f}")
    j["last_id"] += 1
    position = {"id": j["last_id"], "symbol": symbol, "side": size["side"], "quantity": size["quantity"],
                "multiplier": multiplier, "entry": entry, "stop": stop, "target": target,
                "risk": size["loss_at_stop"], "entry_time": when.isoformat(),
                "checked_to": when.isoformat(), "reason": reason}
    j["open"].append(position)
    return {"opened": position, "sizing": size}


def paper_close(j, position, price, reason, when):
    s = j["settings"]
    fee, slip = s["fee_bps"] / 1e4, s["slippage_bps"] / 1e4
    side = 1 if position["side"] == "long" else -1
    units = position["quantity"] * position["multiplier"]
    cost = units * (position["entry"] * (fee + slip) + price * (fee + (0 if reason == "target" else slip)))
    pnl = (price - position["entry"]) * side * units - cost
    trade = {k: v for k, v in position.items() if k != "checked_to"}
    trade.update(exit=price, exit_time=when.isoformat(), exit_reason=reason, costs=round(cost, 4),
                 pnl=round(pnl, 4), r=round(pnl / position["risk"], 4))
    j["open"].remove(position)
    j["closed"].append(trade)
    return trade


def paper_mark(j, symbol, bars, interval):
    """Replay closed candles against the open position's stop and target."""
    position = next((p for p in j["open"] if p["symbol"] == symbol), None)
    if position is None:
        raise TraderError(f"No open paper position in {symbol}")
    side = 1 if position["side"] == "long" else -1
    since = datetime.fromisoformat(position["checked_to"])
    warnings = []
    if bars[0]["ts"] > since:
        warnings.append(f"Candles start at {bars[0]['ts'].isoformat()} but the position was last checked at "
                        f"{since.isoformat()}; a stop or target hit in between would be missed")
    for bar in bars:
        # Add elapsed time in UTC so a daylight-saving change cannot shift it.
        end = (bar["ts"].astimezone(timezone.utc) + interval).astimezone(bar["ts"].tzinfo)
        if end <= since:
            continue
        hit = exit_on_bar(side, position["stop"], position["target"], bar)
        if bar["ts"] < since:  # contains the entry: part of its range happened before we were in
            if hit:
                warnings.append(f"The {bar['ts'].isoformat()} candle contains the entry and touched the "
                                f"{hit[1]}; check finer candles to see whether that came after entry")
        elif hit:
            return {"closed": paper_close(j, position, hit[0], hit[1], end), "warnings": warnings}
        position["checked_to"] = end.isoformat()
    last = bars[-1]["close"]
    gross = (last - position["entry"]) * side * position["quantity"] * position["multiplier"]
    return {"still_open": position, "last_close": last, "unrealized_before_costs": rounded(gross),
            "warnings": warnings}


def paper_report(j):
    equity = paper_equity(j)
    curve = peak = j["settings"]["start_equity"]
    drawdown = 0.0
    for t in j["closed"]:
        curve += t["pnl"]
        peak = max(peak, curve)
        drawdown = max(drawdown, (peak - curve) / peak)
    warnings = []
    if len(j["closed"]) < 100:
        warnings.append(f"Only {len(j['closed'])} closed trades: too few to tell skill from luck")
    return {"settings": j["settings"], "realized_equity": round(equity, 2),
            "return_pct": round((equity / j["settings"]["start_equity"] - 1) * 100, 3),
            "max_drawdown_pct": round(drawdown * 100, 3),
            "open_risk": round(sum(p["risk"] for p in j["open"]), 2),
            "overall": trade_stats(j["closed"]), "open": j["open"], "recent": j["closed"][-10:],
            "warnings": warnings}


# ---------- command line ----------

def build_parser():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = p.add_subparsers(dest="command", required=True)

    def data_options(c):
        c.add_argument("file", help="CSV or JSON candles")
        c.add_argument("--tz", default="UTC", help="session time zone, also used for timestamps without one")
        c.add_argument("--session", help="regular hours in --tz, e.g. 09:30-16:00 or 18:00-17:00 (default: whole day)")

    def cost_options(c):
        c.add_argument("--fee-bps", type=float, required=True, help="fee per side; 1 bp = 0.01%%")
        c.add_argument("--slippage-bps", type=float, required=True, help="slippage per market fill")
        c.add_argument("--max-leverage", type=float, default=1.0, help="cap on position value / equity")

    def unit_options(c):
        c.add_argument("--qty-step", type=float, default=1.0, help="smallest quantity increment")
        c.add_argument("--multiplier", type=float, default=1.0, help="futures: money per 1.0 of price")

    a = commands.add_parser("analyze", help="indicators and levels")
    data_options(a)
    a.add_argument("--opening-minutes", type=int, default=30)

    s = commands.add_parser("size", help="position size from risk")
    s.add_argument("--equity", type=float, required=True)
    s.add_argument("--entry", type=float, required=True)
    s.add_argument("--stop", type=float, required=True)
    s.add_argument("--target", type=float)
    s.add_argument("--risk-pct", type=float, default=0.5)
    cost_options(s)
    unit_options(s)

    b = commands.add_parser("backtest", help="test a rule on past candles")
    data_options(b)
    b.add_argument("--strategy", choices=("orb", "ema-cross", "vwap-reversion"), required=True)
    b.add_argument("--equity", type=float, default=10000)
    b.add_argument("--risk-pct", type=float, default=0.5)
    b.add_argument("--stop-atr", type=float, default=1.5)
    b.add_argument("--target-r", type=float, default=2.0)
    b.add_argument("--opening-minutes", type=int, default=30)
    b.add_argument("--long-only", action="store_true")
    b.add_argument("--trades", action="store_true", help="include every trade in the output")
    cost_options(b)
    unit_options(b)

    paper = commands.add_parser("paper", help="simulated trades in a local file")
    actions = paper.add_subparsers(dest="action", required=True)

    def action(name, text):
        c = actions.add_parser(name, help=text)
        c.add_argument("--journal", default="trading/paper.json")
        return c

    c = action("init", "start a paper account")
    c.add_argument("--equity", type=float, required=True)
    c.add_argument("--risk-pct", type=float, default=0.5)
    c.add_argument("--daily-loss-pct", type=float, default=2.0)
    c.add_argument("--max-positions", type=int, default=3)
    c.add_argument("--tz", default="UTC", help="time zone that defines a trading day")
    cost_options(c)
    c = action("open", "open a simulated position")
    c.add_argument("--symbol", required=True)
    c.add_argument("--entry", type=float, required=True, help="current ask for a long, bid for a short")
    c.add_argument("--stop", type=float, required=True)
    c.add_argument("--target", type=float)
    c.add_argument("--risk-pct", type=float)
    c.add_argument("--reason", required=True)
    unit_options(c)
    c = action("mark", "replay candles against stop and target")
    c.add_argument("--symbol", required=True)
    data_options(c)
    c = action("close", "close at the current price")
    c.add_argument("--symbol", required=True)
    c.add_argument("--price", type=float, required=True)
    c.add_argument("--reason", required=True)
    action("report", "results so far")
    return p


def run(args):
    now = datetime.now(timezone.utc)
    try:
        zone = ZoneInfo(getattr(args, "tz", "UTC"))
    except (KeyError, ValueError):
        raise TraderError(f"Unknown time zone: {args.tz}") from None
    if hasattr(args, "file"):
        bars, interval, warnings = load_bars(args.file, zone, parse_session(args.session), now)

    if args.command == "analyze":
        return analyze(bars, interval, warnings, now, args.opening_minutes)
    if args.command == "size":
        return position_size(args.equity, args.risk_pct, args.entry, args.stop, args.target, args.fee_bps,
                             args.slippage_bps, args.max_leverage, args.qty_step, args.multiplier)
    if args.command == "backtest":
        out = backtest(bars, warnings, args.strategy, args.equity, args.risk_pct, args.fee_bps,
                       args.slippage_bps, args.stop_atr, args.target_r, args.max_leverage, args.qty_step,
                       args.multiplier, args.opening_minutes, args.long_only)
        if not args.trades:
            del out["trade_list"]
        return out

    if args.action == "init":
        if os.path.exists(args.journal):
            raise TraderError(f"{args.journal} already exists; choose another --journal to start afresh")
        # Reuse the sizing checks so a bad setting fails now, not at the first trade.
        position_size(args.equity, args.risk_pct, 100, 99, None, args.fee_bps, args.slippage_bps,
                      args.max_leverage)
        if not 0 < args.daily_loss_pct <= 100 or args.max_positions < 1:
            raise TraderError("daily-loss-pct must be 0 to 100 and max-positions at least 1")
        settings = {"start_equity": args.equity, "risk_pct": args.risk_pct,
                    "daily_loss_pct": args.daily_loss_pct, "max_positions": args.max_positions,
                    "max_leverage": args.max_leverage, "fee_bps": args.fee_bps,
                    "slippage_bps": args.slippage_bps, "tz": args.tz}
        journal = {"settings": settings, "last_id": 0, "open": [], "closed": []}
        out = {"created": args.journal, "settings": settings}
    else:
        journal = read_journal(args.journal)
        if args.action == "report":
            return paper_report(journal)
        if args.action == "open":
            out = paper_open(journal, args.symbol, args.entry, args.stop, args.target, args.reason, now,
                             args.qty_step, args.multiplier, args.risk_pct)
        elif args.action == "mark":
            out = paper_mark(journal, args.symbol, bars, interval)
            out["warnings"] = warnings + out["warnings"]
        else:
            position = next((p for p in journal["open"] if p["symbol"] == args.symbol), None)
            if position is None:
                raise TraderError(f"No open paper position in {args.symbol}")
            if not (math.isfinite(args.price) and args.price > 0):
                raise TraderError("price must be a positive number")
            # Prefix keeps a free-text reason from being read as a no-slippage target fill.
            out = {"closed": paper_close(journal, position, args.price, "manual: " + args.reason, now)}
    write_journal(args.journal, journal)
    return out


def main():
    try:
        print(json.dumps(run(build_parser().parse_args()), indent=2))
    except (TraderError, OSError, json.JSONDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
