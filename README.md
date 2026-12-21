# BuyZone 📈

**A sub-$10 stock scanner that picks a top 10 and pings your iPhone when one hits a good price to buy.**

Everything runs for free on GitHub Actions. No computer is needed. Your phone only *receives* alerts and shows the dashboard.

1. **Every Sunday evening** it scans every US-listed stock priced **$1–$10** on NASDAQ, NYSE or AMEX.
   - It keeps stocks with a market cap of at least $100M that trade at least $2M a day.
   - It scores **the last year of price and volume data** plus business quality.
   - It picks a **diversified top 10**.
2. For each pick it calculates a **buy zone**, the price area where buyers have stepped in before. Each zone comes with a **limit price, a stop-loss, two profit targets** (2R and 3R) and a breakout trigger.
3. **Every 15 minutes while the market is open** it checks live prices. When a stock drops into its buy zone and the setup is good enough, your iPhone gets a push:

   ```
   🟢 SOFI $3.76 in buy zone
   Zone $3.67–$3.78 · limit $3.74
   Stop $3.51 · targets $4.20 / $4.43
   Size 434 sh ≈ $1,623 · risk $100
   Score 90 · uptrend · market risk-on
   ```
4. **It paper-trades its own plan**: a pullback counts as bought only if the price really reaches the limit (✅ push), a breakout at the 🚀 alert price. **After the close** it updates tomorrow's levels and settles the paper trades with the same rules as the backtest, so you can see whether the alerts actually make money. It then sends a daily digest that starts with **tomorrow's limit orders** (buy, stop, target, shares), and repeats them in a **📝 Today's orders** push at about 9:10 am ET, before the open:

   ```
   📝 Today's orders (Mon 12/21): 4 limit buys
   AAL buy $3.48 · stop $3.28 · tgt $3.88 · 500 sh
   SOFI buy $3.74 · stop $3.51 · tgt $4.20 · 434 sh
   📒 RIGL held · stop $3.92 · tgt $4.73
   ⛔ Earnings soon, no buys: NU
   ```
5. **No new buys into earnings**: a pick that reports within 5 trading days gets no buy alerts or orders until after the report, because the price can gap straight through a stop.
6. **Once a month** it re-runs an **honest walk-forward backtest**: no peeking at the future, and it is compared against random entries and against "just buy now". See [docs/METHODOLOGY.md](docs/METHODOLOGY.md).

> ⚠️ This is a research and alerting tool, **not financial advice**. Sub-$10 stocks are volatile. Paper-trade it first.

---

## 📱 iPhone setup (about 5 minutes, all from Safari or the GitHub app)

### 1. Push notifications (ntfy, free)
1. Install **ntfy** from the App Store: <https://apps.apple.com/app/ntfy/id1625396347>
2. In ntfy, tap **+**, choose a long, random topic name (e.g. `buyzone-7f3k9q2m`) and subscribe. Anyone who knows the name can read it, so make it hard to guess.
3. Add that name as a repository secret called **`NTFY_TOPIC`**:
   <https://github.com/EncodedOsprey/BuyZone/settings/secrets/actions/new>
4. Send yourself a test: open <https://github.com/EncodedOsprey/BuyZone/actions/workflows/notify-test.yml>, tap **Run workflow**, then **Run workflow** again.

### 2. Get the first top 10
Open <https://github.com/EncodedOsprey/BuyZone/actions/workflows/scan.yml> and tap **Run workflow**. It takes about 10–15 minutes. When it finishes, you get a push with the new list.

### 3. Look at the picks
- **Web dashboard (best on the phone):** <https://encodedosprey.github.io/BuyZone/>. In Safari tap **Share → Add to Home Screen** for an app-like icon. It shows each pick with its buy zone, stop, targets, chart, backtest, today's orders and the paper-trade scorecard. (It needs the repo to be public and GitHub Pages turned on: [Settings → Pages](https://github.com/EncodedOsprey/BuyZone/settings/pages), branch `main`, folder `/docs`.)
- **In the GitHub app:** [DASHBOARD.md](DASHBOARD.md), the same information as plain Markdown.
- **Home-screen widget:** see [docs/IPHONE_SETUP.md](docs/IPHONE_SETUP.md) (Scriptable app).

