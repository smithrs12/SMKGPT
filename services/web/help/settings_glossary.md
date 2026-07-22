# Settings Help (Plain English)

This page controls how your trading bot picks stocks, decides whether to trade, and how big each trade is.

Important notes:
- Changing settings does nothing until you click **Save Settings**.
- Editing your tickers does nothing until you click **Save Watchlist**.
- Higher “quality” settings usually mean fewer trades. Lower “quality” settings usually mean more trades (but more junk trades).

---

## How the bot makes decisions (simple)
In repeating cycles, the bot:
1) Loads your saved settings and watchlist
2) Builds a list of possible tickers to trade (scanner + fallback list)
3) Applies filters (liquidity, trend strength, momentum, etc.)
4) Uses the ML models to decide if a trade is “good enough”
5) Places trades (limited by your risk settings)
6) Manages open positions (exits, stop logic, end-of-day cleanup)

---

# Watchlist

## Use my custom watchlist
**What it does:** If ON, the bot will include your saved tickers as the universe it can trade (depending on your mode).  
**If ON:** More control; the bot stays focused on your names.  
**If OFF:** More discovery; the bot relies on its scanner/dynamic universe more.

## Save Watchlist
**What it does:** Saves the tickers you entered so the bot can use them.  
**Common mistake:** People edit the box and forget to save—then nothing changes.

---

# Trading Mode & Safety Limits

## Trading Mode (Paper vs Live)
**Paper:** practice / testing (fake money).  
**Live:** real money.  
If you’re not 100% sure, use Paper.

## Max Positions
**What it does:** Maximum number of open positions at the same time.  
**Higher:** More trades and diversification, but more total exposure.  
**Lower:** Safer and simpler, but you may miss opportunities.

## Max Trades Per Cycle
**What it does:** Limits how many new trades the bot can place in one cycle.  
**Higher:** More aggressive; can open multiple positions quickly.  
**Lower:** Slower and safer; prevents rapid-fire trading.

## Trade Cooldown (minutes)
**What it does:** After trading a ticker, the bot won’t trade that same ticker again until the cooldown expires.  
**Higher:** Less churn / fewer repeat entries.  
**Lower:** More re-entries (can cause “whipsaw” behavior).

---

# Model Decision Strength

## Ensemble Confidence Threshold
**What it does:** The model must be at least this confident to allow an entry.  
**Higher threshold:** Fewer trades; typically higher average quality; more missed trades.  
**Lower threshold:** More trades; more false positives (more losers slip through).

---

# Position Sizing (How big each trade is)

## Use Kelly Criterion sizing
**What it does:** If ON, trade size is calculated based on confidence/edge logic (then capped).  
If OFF, the bot uses a simpler fixed cap per trade.

## Kelly Fraction
**What it does:** Controls how aggressive Kelly sizing is.  
**Higher:** Bigger trades (higher risk and bigger swings).  
**Lower:** Smaller trades (safer, but slower growth).  
**Important:** If Kelly sizing is OFF, changing Kelly Fraction may not change trade size.

## Max Trade Amount (cap)
**What it does:** A hard ceiling on how much money can be used in any single trade.  
**Higher:** Larger possible trades.  
**Lower:** Forces smaller trades and reduces blowups.

---

# Filters (These remove bad candidates before the model decides)

## RSI Min / RSI Max
**What it is:** RSI is a 0–100 “hot vs cold” meter.  
**What this does:** Only trades when RSI is within your allowed band.  
**Wider range:** More trades (less strict).  
**Narrower range:** Fewer trades (more strict).

## ADX Minimum
**What it is:** ADX measures trend strength.  
**Higher ADX minimum:** Only strong trends qualify (fewer trades).  
**Lower ADX minimum:** Weaker trends qualify (more trades, more noise).

## Price Momentum Minimum
**What it is:** Requires the stock to be moving enough (not flat).  
**Higher:** Fewer trades; focuses on stronger movers.  
**Lower:** More trades; includes slower movers.

## Sentiment Threshold
**What it is:** Requires sentiment (news/social scoring) to be positive enough.  
**Higher:** Fewer trades; stronger positivity required.  
**Lower:** More trades; sentiment is less of a gate.

## Enforce Regime Filter
**What it does:** Trades only when the broader market “regime” is acceptable.  
**ON:** Fewer trades; potentially more stable behavior.  
**OFF:** Trades are allowed regardless of regime.

---

# Day Trading Mode (Intraday Scanner Controls)

## Enable Day Trading Mode
**What it does:** Switches the bot into intraday scanning/selection rules.  
**ON:** Faster, more scan-driven behavior.  
**OFF:** More general behavior.

## Day Watchlist Size
**What it does:** How many tickers the day scanner tries to keep in the “active” list.  
**Higher:** More opportunities, more noise.  
**Lower:** More focused, fewer opportunities.

## Min Gap
**What it does:** Requires a minimum gap move to qualify.  
**Higher:** Only big movers (fewer, more volatile trades).  
**Lower:** Includes smaller movers (more trades).

## Min Price / Max Price
**What it does:** Limits candidates to a price band.  
**Raising Min Price:** Avoids low-quality penny stocks.  
**Lowering Min Price:** More candidates, more slippage risk.  
**Lowering Max Price:** Avoids high-priced names; raising allows them.

## Min Spike Ratio (RVOL)
**What it does:** Requires higher-than-normal volume activity.  
**Higher:** Fewer, “hotter” tickers.  
**Lower:** More candidates, more low-activity names.

## Min $ Volume
**What it does:** Requires enough liquidity to avoid terrible fills.  
**Higher:** Safer fills, fewer candidates.  
**Lower:** More candidates, more slippage risk.

---

# Tuning Cheatsheet

## If the bot is not trading enough
- Lower **Ensemble Confidence Threshold**
- Widen **RSI range**
- Lower **ADX Minimum**
- Lower **Price Momentum Minimum**
- In Day Mode: lower **Min Gap**, **Min RVOL**, or **Min $ Volume**

## If the bot is trading too much / too noisy
- Raise **Ensemble Confidence Threshold**
- Raise **ADX Minimum**
- Raise **Price Momentum Minimum**
- Narrow **RSI range**
- Increase **Cooldown**
- Lower **Max Trades Per Cycle**

## If trades are too large
- Lower **Kelly Fraction** (if Kelly is ON)
- Lower **Max Trade Amount**
- Or turn OFF Kelly and use a smaller fixed cap
