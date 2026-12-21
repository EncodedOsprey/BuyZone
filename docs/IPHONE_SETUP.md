# 📱 BuyZone on your iPhone

BuyZone runs by itself on GitHub: it re-picks the top 10 every Sunday, updates their buy zones
after every close and checks prices about every 15 minutes while the market is open. The repo is
public, so your phone needs **no GitHub token**.
Setup takes about 10 minutes, using Safari and one or two free apps.

1. **A (ntfy push)** is how alerts reach you. Start here.
2. **B (dashboard)** is the full watchlist as a Home Screen app.
3. **C (widget)**, **D (Shortcuts)** and **F (GitHub app)** are optional extras.

> 💡 If a github.com page looks cut off in Safari, tap **aA** in the address bar → **Request
> Desktop Website**.

## A. Instant push alerts with ntfy (recommended)

1. Install **ntfy** (free): <https://apps.apple.com/app/ntfy/id1625396347>
2. Make up a long random topic name: `buyzone-` followed by 12 or more random letters and digits,
   for example `buyzone-` + `k3v9q2m8x7wzt4`. Don't reuse that example: anyone who knows the name
   can read your alerts, so treat it like a password.
3. In ntfy, tap **+** and enter the topic. Leave the server as **ntfy.sh**, tap **Subscribe**, and
   allow notifications.
4. Add the topic to GitHub. It's stored as a secret, so it stays hidden even though the repo is
   public.
   1. Open <https://github.com/EncodedOsprey/BuyZone/settings/secrets/actions/new>.
   2. For **Name**, enter `NTFY_TOPIC`.
   3. For **Secret**, enter only the topic name (not a URL).
   4. Tap **Add secret**.
5. Test it:
   1. Open <https://github.com/EncodedOsprey/BuyZone/actions/workflows/notify-test.yml>.
   2. Tap **Run workflow**, then **Run workflow** again.
   3. A test push should arrive within about 2 minutes. If it doesn't, open the run: its log
      lists which channels worked.

**What you'll receive:**

- **During market hours:** 🟢 in the buy zone, 👀 approaching, 🚀 breakout, ✅ limit filled
  (paper), 🎯 target, 🛑 stop.
- **📝 Today's orders:** sent around 9:05–9:25 AM ET on trading days. It comes once a day, and
  only if there are orders to place or paper positions still open. It lists each limit buy order
  (buy, stop, target, shares).
- **🌙 Evening digest:** sent after the close. It lists each pick's limit order for the next
  session (buy, stop, target, shares).
- **⛔ Earnings blackout:** no buy alerts and no orders for a stock from about 5 trading days
  before its earnings report until the report is out. Surprises at earnings can jump straight
  through a stop.

GitHub's timers can run a few minutes late, so treat a push as "check now", not as a precise
tick.

## B. The dashboard as a Home Screen app

1. **One time only, turn on GitHub Pages:**
   1. Open <https://github.com/EncodedOsprey/BuyZone/settings/pages>.
   2. Under **Source**, choose **Deploy from a branch**.
   3. Choose **main** and the **/docs** folder, then tap **Save**.
   4. Wait 1–2 minutes. From the next run on, tapping an alert opens this dashboard instead of
      DASHBOARD.md; nothing else to set.
2. Open <https://encodedosprey.github.io/BuyZone/> in **Safari**.
3. Tap **Share** (□↑) → **Add to Home Screen** → **Add**. It now opens full-screen like an app.

**What's on the dashboard:**

- **📝 Orders for Mon 12/21:** the limit buy orders for the next session, each with its stop,
  target, shares and ≈ cost. Tap an order to open that stock.
- **The picks:** one card per stock. Use the filter chips (All · In zone · Near · Waiting · Other)
  or sort by **Rank** or **Closest**. Tap a card for the full plan, levels, scores and backtest.
- **⛔ Earnings blackout:** marks stocks you shouldn't buy until after their report.
- **At the bottom:** the paper-trading scorecard, recent alerts and how the picks are made.

The page shows the latest scan. The time at the top tells you how old it is, so pull down or
reopen the app to refresh. The front screen shows one column; unfolded, it shows two.

The same information, in plain text, is at
<https://github.com/EncodedOsprey/BuyZone/blob/main/DASHBOARD.md>.

## C. Home Screen widget with live prices (optional, Scriptable)

**No token is needed.**

1. Install **Scriptable** (free): <https://apps.apple.com/app/scriptable/id1405459188>
2. Copy the installer:
   1. Open <https://raw.githubusercontent.com/EncodedOsprey/BuyZone/main/phone/Install-BuyZone.js>.
   2. Long-press the text → **Select All** → **Copy**.
3. Run the installer:
   1. In Scriptable, tap **+** and paste.
   2. Tap the title and rename the script **Install BuyZone**.
   3. Tap ▶︎.
   4. When it says "Installed — now run BuyZone and add the widget", tap **BuyZone** once.
4. Add the widget:
   1. Long-press the Home Screen → **Edit** → **Add Widget** → **Scriptable**.
   2. Pick a size: Small shows the top 3, Medium the top 5, Large all 10.
   3. Long-press the widget → **Edit Widget**.
   4. Set **Script** to **BuyZone** and **When Interacting** to **Run Script**.
5. Optional Lock Screen widget:
   1. Long-press the Lock Screen → **Customize** → **Lock Screen**.
   2. Tap the widget area → **Scriptable** → the rectangular widget.
   3. Set **Script** to **BuyZone**.

**Widget legend.** Rows are sorted by how close each stock is to its buy zone.

