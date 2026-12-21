# How BuyZone works

Plain-English notes on what the bot does, why, and how much to trust it.
Every rule below is in the code, and every number can be changed in `config.yaml`.

## 1. Picking the top 10 (weekly, Sunday)

**Universe.** All Nasdaq, NYSE and NYSE American common stocks priced **$1–$10** with a
market cap of at least $100M. Warrants, units, preferreds, funds, ETFs and SPACs are removed.
Names catch most of them; the rest are caught from each company's Yahoo profile before picking
(for example a closed-end fund called "… Dividend Trust", or a SPAC listed as "Shell Companies").
Business development companies are lenders that run a business, so they stay.
Sub-$1 stocks are skipped: they face delisting rules and are easy to manipulate.

**Hard filters.** A stock is dropped if it has:

- less than a full year of trading
- under $2M of median daily dollar volume (you could not get in and out cleanly)
- a reverse split in the last year
- a price "pinned" flat (a pending buyout, so there is no upside)
- a one-day spike above 100% in the last 6 months (pump or news risk)

**Score.** Each survivor's **last 252 trading days** are ranked against every other survivor
(percentiles, so every score is relative to the field):

| Component | Weight | What it measures |
|---|---|---|
| Momentum | 30% | 12-1 and 6-1 month returns, market-adjusted (residual) momentum, distance from the 52-week high |
| Trend quality | 20% | R² of the log-price trend, Clenow slope, share of up days ("frog in the pan"), moving-average alignment |
| Risk-adjusted return | 20% | Sharpe ratio, max drawdown, ulcer index |
| Risk | 15% | volatility, lottery-like spikes (MAX effect), frequency of >5% gaps |
| Liquidity / accumulation | 15% | dollar volume, up-day vs down-day volume |

The technical score is 75% of the final score. The other 25% is **business quality**, checked
for the best 60 technical names that are above their 200-day average (stocks in a long-term
downtrend can never be picked, so they're dropped *before* the cut; the walk-forward test uses
the same shortlist):

- operating margin
- return on assets
- revenue growth
- cash vs debt
- cash runway
- share dilution
- short interest
- institutional ownership

Companies that grew their share count more than 50% in a year, or that have under 6 months of
cash left, are excluded.

**Diversification.** Picks are taken best-first with these limits:

- max 3 per sector and 2 per industry
- no two picks more than 0.75 correlated over 6 months
- never a stock below its 200-day average

Current picks stay on the list while they still rank in the top 20. This avoids churning the
list on small score changes.

## 2. The buy zone (refreshed every evening)

For each pick, the bot looks for prices where several kinds of **support** line up just below
the current price:

- 20-day EMA, 50-day and 200-day averages
- anchored VWAPs from the 6-month low and from the last swing low
- confirmed swing lows (a swing point counts only after 3 more bars, so there is no hindsight)
- old resistance that has been broken (breakout retest)
- the heaviest-volume prices of the last 6 months (volume profile)

The strongest cluster within reach becomes the **buy zone** (about ±0.35 ATR around its center).
The rest of the setup follows from it:

- **Limit entry:** 60% of the way up the zone.
- **Stop:** 0.75 ATR under the zone, or under the swing low below it. The risk is kept between
  1 and 3 ATR.
- **Targets:** 2R and 3R. After +1R the stop moves to breakeven, and a trade is closed after 15
  sessions if it hasn't worked.
- **Valid order prices:** every level is rounded to a price a broker accepts (whole cents at $1
  and up, $0.0001 below $1), with the stop at least one tick under the entry. Share counts use
  these rounded prices, so they match what you would actually enter.

**Status** is one of:

- 🟢 **in zone**
- ⏳ **waiting** (price is above the zone)
- 🔥 **extended** (don't chase the pullback plan; a 🚀 breakout can still fire with its own stop)
- 🟡 **below zone** (riskier; wait for a reclaim)
- 🔴 **invalidated** (closed below the stop)
- ⚪ **no setup** (downtrend or no structure)

**Signal score (0–100)** adds up:

- trend strength
- how many supports agree
- quiet volume on the pullback
- room to the next resistance
- the market regime
- relative strength vs small caps
- institutional levels in the zone
- accumulation

An alert is only sent when **all** of these hold:

- the score is ≥ 50
- the stock is not in a downtrend
- the market is not risk-off
- there is at least 1R of room to resistance

When earnings fall inside the holding window, the score drops by 10 and you get a warning.
**Earnings blackout:** when the report is within **5 trading days** (or tonight, after the
close), the setup gets no buy alerts and no paper orders at all until after the report. A stock
can gap straight through its stop on earnings, so a stop doesn't cap the loss there. Alerts for
positions already held (stop, target) still go out. `signals.earnings_blackout_days: 0` turns
the blackout off.

**No fresh prices:** if a pick's latest daily bar is older than the market's last session (a
halt, or a data-feed gap), its levels are kept but held: no buy alerts, no breakout and no
paper orders until fresh prices arrive. The card says why.

**Breakout alert (secondary).** When a pick is within 3% of its 55-day high, a buy-stop trigger
is armed just above that high. Live alerts also require volume of 1.5× normal, projected for the
time of day.

**Market regime** comes from IWM (small caps) vs its 50-day and 200-day averages, plus the
share of the universe above its 50-day average. Today that's today's $1–$10 universe. For past
days (backtests), it's the stocks that were in the $1–$10 range with at least $100M market cap
*on that day*, so stocks that have since left the range still count for the days they were in it:

- **Risk-off** blocks new alerts.
- **Neutral** means smaller size.

## 3. Watching (every 15 minutes during market hours)

GitHub Actions checks live quotes and pushes an alert to your iPhone (ntfy, plus a GitHub issue)
when:

- a pick **approaches** its zone
- a pick **enters** its zone (BUY alert with limit, stop, targets and share size)
- a pick **breaks out** on volume, but only when the market isn't risk-off and the trend is solid
  (the same gates as the backtest)
- a pick **invalidates**

Alerts are de-duplicated per day.

**Orders.** The evening digest lists the next session's paper limit buys (entry, stop, target,
share size). On trading days a **📝 Today's orders** push repeats them at about 9:05 am ET,
together with the stop and target of each open paper position. To mirror the bot, enter them as
**day orders**: an unfilled order is cancelled at the close, and the next evening's levels
replace it.

