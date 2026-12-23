import json
import os
import random
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import trader as t

UTC = ZoneInfo("UTC")
START = datetime(2026, 1, 5, tzinfo=timezone.utc)


def row(i, o, h, l, c, v=10, start=START):
    return {"timestamp": (start + timedelta(minutes=5 * i)).isoformat(),
            "open": o, "high": h, "low": l, "close": c, "volume": v}


def load(rows, now=None, tz=UTC, session=None):
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "x.json")
        with open(path, "w") as f:
            json.dump({"data": rows}, f)
        return t.load_bars(path, tz, session, now)


def walk(n, seed=1):
    rng, price, rows = random.Random(seed), 100.0, []
    for i in range(n):
        close = price * (1 + rng.gauss(0, 0.002))
        rows.append(row(i, price, max(price, close) * 1.0005, min(price, close) * 0.9995, close,
                        rng.randint(1, 100)))
        price = close
    return rows


class Data(unittest.TestCase):
    def test_newest_first_is_sorted_and_forming_bar_dropped(self):
        rows = [row(i, 100, 101, 99, 100 + i / 10) for i in range(5)][::-1]
        bars, interval, warnings = load(rows, START + timedelta(minutes=22))
        self.assertEqual([b["close"] for b in bars], [100, 100.1, 100.2, 100.3])
        self.assertEqual(interval, timedelta(minutes=5))
        self.assertIn("forming", warnings[0])

    def test_bad_candle_and_daily_data_rejected(self):
        with self.assertRaises(t.TraderError):
            load([row(0, 100, 99, 98, 100), row(1, 100, 101, 99, 100)])
        with self.assertRaises(t.TraderError):
            load([row(0, 100, 101, 99, 100), row(288, 100, 101, 99, 100)])

    def test_session_filter_uses_local_time(self):
        rows = [row(i, 100, 101, 99, 100) for i in range(288)]
        bars, _, _ = load(rows, tz=ZoneInfo("America/New_York"), session=t.parse_session("09:30-16:00"))
        self.assertEqual(len(bars), 78)
        self.assertTrue(bars[0]["complete"])
        self.assertEqual(bars[0]["from_open"], 0)


    def test_overnight_session_belongs_to_the_day_it_ends(self):
        # 18:00-17:00 New York is 23:00-22:00 UTC in January
        rows = [row(i, 100, 101, 99, 100) for i in range(288 * 2)]
        bars, _, _ = load(rows, tz=ZoneInfo("America/New_York"), session=t.parse_session("18:00-17:00"))
        firsts = [b for b in bars if b["first"]]
        self.assertEqual([str(b["day"]) for b in firsts], ["2026-01-05", "2026-01-06", "2026-01-07"])
        self.assertEqual([b["complete"] for b in firsts], [False, True, True])
        self.assertEqual(firsts[1]["from_open"], 0)
        self.assertNotIn(17, {b["ts"].hour for b in bars})  # daily maintenance break

    def test_illiquid_data_warns(self):
        _, _, warnings = load([row(i, 100, 100, 100, 100, i % 4) for i in range(40)])
        self.assertIn("10 of 40 candles have no volume", warnings[0])


class Indicators(unittest.TestCase):
    def test_known_values(self):
        self.assertEqual(t.ema([1, 2, 3, 4], 3), [None, None, 2, 3])
        self.assertEqual(t.rsi([1] * 20)[-1], 50)
        self.assertEqual(t.rsi(list(range(1, 21)))[-1], 100)

    def test_vwap_resets_each_day(self):
        bars, _, _ = load([row(286, 10, 10, 10, 10), row(287, 10, 10, 10, 10), row(288, 20, 20, 20, 20),
                           row(289, 30, 30, 30, 30, 30)])
        self.assertEqual(t.vwap(bars), [10, 10, 20, 27.5])


class Sizing(unittest.TestCase):
    def test_loss_at_stop_is_within_budget_including_costs(self):
        s = t.position_size(10000, 0.5, 100, 98, 106, 5, 5, qty_step=0.001)
        self.assertLessEqual(s["loss_at_stop"], 50)
        self.assertAlmostEqual(s["loss_at_stop"], 50, delta=0.01)
        self.assertLess(s["net_reward_to_risk"], 3)

    def test_leverage_cap_short_and_multiplier(self):
        s = t.position_size(10000, 1, 100, 100.1)
        self.assertEqual((s["side"], s["quantity"], s["limited_by"]), ("short", 100, "max leverage"))
        self.assertEqual(t.position_size(50000, 1, 5000, 4990, max_leverage=20, multiplier=5)["quantity"], 10)

    def test_invalid_inputs(self):
        for args in ((10000, 1, 100, 100), (10000, 1, 100, 99, 98), (0, 1, 100, 99),
                     (10000, 1, float("nan"), 99)):
            with self.assertRaises(t.TraderError):
                t.position_size(*args)


