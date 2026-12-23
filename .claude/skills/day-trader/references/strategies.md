# Setups

These are common starting points, not proven edges. The backtester uses the exact rules under "Tested";
the rest is judgement that the backtest does not cover. In every test the stop is 1.5 ATR(14) from the
fill, the target is 2x that distance, and positions close by session end.

## Opening range breakout (`orb`)
- **Fits:** a liquid instrument with a clear open, high relative volume, bias in the breakout direction.
- **Tested:** the first close outside the high/low of the first 30 minutes. One trade per session.
- **Avoid:** a range already large compared with a normal day; a breakout straight into a prior high or low.
- **Weak for crypto:** 00:00 UTC is not a true market open.

## EMA cross (`ema-cross`)
- **Fits:** trending sessions, with price on the same side of VWAP as the trade.
- **Tested:** the 9 EMA crossing the 21 EMA at a close, either direction, with no trend filter.
- **Avoid:** flat, overlapping averages. Repeated small losses and costs are the main way it fails.

## VWAP reversion (`vwap-reversion`)
- **Fits:** range-bound sessions with no news.
- **Tested:** a close over 2 ATR from VWAP with RSI(14) under 30 (long) or over 70 (short).
- **Avoid:** strong trends, where price stays stretched. A natural manual target is VWAP itself, which
  differs from the tested 2x target.

## Reading the numbers
- **Bias** is "up" or "down" only if price vs VWAP, 9 vs 21 EMA, and the 21 EMA slope all agree.
- **Relative volume** compares the last candle with the previous 20. It is normally high near the open
  and close, so it is not proof of unusual interest at those times.
- **R** is profit divided by the planned loss. -1R is a normal stop-out.