**Paper trading follows the backtest's order rules**, so the live scorecard is directly
comparable with the backtest:

- **Entries.** Each tradeable setup has a **limit buy at its entry price** for the next session.
  - It fills only if the day's low reaches the limit, at the limit (or at the open, if the stock
    opens below it).
  - It is cancelled if the stock opens at or below the stop.
  - If a check is missed, the fill is caught after the close from the daily bar.
  - A breakout is bought at the price of the 🚀 alert.
  - At most one entry per stock per day, and no re-entry on the day of an exit.
- **Exits.**
  - A gap through the stop or target exits at the open.
  - Otherwise the stop is checked first, then the target. There is never a target exit on the
    entry day.
  - After a 1R gain the stop moves to breakeven. Trades still open after 15 sessions are closed.
  - Slippage of 0.15% is charged on each side.
- **Splits.** A quote at a sharply different scale (most likely a split) pauses that stock's
  alerts until the after-close update. Open paper positions are rescaled on the split date.

Position size is set so that hitting the stop loses **1% of the account** ($100 on the default
$10k), capped at 20% of the account per stock.

## 4. How the bot is tested (and why you can trust the numbers)

Two separate tests are published in the dashboard and in `reports/validation.json`.

**A. Walk-forward test of the ranking (out-of-sample).** At each of the last 12 month-ends, the
whole selection is rebuilt using **only data up to that day**. Then the next 21 sessions (IWM's
calendar) are measured. Every stock's return, the entry test (B) and the signal trades (C) end
on that same calendar day; a stock that missed a session uses its last bar on or before it. To
keep it honest:

- **Survivorship.** The test universe includes today's stocks priced $0.05–$40, not just
  today's $1–$10 names. Stocks that were under $10 then but have since soared or collapsed are
  still tested.
- **Point-in-time prices.** Yahoo's history is adjusted for later splits *and* dividends. A
  stock that later did a 1:10 reverse split traded at a tenth of its adjusted price at the
  time; a $1.20 stock that later paid a $0.30 dividend shows as $0.90. The bot undoes both
  adjustments (rebuilding each dividend's factor from the adjusted closes, Yahoo-style) and uses
  the price that actually traded for the $1–$10 range, dollar volume and market cap, so it can't
  "pick" a stock that was really under $1 or wrongly skip one that wasn't.
- **Shortlist, diversification and keep-rank rules** are applied exactly as live.
- **What's reported:**
  - the picks' average forward return vs all eligible stocks and vs IWM
  - the months won
  - rank IC (Spearman correlation between score and forward return) with its t-stat
  - top-decile vs bottom-decile returns

**B. Do the entry alerts beat buying right away?** For each pick-month, buying at the next open
is compared with waiting for the bot's first entry (zone limit or breakout). Both are sold on the
same day. This directly answers whether waiting for the bot's price is worth it, including the
cost of missed runners.

**C. Signal trades vs random timing.** Every out-of-sample signal trade (with stops, targets,
slippage of 0.15% per side, and gaps filled at the open) is compared with 300 simulations. Each
simulation uses the **same stocks, windows, trade count and exits, but random entry days**:

- Each random trade copies one real trade. It buys at the open of a random day in the same
  window, with its stop and target at the same percentage distances from its fill (so the same
  reward/risk), the same slippage, 15-session limit and breakeven rule.
- Like the bot, it holds **one position per stock at a time**: a new random entry waits until
  the previous random trade has exited.
- Each simulation is redrawn until every trade fits. When some can't (e.g. late in the window or
  the data), the report says how many did on average, and those windows are averaged over the
  trades that fit.

A positive edge with a low p-value means the timing itself adds value.

Each pick's card also shows a **1-year backtest of its own signals**. Read it as a sanity check
only: those stocks were chosen *because* they did well this year (in-sample). The walk-forward
test is the honest one. Its account return sizes every trade like the bot does (1% risk, at most
20% of the account per stock, whole shares, one position at a time, not compounded), so a
tight-stop trade capped at 20% counts for less than 1% × R. Stocks with less than about 10
months of history get no backtest.

## 5. Known limits

- Fundamentals use today's values, so they are left out of the walk-forward test (it is
  technical-only).
- Stocks that were delisted during the year are not in today's listings. This is a small
  survivorship bias that remains.
- Point-in-time market cap is estimated from today's market cap and the price change.
- Breakout volume confirmation can't be checked from daily bars, so backtested breakouts skip it.
- There is no free point-in-time earnings calendar, so the backtests and the walk-forward test
  can't apply the earnings blackout. They include trades through earnings that the live bot
  would skip (their gap losses and gains both count).
- Free Yahoo data can be delayed or occasionally wrong. Always check the price in your broker.
- Price downloads stop after 20 minutes so the weekly job finishes on time. Stocks are fetched
  in priority order (IWM/SPY, then today's $1–$10 names, then the extra walk-forward names), so
  anything missing is the least important; missing stocks are listed in the log.
- Twelve months is a short test. Treat results as evidence, not proof.

*Not financial advice. Paper-trade it first and never risk money you can't afford to lose.*