That's it. From now on everything runs on its own.

---

## 🗓️ Schedule (all automatic)

| Workflow | When (US Eastern) | What it does |
|---|---|---|
| [Scan](https://github.com/EncodedOsprey/BuyZone/actions/workflows/scan.yml) | Sunday ≈ 5:30 pm | New top 10, buy zones, charts, validation |
| [Watch](https://github.com/EncodedOsprey/BuyZone/actions/workflows/watch.yml) | ≈ 9:10 am (orders push), then every 15 min 9:30 am–4:00 pm, Mon–Fri | Today's orders before the open; live prices → buy-zone / breakout / stop / target alerts |
| [EOD](https://github.com/EncodedOsprey/BuyZone/actions/workflows/eod.yml) | ≈ 4:20 pm, Mon–Fri | Next-day levels and limit orders, paper-trade ledger, daily digest |
| [Backtest](https://github.com/EncodedOsprey/BuyZone/actions/workflows/backtest.yml) | 1st of each month | Walk-forward validation + per-pick backtests |
| [Notify test](https://github.com/EncodedOsprey/BuyZone/actions/workflows/notify-test.yml) | Manual | Sends a test push to every configured channel |

Every workflow also has a **Run workflow** button for running it by hand. The watcher automatically skips weekends, holidays and early closes, and handles daylight-saving time.

## 🔔 What the alerts mean

| Alert | Meaning | What to do |
|---|---|---|
| 📝 **Today's orders** (≈ 9:10 am) | The paper account's limit buys for the day, plus the stop and target of anything held | Optional: place the same limit buys as **day orders** and cancel any that haven't filled by the close. |
| 🟢 **in buy zone** | Price is inside the zone and the setup scores ≥ 50/100 | Consider a limit buy at the shown price. Place the stop right away. |
| 🟡 **below zone** | Price dipped under the zone but is still above the stop | Better price, but more risk. Make sure you still respect the stop. |
| 👀 **approaching** | Within 1.5% above the zone | Heads-up only. Get ready. |
| ✅ **limit filled (paper)** | The price reached the limit, so the bot "bought" on paper | If you placed the limit, you're in: set the stop. |
| 🚀 **breaking out** | Broke above resistance on strong volume (not sent when the market is risk-off) | Secondary momentum entry with its own stop. |
| 🛑 **hit stop** / 🎯 **hit target** | Paper trade closed (a gap through a level exits at the open) | Follow the plan. |
| 🔴 **invalidated** | Price fell through the stop level | No buy alerts in that stock for the rest of the day. Levels are recalculated after the close. |
| ⚠️ **split?** | The price jumped scale (likely a stock split, or a huge move) | Alerts for that stock pause until the after-close update rescales the levels. |
| ⛔ **earnings** (digest, dashboard) | The company reports within 5 trading days | No buy alerts or orders until after the report. Exits of held positions still alert. |

**Sizing:** the "Size" line risks **1% of a $10,000 paper account** per trade, and no single position is bigger than 20% of the account. Change this in `config.yaml`.

## ⚙️ Settings

Everything lives in [`config.yaml`](config.yaml), and every line has a plain-English comment. You can edit it in the GitHub app: open the file, tap ✏️ and commit. Common tweaks:

- `universe.min_price` / `max_price`: the price band (default $1–$10).
- `account.size`, `risk_per_trade_pct`: your real numbers, for share counts in alerts.
- `signals.min_signal_score`: raise it for fewer, higher-quality alerts.
- `signals.earnings_blackout_days`: no new buys this many trading days before earnings (default 5, `0` turns it off).
- `notify.channels`: `ntfy` is recommended. Pushover, Telegram, Discord, Slack, e-mail and GitHub issues are supported too; each one is configured with the repository secrets shown in the workflow files.
- `notify.daily_digest` / `notify.premarket_orders`: turn the evening digest or the 9:10 am orders push off.

## 🧪 How it picks and why you can trust the numbers (or not)

The short version:

- **Ranking** uses one year of data. Each factor is ranked against every other eligible stock. The final score is 75% price/volume and 25% business quality:

  | Component | Weight | Factors |
  |---|---|---|
  | Momentum | 30% | 12- and 6-month return (skipping the last month), momentum vs small caps (IWM), distance from the 52-week high |
  | Trend quality | 20% | How straight the uptrend is (R²), Clenow momentum, "frog-in-the-pan" smoothness, moving-average alignment |
  | Risk-adjusted | 20% | Sharpe ratio, max drawdown, ulcer index |
  | Risk | 15% | Volatility, lottery-spike penalty, gap frequency |
  | Liquidity | 15% | Dollars traded per day, up-day vs down-day volume (accumulation) |
  | Fundamentals (applied to the final score) | 25% | Margins, return on assets, revenue growth, cash vs debt, cash runway, dilution, short interest, institutional ownership |

- **Hard filters** remove stocks below their 200-day average (long-term downtrends), illiquid names, reverse splits in the last year, >100% one-day spikes (pump risk), merger-pinned stocks, serial diluters and companies with less than 6 months of cash.
- **Diversification:** at most 3 picks per sector and 2 per industry, and no two picks that move almost identically. A current pick keeps its spot while it still ranks in the top 20, so the list doesn't churn every week.
- **Buy zones** come from *confluence*: the zone sits where several independent support levels cluster. Those levels include prior swing lows, the 20-day EMA and 50/200-day averages, VWAP anchored at recent lows, heavy-volume price levels and old highs that became support. Each setup also gets a 0–100 quality score; alerts need at least 50.
- **Validation:** on every scan (and again on the 1st of each month) the bot pretends it is each of the last 12 month-ends. It rebuilds the top 10 using only data up to that day and measures what happened next. Stocks that were under $10 back then but aren't today are included, to reduce survivorship bias. Three questions are answered:
  1. Did the top 10 beat the average eligible stock and IWM?
  2. Did waiting for the buy zone beat buying immediately?
  3. Did the bot's entries beat the *same* trades with random timing (300 simulations)?

The verdict and the month-by-month table are in `reports/scan_report.md` and on the dashboard. Full details and known limits are in [docs/METHODOLOGY.md](docs/METHODOLOGY.md).

## 💸 GitHub Actions minutes and a public repo

BuyZone is meant to run in a **public** repo: Actions minutes are unlimited there and GitHub Pages (the web dashboard) is free. Make it public at [Settings → General → Danger Zone → Change visibility](https://github.com/EncodedOsprey/BuyZone/settings). Your secrets (like `NTFY_TOPIC`) stay hidden, but the picks, alerts and the paper account become visible to anyone.

On a **private** repo GitHub Free includes **2,000 minutes/month**. BuyZone would use roughly **1,200–1,400**. Most of that is the 15-minute watcher (each run is billed as at least 1 minute). If you run short, set the watcher to every 30 minutes by editing the `cron` lines in `.github/workflows/watch.yml`.

GitHub pauses scheduled workflows in a repo with no activity for 60 days. The bot commits its state after every run, so this doesn't happen while it is running.

## 🖥️ Running it on a computer (optional)

```bash
pip install -r requirements.txt
python -m tradebot scan              # full scan (~10–15 min)
python -m tradebot scan --offline    # synthetic data, no internet, ~10 s (demo/tests)
python -m tradebot watch --once      # one live price check
python -m tradebot status            # print the current top 10 and setups
python -m pytest -q                  # test suite
```

## 📂 Layout

| Path | What |
|---|---|
| `tradebot/` | The engine: data, scoring, selection, levels, backtest, validation, watcher, ledger, notifications, reports |
| `data/` | Bot state: `watchlist.json` (the top 10 + setups), `ledger.json` (paper trades), `alerts.json`, `premarket.json` (orders push sent) |
| `reports/` | `scan_report.md`, `validation.json`, charts |
| `DASHBOARD.md`, `docs/index.html` | Phone-friendly dashboards (regenerated every run) |
| `phone/` | iPhone home-screen widget (Scriptable); setup guide in [docs/IPHONE_SETUP.md](docs/IPHONE_SETUP.md) |
| `.github/workflows/` | The schedules above |