- 🟢 **IN ZONE**: inside the buy zone.
- 👀 **near**: within 1.5% above the zone.
- ⏳ **2.1% ↓**: needs a 2.1% dip to reach the zone.
- 🟡 **BELOW**: under the zone, above the stop.
- 🔥 **ext**: ran far above the zone.
- 🚀 **BO**: breakout.
- 🔴 **INVALID**: broke the stop.
- ⛔ **earn 12/24**: earnings blackout, no buys until after the report.
- ⚠︎: showing saved or last-close data.

iOS refreshes widgets about every 15 minutes. The widget also sends its own push when a stock
enters its zone or breaks out (never for ⛔ stocks).

**The BuyZone menu** opens when you tap the widget or run BuyZone in Scriptable:

- **📊 Open dashboard**: the dashboard from B, with live prices.
- **🔔 Check now**: checks live prices and notifies you about new buy-zone entries or breakouts.
- **🔄 Run full scan now**: starts a new scan. This is the only feature that needs a token (see
  below). A scan can take up to an hour.
- **⬆️ Update this script**: downloads the latest BuyZone.
- **🔑 Add/Update token (only for Run scan)**: save, replace or remove the token.

**Token, only for "Run full scan now":**

1. Create the token at <https://github.com/settings/personal-access-tokens/new>:
   - **Token name:** BuyZone phone
   - **Expiration:** 1 year or less
   - **Repository access:** Only select repositories → **BuyZone**
   - **Repository permissions:** **Actions: Read and write** and **Contents: Read-only**
2. Tap **Generate token** and copy it. It starts with `github_pat_`.
3. In BuyZone, tap **🔄 Run full scan now**, paste the token, then tap **Save & start scan**.

The token is kept only in your iPhone's Keychain. Without one, you can start a scan from
<https://github.com/EncodedOsprey/BuyZone/actions/workflows/scan.yml> → **Run workflow**.

If BuyZone says the repo "is probably still private", make the repo public: open
<https://github.com/EncodedOsprey/BuyZone/settings> → **Danger Zone** → **Change visibility**.

## D. Phone checks on a timer (optional, Shortcuts)

1. Open **Shortcuts** → **Automation** → **+** → **Time of Day**.
2. Set the time to 9:45 AM, set **Repeat** to **Weekly**, and select Mon–Fri.
3. Choose **Run Immediately**, turn off **Notify When Run**, and tap **Next**.
4. Tap **New Blank Automation** → **Add Action**, then search for **Run Script** (Scriptable).
5. Set **Script** to **BuyZone**. Open the extra options and type `check` into **Parameter**.
   Leave **Run In App** off and tap **Done**.
6. Repeat for **11:00, 12:30, 14:00 and 15:30**.

These are New York times; the market is open 9:30–16:00 ET. Each stock notifies you at most once
per status per day.

## E. Reading an alert and your orders

```
🟢 RIGL $4.21 in buy zone
Zone $4.11–$4.23 · limit $4.19
Stop $3.92 · targets $4.73 / $5.00
Size 370 sh ≈ $1,550 · risk $100
Score 87 · uptrend · market risk-on
```

- **Limit**: place a **limit buy** at this price; avoid market orders. If it doesn't fill,
  there's no trade.
- **Orders** (the 📝 push and the dashboard card): these are **day orders**, good for that
  session only. The levels are recalculated after every close, so place new ones each day instead
  of carrying old orders over.
- **Stop**: once filled, place a **stop-loss** (sell stop) here. If it's hit, you lose about the
  "risk" amount.
- **Targets**: sell at target 1 (the paper trader sells everything there); target 2 is a stretch
  goal. After a close 1R above your entry, move the stop up to the entry.
- **Size**: the number of shares that risks 1% of a $10,000 account. For your own account, use
  shares = your risk in $ ÷ (limit − stop).

Other alerts:

- 👀 **Approaching**: get the order ready.
- 🚀 **Breakout**: the price is pushing above its trigger on strong volume.
- 🟡 **Below zone**: riskier; wait for the price to climb back into the zone.
- 🔴 **Invalidated**: cancel unfilled orders and make no new buys.
- ✅ **Limit filled (paper)**: the paper trader bought. If you placed the same limit, set your stop
  now.
- 🎯 / 🛑: a paper trade hit its target or its stop.
- ⚠️ **Split?**: alerts for that stock pause until the next after-close update.

**Paper-trading scorecard:** the bot trades its own plan on paper, with no real money.

- **R** is the amount risked on a trade. +2R means you gained twice the risk; −1R means the trade
  was stopped out.
- **Win rate**: the share of closed trades that made money.
- **Avg R**: the average result per trade. Above 0 means the signals have had an edge.
- **Total R** × your risk per trade = dollars. For example, 2.4R × $100 = $240.
- Don't trust the numbers until there are about 30 closed trades.

## F. Alerts in the GitHub app (optional)

1. Install **GitHub** (<https://apps.apple.com/app/github/id1477376905>) and sign in as
   **EncodedOsprey**.
2. In the app, tap **Profile → ⚙️ → Notifications** and turn on **Direct mentions**.
3. Alerts are posted as issues that @mention you. They're public, like the rest of the repo; your
   ntfy topic and token stay private.
4. Each weekly scan opens a **🔎 Weekly scan** issue and closes the previous one, so the open
   one always lists the current picks. The daily digest and the pre-market orders are comments on
   one **📋 Daily digest** issue; tap **Subscribe** on it to get them.

---

*Not financial advice. Educational tool — markets are risky and past performance does not
guarantee future results.*
