# Gold

Ask which product the user trades: the size of one unit changes everything below. Contract terms and
margin change, so confirm them with the user's broker before relying on them.

| Product | One unit | `--multiplier` | `--qty-step` | $1 move in gold |
|---|---|---|---|---|
| GC futures | 100 oz | 100 | 1 | $100 |
| MGC micro futures | 10 oz | 10 | 1 | $10 |
| XAUUSD spot/CFD, standard lot | usually 100 oz | 100 | 0.01 | $100 per lot, $1 per 0.01 |
| GLD ETF | 1 share | 1 | 1 | under $0.10 a share; quote GLD itself, not gold |

GC and MGC move in $0.10 ticks: $10 and $1 per contract.

## Sizing
- One MGC contract is worth 10x the gold price, usually more than a small account, so the default 1x
  leverage cap gives a size of zero. Raise `--max-leverage` only after telling the user the position's
  full value. The stop still sets the planned loss, but a gap can exceed it.
- If the size is still zero, the stop is too wide for the account. Say so. Do not tighten the stop to
  force a trade; suggest a smaller product.
- Convert costs to basis points: `cost per side / (price x multiplier) x 10000`. For spot, use half the
  spread as slippage. Include any CFD commission.

## Hours (New York time)
- Futures and most spot: Sunday 18:00 to Friday 17:00, with a daily break 17:00-18:00. Use
  `--session 18:00-17:00` for VWAP and session levels.
- For `orb`, 18:00 is a thin open. Use `--session 08:20-16:00` (traditional COMEX open), or
  `09:30-16:00` for GLD.
- London and New York overlap, about 08:00-12:00, is normally the most active period. Holiday weeks are
  thin and have early closes; check the exchange calendar.
- The paper journal's daily loss limit resets at midnight in its `--tz`, not at 18:00.

## What moves it
US CPI, jobs data and other 08:30 releases, Fed decisions (14:00) and speakers, the dollar, real yields,
and geopolitical shocks. Check the calendar before any plan. Spreads widen and stops slip around
releases, so default to no new trade from 15 minutes before to 15 minutes after a major one.

## Data
- Best: a CSV of GC, MGC or XAUUSD candles from the user's broker or charting tool.
- API Ninjas gold history (through Composio) has COMEX candles but needs the user's own premium account.
- Crypto.com lists tokenized gold (`PAXGUSD-PERP`, `XAUTUSD-PERP`). Good for an approximate price only:
  many candles have no trades, and it can differ from COMEX or spot. Do not take signals, stops or
  backtests from it.
- Spot has no central exchange. Its volume is the broker's own tick count, so treat VWAP and relative
  volume as approximate. GC volume is real.
- Futures and spot prices differ. Never mix one's levels with the other's entry.