class Backtest(unittest.TestCase):
    def test_exit_rules_are_conservative(self):
        bar = {"open": 100, "high": 110, "low": 90, "close": 100}
        self.assertEqual(t.exit_on_bar(1, 95, 105, bar), (95, "stop"))
        self.assertEqual(t.exit_on_bar(-1, 105, 95, bar), (105, "stop"))
        self.assertEqual(t.exit_on_bar(1, 101, 120, bar), (100, "stop (gapped)"))

    def test_signals_do_not_look_ahead(self):
        rows = walk(900)
        bars, _, _ = load(rows)
        for strategy in ("orb", "ema-cross", "vwap-reversion"):
            full = t.make_signals(bars, strategy, 30)
            self.assertTrue(any(full), strategy)
            for cut in range(100, 900, 97):
                part, _, _ = load(rows[:cut])
                self.assertEqual(t.make_signals(part, strategy, 30), full[:cut], strategy)

    def test_accounts_reconcile_and_costs_hurt(self):
        bars, _, w = load(walk(3000))
        for strategy in ("orb", "ema-cross", "vwap-reversion"):
            free = t.backtest(bars, w, strategy, 10000, 0.5, 0, 0, qty_step=0.001)
            paid = t.backtest(bars, w, strategy, 10000, 0.5, 5, 5, qty_step=0.001)
            self.assertAlmostEqual(sum(x["pnl"] for x in paid["trade_list"]),
                                   paid["end_equity"] - 10000, delta=0.02)
            self.assertLess(paid["overall"]["average_r"], free["overall"]["average_r"])
            for x in paid["trade_list"]:
                self.assertEqual(x["entry_time"][:10], x["exit_time"][:10])  # flat overnight
                if x["reason"] == "stop":
                    self.assertAlmostEqual(x["r"], -1, places=3)


class Paper(unittest.TestCase):
    def journal(self, **changes):
        s = dict(start_equity=10000, risk_pct=0.5, daily_loss_pct=2, max_positions=3, max_leverage=1,
                 fee_bps=0, slippage_bps=0, tz="UTC")
        s.update(changes)
        return {"settings": s, "last_id": 0, "open": [], "closed": []}

    def test_mark_ignores_bars_before_entry_then_stops_out(self):
        j = self.journal()
        t.paper_open(j, "X", 100, 95, 110, "test", START + timedelta(minutes=7))
        bars, step, _ = load([row(0, 100, 101, 90, 100), row(1, 100, 101, 99, 100), row(2, 100, 101, 99, 100)])
        self.assertIn("still_open", t.paper_mark(j, "X", bars, step))
        bars, step, _ = load([row(3, 100, 101, 99, 100), row(4, 100, 101, 94, 96)])
        out = t.paper_mark(j, "X", bars, step)
        self.assertEqual((out["closed"]["pnl"], out["closed"]["r"]), (-50, -1))
        self.assertEqual(j["open"], [])

    def test_gap_and_entry_candle_warn(self):
        j = self.journal()
        t.paper_open(j, "X", 100, 95, None, "test", START + timedelta(minutes=2))
        bars, step, _ = load([row(0, 100, 101, 94, 100), row(1, 100, 101, 99, 100)])
        self.assertIn("contains the entry", t.paper_mark(j, "X", bars, step)["warnings"][0])
        bars, step, _ = load([row(9, 100, 101, 99, 100), row(10, 100, 101, 99, 100)])
        self.assertIn("would be missed", t.paper_mark(j, "X", bars, step)["warnings"][0])

    def test_limits_refuse(self):
        j = self.journal(daily_loss_pct=0.8)
        t.paper_open(j, "A", 100, 90, None, "test", START)
        with self.assertRaisesRegex(t.TraderError, "daily limit"):
            t.paper_open(j, "B", 100, 90, None, "test", START)
        with self.assertRaisesRegex(t.TraderError, "already open"):
            t.paper_open(j, "A", 100, 90, None, "test", START)
        t.paper_close(j, j["open"][0], 90, "stop", START)
        with self.assertRaisesRegex(t.TraderError, "daily limit"):
            t.paper_open(j, "B", 100, 90, None, "test", START)
        t.paper_open(j, "B", 100, 90, None, "next day", START + timedelta(days=1))


if __name__ == "__main__":
    unittest.main()
