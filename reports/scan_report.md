# BuyZone scan — 2026-12-18

Data: yfinance (listings: yahoo) · universe 3,690 listings · 60 priced $1–$10 · 53 passed the filters · shortlist 9

**Market:** Small caps (IWM) are below their 50-day and below their 200-day average; 22% of scanned stocks are above their 50-day. Risk-off: new buy alerts are paused until conditions improve.

## Method

Each stock's last year of daily data is scored against every other eligible $1-$10 stock: momentum (12-1 and 6-1 month returns, market-adjusted momentum, closeness to the 52-week high), trend quality (R², Clenow slope, consistency of up days, moving-average alignment), risk-adjusted return (Sharpe, max drawdown, ulcer index), risk (volatility, lottery-like spikes, gap frequency) and liquidity/accumulation. Those percentile ranks are 75% of the score; business quality (margins, growth, cash runway, dilution, short interest, institutional ownership) is 25%. The top 10 are then diversified (max 3 per sector, 2 per industry, no two stocks >0.75 correlated).

## Top 10

| # | Ticker | Score | Tech | Fund | 1y | Status | Buy zone | Stop | Signal |
|---|---|---|---|---|---|---|---|---|---|
| 1 | HAFN | 73 | 79 | 55 | +71.6% | waiting | 7.98–8.29 | 7.23 | 24 |
| 2 | BHC | 70 | 73 | 64 | +25.2% | in_zone | 8.36–8.65 | 8.05 | 66 |
| 3 | AQN | 67 | 72 | 52 | -2.3% | waiting | 5.46–5.57 | 5.35 | 62 |
| 4 | YMM | 65 | 62 | 74 | -13.9% | waiting | 8.70–9.03 | 8.23 | 61 |
| 5 | BTG | 65 | 64 | 70 | +8.6% | waiting | 4.63–4.78 | 4.45 | 29 |
| 6 | COTY | 60 | 71 | 30 | +10.1% | waiting | 2.93–3.11 | 2.64 | 66 |
| 7 | WIT | 52 | 49 | 62 | -25.5% | waiting | 1.99–2.04 | 1.94 | 72 |
| 8 | SNAP | 45 | 46 | 42 | -25.9% | waiting | 5.27–5.48 | 5.04 | 58 |

## Shortlist (top 30 by final score)

| Rank | Ticker | Score | Tech | Fund | Mom | Trend | RiskAdj | Risk | Liq | Excluded / skipped |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | HAFN | 73.3 | 79.3 | 55 | 92 | 96 | 91 | 57 | 37 | ✅ pick |
| 2 | BHC | 70.4 | 72.6 | 64 | 92 | 88 | 56 | 46 | 61 | ✅ pick |
| 3 | AQN | 66.8 | 71.6 | 52 | 69 | 64 | 77 | 96 | 56 | ✅ pick |
| 4 | YMM | 65.4 | 62.5 | 74 | 58 | 71 | 55 | 59 | 74 | ✅ pick |
| 5 | BTG | 65.0 | 63.5 | 70 | 73 | 79 | 58 | 22 | 73 | ✅ pick |
| 6 | AMC | 64.9 | 70.2 | 49 | 93 | 86 | 62 | 18 | 68 | share count +74% in a year (serial dilution) |
| 7 | COTY | 60.5 | 70.8 | 30 | 90 | 90 | 53 | 44 | 58 | ✅ pick |
| 8 | WIT | 52.0 | 48.8 | 62 | 45 | 57 | 33 | 59 | 56 | ✅ pick |
| 9 | SNAP | 45.4 | 46.4 | 42 | 50 | 67 | 26 | 22 | 64 | ✅ pick |

## Exclusions

- illiquid: 4
- price pinned: 2
- less than 1 year of trading history: 1

## Walk-forward validation

Monthly walk-forward: at each month-end the ranking was rebuilt from data up to that day only (point-in-time $1-$10 price, liquidity and history filters), the top 10 picked with the live diversification rules, then held 21 sessions and compared with every other eligible stock and IWM.

**Verdict:** Ranking trailed the sub-$10 field by -0.1%/month (6/12 months) - treat picks with caution; following the bot's entry alerts lagged buying right away by 0.9% per pick-month (filled 90% of the time at 1.3% above the next-day open, mostly breakouts); signal trades +0.03R each vs +0.07R for random timing (p=0.65).

| Month-end | Eligible | Picks fwd | All eligible | IWM | Rank IC |
|---|---|---|---|---|---|
| 2025-11-28 | 37 | +0.3% | -0.7% | +0.0% | 0.049 |
| 2025-12-31 | 34 | +12.8% | +14.0% | +6.5% | 0.444 |
| 2026-01-30 | 35 | +2.5% | -1.7% | -0.2% | 0.188 |
| 2026-02-27 | 35 | -9.2% | -9.2% | -8.2% | 0.255 |
| 2026-03-31 | 39 | +10.7% | +11.6% | +12.1% | -0.087 |
| 2026-04-30 | 38 | -5.1% | +0.8% | +4.0% | -0.438 |
| 2026-05-29 | 36 | -2.4% | -2.8% | +3.7% | 0.06 |
| 2026-06-30 | 45 | +10.7% | +4.3% | -2.6% | -0.037 |
| 2026-07-31 | 46 | -1.0% | +3.6% | +0.9% | -0.268 |
| 2026-08-31 | 36 | +1.3% | -3.0% | -5.2% | 0.587 |
| 2026-09-30 | 45 | +0.4% | +2.1% | +2.2% | -0.087 |
| 2026-10-30 | 48 | -4.3% | -1.6% | -1.4% | 0.277 |

Average per month: picks +1.4%, all eligible +1.5%, IWM +1.0%; excess t-stat -0.05; top decile +1.0% vs bottom decile +5.1%.

**Entry timing:** Each month's picks: buy at the next open vs. wait for the bot's first buy-zone or breakout fill (cash if none); both sold after 21 sessions. Buy right away +1.2% vs follow the alerts +0.3% per pick-month; alerts filled 90.0% of the time.

**Signal trades (out-of-sample):** 160 trades, win rate +36.2%, avg +0.03R, profit factor 1.0452079495522368; random timing (same stocks, windows, trade count, stop/target distances and exits, one position at a time) averaged +0.07R (p=0.6478405315614618; random trials averaged 159.39 of 160 trades, the rest didn't fit before their window or the data ended).

### Caveats

- Survivorship: free data has no delisted stocks, which flatters the 'all eligible stocks' average (and could flatter the picks).
- Fundamentals aren't available point-in-time, so the test covers the price/volume ranking (75% of the live score) and the entry signals, not the 25% business-quality overlay.
- Monthly re-ranking here vs. weekly live; returns are before costs except the signal trades, which pay 0.15% slippage per side.
- One year is a short sample: a t-stat below ~2 means 'promising, not proven'.

*Not financial advice. Paper-trade first.*
