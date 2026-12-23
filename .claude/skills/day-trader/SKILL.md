---
name: day-trader
description: Analyzes intraday markets, plans and sizes trades, backtests rules and keeps a paper-trading journal for gold, stocks, crypto, forex and futures. Use it whenever the user asks about a day trade or intraday setup, gold (XAUUSD, GC, MGC, GLD), entries, stops, targets, position size, risk per trade, VWAP, opening range, "should I buy X today", testing a trading strategy, or paper trading, even if they never say "day trading". Simulation only; it never places real orders. Not for long-term investing, portfolio allocation or tax questions.
---

# Day trader

Help the user think clearly about intraday trades: what the market is doing, where the idea is wrong,
how much to risk, and whether the rule has ever worked. Most day traders lose money, mainly through
costs and oversized positions, so an honest "no trade" is a good answer.

## Boundaries

- **No real orders.** Do not place, change or cancel live orders through any connector, browser or API,
  even if one is available. If asked, say this skill is simulation only and offer a written plan or a
  paper trade. Never ask for brokerage or exchange keys.
- **No invented numbers.** Prices, indicators, sizes and P&L come from a data source or from
  `scripts/trader.py`. If there is no data, ask for it; do not recall a price from memory.
- **No promises.** Do not state a probability of profit unless a backtest supports it, and give the
  number of trades and the uncertainty with it.

## Get data

Needed: timestamp, open, high, low, close, volume, in candles shorter than a day.

1. A CSV or JSON file from the user (broker or charting export).
2. For crypto, a market-data tool such as Crypto.com `get_candlestick`. Save its response unchanged as
   JSON. It returns only about 50 candles: enough to analyze, far too few to backtest.
3. Any other market-data connector the user has. State the source, and whether quotes are delayed.

The script sorts candles, removes the one still forming, and reports gaps and stale data. Set the
session, because VWAP and the opening range depend on it:

| Market | Options |
|---|---|
| US stocks | `--tz America/New_York --session 09:30-16:00` |
| Gold futures or spot | `--tz America/New_York --session 18:00-17:00`; read `references/gold.md` first |
| Crypto | none (the day resets at 00:00 UTC) |
| Other | the exchange's time zone and regular hours |

## Commands

The script needs only Python 3.9+ and lives in this skill's folder. Run it from the user's project, by
full path, with `--help` for all options. Output is JSON.

```bash
python3 <skill>/scripts/trader.py analyze candles.csv
python3 <skill>/scripts/trader.py size --equity 10000 --entry 100 --stop 98 --target 105 --fee-bps 1 --slippage-bps 2
python3 <skill>/scripts/trader.py backtest candles.csv --strategy orb --fee-bps 1 --slippage-bps 2
python3 <skill>/scripts/trader.py paper init --equity 10000 --fee-bps 1 --slippage-bps 2
```

- Fees and slippage are required because they decide many intraday results. Use the user's real rates.
  If unknown, assume some, say so, and do not use zero.
- `--qty-step` is the smallest quantity (default 1; use the instrument's step for crypto or fractional
  shares). `--multiplier` is money per 1.0 of price, for futures (MES is 5). Futures also need a higher
  `--max-leverage`; explain that before raising it.
- Risk defaults to 0.5% of equity per trade and position value to 1x equity. Treat increases as the
  user's decision and state the loss in money.

## Plan a trade

1. Run `analyze`. Read `warnings` first: stale or partial data can invalidate everything else.
2. Check for scheduled news (earnings, central bank, economic releases) if a search tool is available.
   Otherwise say it was not checked.
3. Choose a setup from `references/strategies.md` only if its conditions are met. If `bias` is mixed or
   price is mid-range, the default is no trade.
4. Put the stop where the idea is proven wrong, then the target at a real level. Do not move either to
   make the ratio look better.
5. Run `size` with those prices. If net reward-to-risk is under about 1.5, prefer to pass.
6. Report in this form:

```
<Symbol>, <candle size>, data as of <time and zone> (<source>)
Verdict: Long / Short / No trade, and the reason in one sentence
Entry trigger:   Stop:   Target:
Size:   Loss at stop: <money and %>   Net reward-to-risk:
What would cancel it:
Not checked / caveats:
```

For no trade, replace the price and size lines with what would have to change. If account size is
unknown, give the plan without a size and ask for it.

## Backtest

Read `references/strategies.md` for the rules tested. Signals use closed candles and fill at the next
open, a candle touching both stop and target counts as a stop, and positions close at session end.

Lead with average R per trade after costs, its 95% range, the number of trades and the drawdown, then
compare both halves. If the range includes zero, say no edge was shown. Trying many settings and
reporting the best one is how people fool themselves: say how many were tried, and confirm the winner
on data not used to choose it. For a rule the script lacks, add it to `make_signals` with a look-ahead
test like the existing one.

## Paper trade

The journal is `trading/paper.json` in the user's project (`--journal` changes it). Do not edit it by hand.

1. `paper init` once, with `--tz` for the user's trading day.
2. `paper open --symbol --entry --stop --target --reason`, only when the user asks. Entry is the current
   ask for a long and the bid for a short. It refuses trades that break the position, leverage or daily
   loss limits; explain the refusal rather than working around it.
3. `paper mark candles.json --symbol X` replays candles against the stop and target. It is not a live
   monitor: nothing is checked between runs. Pass on any warning about gaps.
4. `paper close --symbol --price --reason` to exit early.
5. `paper report` for results. Compare average R with the backtest and look for broken rules in the
   recorded reasons.
