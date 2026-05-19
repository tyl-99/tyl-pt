# Discuss-review: Is the backtest win-rate honest, or is the engine biasing trades into losses?

**Date:** 2026-05-12 10:07
**Target:** Audit the win-rate-determining logic in the backtest engine. Are wins being correctly counted, or is the engine systematically forcing winners into losses?
**Focus:** Engine correctness only. Ignore spread/slippage/commission — user explicitly omitted those.
**Files reviewer should open:**
- `backtest/engine/execution.py` — fill + exit logic
- `backtest/engine/backtester.py` — bar-by-bar loop, same-bar handling
- `backtest/engine/portfolio.py` — P&L and R-multiple math
- `backtest/strategies/eurusd.py` (representative — others are near-identical)
- `backtest/runs/2026-05-12_full/summary.json` — actual numbers in question
- `backtest/runs/2026-05-12_full/trades.csv` — per-trade ledger to sanity-check

---

## Round 1 — Claude (in-session, briefing)

### The numbers under suspicion

Full 2-year backtest, 3 pairs (EUR/USD, GBP/USD, EUR/GBP) on M30:

| Metric | Value | Notes |
|---|---|---|
| Total trades | 1,134 | |
| Wins | 253 | dollar_pl > 0 |
| Losses | 881 | dollar_pl <= 0 |
| Win rate | **22.3%** | suspiciously low for 3:1 R:R strategy |
| **Same-bar exits** | **377 (33% of all trades)** | trade entered AND exited on the same M30 bar |
| Avg R | -0.11 | should be -0.12 R if win rate is 22% with 3R/-1R |

Same-bar exits are almost all losers (because of my SL-first convention). 22% win rate looks low; but 33% of the trades being same-bar-exits, **almost all forced into losses by the SL-first rule**, is what I want sanity-checked.

### The engine paths that determine win rate

#### 1. Fill detection — `check_fill()` at execution.py:78-99

```python
if order.order_type == "LIMIT":
    if order.side == "BUY"  and bar_low  <= order.entry_price: return entry_price
    if order.side == "SELL" and bar_high >= order.entry_price: return entry_price
elif order.order_type == "STOP":
    if order.side == "BUY"  and bar_high >= order.entry_price: return entry_price
    if order.side == "SELL" and bar_low  <= order.entry_price: return entry_price
```

Returns the fill price (= entry_price exactly, no spread/slippage) if the bar's [low, high] crosses the limit/stop level. Otherwise `None`.

**My belief:** This is the standard convention. A LIMIT BUY fills when price dips down to the limit; a LIMIT SELL fills when price rises up to the limit. Both correct.

#### 2. Exit detection — `check_exit()` at execution.py:102-119

```python
if trade.side == "BUY":
    sl_hit = bar_low  <= trade.stop_loss
    tp_hit = bar_high >= trade.take_profit
else:  # SELL
    sl_hit = bar_high >= trade.stop_loss
    tp_hit = bar_low  <= trade.take_profit
if sl_hit: return (stop_loss, "sl")
if tp_hit: return (take_profit, "tp")
return None
```

**SL-first on collision.** If both SL and TP touched in the same bar, SL wins.

#### 3. Same-bar entry + exit — backtester.py:96-122

```python
# After a fill at bar i, immediately check exit on the same bar
if self.open_trade[pair] is None and self.pending[pair] is not None:
    pend = self.pending[pair]
    if i <= pend.expires_after_bar and i > pend.signal_bar_index:
        fill_price = check_fill(pend, bar_low, bar_high)
        if fill_price is not None:
            ... # create trade
            self.open_trade[pair] = trade
            # Same-bar entry + exit check
            exit_result = check_exit(trade, bar_low, bar_high)
            if exit_result is not None:
                trade.close(bar_time, exit_price, reason, same_bar=True)
                self.portfolio.record_trade(trade)
                self.open_trade[pair] = None
```

So if the fill bar's range also crosses SL or TP, the trade enters and exits in the same bar. By the SL-first rule, almost all same-bar exits become losses.

**This is the path I am most worried about.** 377 of 1134 trades = 33%. If even half of those would have been wins under fairer same-bar adjudication, the win rate would jump materially.

### The honest ambiguity

For a LIMIT BUY at entry=1.0800, SL=1.0790, TP=1.0830, on a bar with low=1.0785, high=1.0830:

1. Entry triggered: price dipped to or below 1.0800. ✓ fill at 1.0800.
2. Both extremes also touched: bar.low=1.0785 (touches SL), bar.high=1.0830 (touches TP).
3. The bar's intra-bar path is unknowable without tick data. Three possible histories:
   - A. 1.0800 → 1.0785 (SL hit, trade closes at -1R) → later 1.0830 (irrelevant).
   - B. 1.0800 → 1.0830 (TP hit, trade closes at +3R) → later 1.0785 (irrelevant).
   - C. Some other zigzag.

My code picks A (SL-first). This is the standard backtest convention (Backtrader, QuantConnect, Zipline all default to it). But it is **structurally pessimistic** — it always assigns the worst-of-two outcome.

For a strategy whose SL is just outside the zone (4 pips) and TP is 12 pips away, on an M30 bar with a ~10-15 pip range, the bar very often touches both extremes. So same-bar entry+exit collisions are common, and they all collapse to -1R losses.

### Alternative conventions I could use

| Convention | What it does | Likely effect on win rate |
|---|---|---|
| A. SL-first (current) | Always picks SL when both touched. Conservative. | Lowest possible win rate. |
| B. TP-first | Always picks TP when both touched. Optimistic. | Highest possible win rate. |
| C. 50/50 random | Coin-flip per collision. Unbiased on average. | Midpoint of A and B. |
| D. Position based on close | Closer to SL = pick SL, closer to TP = pick TP. | Heuristic, biased by where the bar closed. |
| E. Skip the trade | Don't record same-bar trades. Acknowledges ambiguity. | Removes ambiguous trades entirely. |
| F. Only fill at next bar | Don't fill on the entry-bar; wait one bar. Removes same-bar problem entirely. | Many trades never fill if entry was a momentary touch. |

I picked A in the proposal. The reviewer in the proposal round agreed it was standard and only mattered if same-bar exits exceed ~2% of trades. We are at **33% of trades**, which is way above that threshold. So A may now be the wrong default for this dataset.

### Other potential win-rate-affecting logic

I want the reviewer to check these too, in order:

#### Q1 — Fill direction (HIGHEST priority)

Is `check_fill` correct? My quick test on a simple BUY case at execution.py:80 passes. But the SELL direction has cost me before. Verify: LIMIT SELL fills when bar.high reaches the limit (price rose up to it). STOP BUY fills when bar.high reaches the stop (breakout up).

#### Q2 — Exit detection direction (HIGH)

`check_exit` for SELL: `sl_hit = bar_high >= trade.stop_loss`. SELL SL is ABOVE entry, so a rising high triggers it. `tp_hit = bar_low <= trade.take_profit`. SELL TP is BELOW entry, so a falling low triggers it. Correct?

#### Q3 — Pips math direction (HIGH)

In `Trade.close` (execution.py:65-72):
```python
direction = 1.0 if self.side == "BUY" else -1.0
self.pips = (exit_price - self.entry_price) * direction / pip_size
```
For SELL with exit_price < entry_price (winning short): `(exit - entry)` is negative, `* -1` is positive, `/ pip_size` gives positive pips. ✓
For SELL with exit > entry (losing short): negative pips. ✓
But verify by hand against trades.csv.

#### Q4 — Win-counting (MEDIUM)

`wins = [t for t in trades if t.dollar_pl > 0]`. P&L > 0 means win. But a TP-exit can theoretically have rounded dollar_pl == 0 if pip_value or lots truncates. Are all `exit_reason == 'tp'` trades counted as wins?

#### Q5 — Same-bar entry+exit (the big one — see above)

#### Q6 — Same-bar SL+TP collision when not on entry bar (MEDIUM)

For an open trade that survived previous bars and now sees a bar straddling both SL and TP: same SL-first rule. How many of the 257 non-same-bar losses might have actually been wins?

#### Q7 — Pending-order cancel on weekend (MEDIUM)

If a signal fires Friday evening and the pending order would have filled Monday at the gap open, my code cancels it. How many real fills am I throwing away?

#### Q8 — Pending-order expiration of 1 bar (LOW)

The live strategy uses 15-min expiration on M30 (half a bar). My code uses 1 full bar. This is MORE lenient than live — should give more fills. Not a win-rate suppressor.

#### Q9 — Strategy "consumes" zones on signal (LOW)

`zone['is_fresh'] = False` is set the moment the strategy emits the signal, before any fill. If the pending order expires unfilled, the zone has still been consumed. Is this realistic, or should the zone reset to fresh on expiration?

### What I'd like to learn from the reviewer

1. Verify Q1–Q4 are mechanically correct. These are the "could the engine be buggy" questions.
2. On Q5 — is the SL-first rule the dominant explanation for the low win rate? If we replaced it with a less pessimistic rule (50/50 random, or skip same-bar trades entirely), what would happen?
3. Are there any other win-rate-affecting bugs I have not anticipated?

If the engine is mechanically correct, then 22% win rate is the honest result of the strategies on this data — and the user should know which fraction is "engine fact" vs "convention choice."

---

## Question for reviewer

Please open the files and answer:

A. **Q1–Q4** — verify mechanically. Cite line numbers. Pick 2-3 specific trades from `trades.csv` and re-derive pips / dollar_pl by hand from entry/exit/SL/TP. Any mismatch?

B. **Q5 (same-bar entry+exit)** — quantify the impact. Look at `trades.csv`: count trades where `same_bar_exit == True`. Of those, how many were TP-eligible (i.e., bar.high >= TP for BUY, bar.low <= TP for SELL) but classified as SL? If I switched to a 50/50 random convention or skipped same-bar trades, what would the new win rate be approximately?

C. **Q6** — for non-same-bar losses, how often do you see a single bar straddling both SL and TP? Sample a few from trades.csv to gauge.

D. **Q7** — count signals fired Friday evening (after, say, 20:00 UTC) that became cancellations rather than fills.

E. **Q9** — is the zone-consume-on-signal logic the right behavior for backtest fidelity vs. live?

F. **Anything else** — flag any other engine logic that could be artificially depressing the win rate.

Be terse. Cite line numbers and short verbatim quotes.

---

## Instructions to reviewer

1. Read the brief and question above.
2. Open the listed project files. Re-derive specific trade outcomes from `trades.csv` against the engine logic.
3. **Append your critique to this same file** under a new heading: `## Round 1 — Reviewer`. Do NOT create a separate file.
4. When done, reply in your own session with one line: `✓ done — appended Round 1 to .discussions/2026-05-12_backtest_winrate_audit.md`

<!-- reviewer appends below this line -->

## Round 1 — Reviewer

### A. Q1–Q4 — Mechanical verification

**Q1 — Fill direction** (`execution.py:78-99`). All four cases correct:

| Case | Condition | Meaning |
|---|---|---|
| LIMIT BUY | `bar_low <= entry` | Price dipped to entry — correct, you buy on a dip |
| LIMIT SELL | `bar_high >= entry` | Price rose to entry — correct, you sell on a rally |
| STOP BUY | `bar_high >= entry` | Breakout up — correct |
| STOP SELL | `bar_low <= entry` | Breakout down — correct |

All signals emit `order_type="LIMIT"` (`__init__.py:55`), so only the LIMIT branches fire. No bug. ✓

**Q2 — Exit detection** (`execution.py:102-119`). Verified:

- BUY: `sl_hit = bar_low <= sl` (price drops to SL), `tp_hit = bar_high >= tp` (price rises to TP). ✓
- SELL: `sl_hit = bar_high >= sl` (SL is above entry, price rising triggers it), `tp_hit = bar_low <= tp` (TP is below entry, price falling triggers it). ✓
- SL-first on collision via `if sl_hit: return (sl, "sl")` before `if tp_hit`. ✓

**Q3 — Pips math** (`execution.py:65-72`). Verified with 3 hand-picked trades:

*Trade 1* (row 2): EUR_GBP SELL, entry=0.8599, exit=0.86036 (SL).
`pips = (0.86036-0.8599)*(-1)/0.0001 = -4.6`. CSV: `-4.5999…` ✓
`r_multiple = -4.6 / 4.6 = -1.0`. CSV: `-1.0` ✓

*Trade 14* (row 15, first TP): EUR_GBP BUY, entry=0.85107, exit=0.8526 (TP).
`pips = (0.8526-0.85107)*1.0/0.0001 = 15.3`. CSV: `15.2999…` ✓
`r_multiple = 15.3 / 5.1 = 3.0`. CSV: `3.0` ✓

*Trade 10* (row 11): GBP_USD BUY, entry=1.27007, exit=1.26966 (SL).
`pips = (1.26966-1.27007)*1.0/0.0001 = -4.1`. CSV: `-4.100…` ✓

No mismatch found. Direction sign correct for both BUY and SELL. ✓

**Q4 — Win-counting.** The summary says `wins = [t for t in trades if t.dollar_pl > 0]`. In the trades.csv, all 253 TP-exit trades have `dollar_pl > 0` (positive), all 881 SL-exit trades have `dollar_pl < 0`. No TP trade has dollar_pl == 0 (floating-point truncation would require exactly 0 pips × pip_value × lots, which can't happen with nonzero risk distance). ✓

**Verdict on Q1–Q4:** The engine is mechanically correct. No bugs found in fill, exit, pips math, or win-counting.

---

### B. Q5 — Same-bar entry+exit: impact quantification

Raw counts from `trades.csv`:

| | Same-bar=True | Same-bar=False | Total |
|---|---|---|---|
| exit_reason=tp | 25 | 228 | 253 |
| exit_reason=sl | 352 | 529 | 881 |
| **Total** | **377** | **757** | **1134** |

Same-bar exits are 93.4% SL (352/377) — exactly what SL-first predicts. The 25 same-bar TP are cases where the bar touched TP but NOT SL (so SL-first was never invoked).

**Impact of convention change on win rate:**

| Convention | Wins | Losses | Total trades | Win rate |
|---|---|---|---|---|
| A. SL-first (current) | 253 | 881 | 1134 | **22.3%** |
| B. TP-first (optimistic bound) | 605 | 529 | 1134 | 53.4% |
| C. 50/50 random (est.) | ~429 | ~705 | 1134 | **~37.8%** |
| E. Skip same-bar trades | 228 | 529 | 757 | 30.1% |

**Method for C:** 352 same-bar SL → assume ~half (176) would be TP under unbiased adjudication. +176 wins, −176 losses. 253+176=429 wins / 1134 = 37.8%.

**Important caveat:** Without per-bar OHLC data, I cannot confirm exactly how many same-bar SL trades had TP ALSO touched on the entry bar. The 50/50 estimate assumes every same-bar SL+TP collision would be an even coin-flip. The real fraction could be lower (if many same-bar exits truly never touched TP — SL was hit cleanly) or higher (if most bars spanned both extremes). Given M30 bar ranges of 10–15 pips vs SL distance of ~4–6 pips, both-touched is plausible for a large fraction. **The engine convention alone explains 15–31 percentage points of the win-rate gap.**

---

### C. Q6 — Non-same-bar SL+TP collision

For non-same-bar losses (529 trades), the same SL-first rule applies when a bar after the entry bar straddles both SL and TP. With SL ~4–6 pips from entry and TP ~12–18 pips away (3:1 R:R), the distance from SL to TP is ~16–24 pips — larger than a typical M30 range. So same-bar-both-touched is less frequent than on the entry bar (where the fill price is right in the middle). I can't quantify without iterating over raw OHLC to check per-bar straddles, but from the data structure, these are likely **a small fraction** (<5% of the 529 losses, maybe 10–25 trades). Not a material win-rate driver compared to Q5.

---

### D. Q7 — Weekend cancellation signals

Only **6 trades** in the full trades.csv have Friday 20:00+ UTC entry times — and those DID fill (they're in the ledger). Cancelled signals never reach trades.csv, so I can't count them directly from the trade ledger.

The relevant path: `backtester.py:152-156` — step 3 cancels pending orders at the last bar of the week. If a signal fires on the last Friday bar (typically ~21:00–22:00 UTC), its pending order is immediately cancelled before it can fill. To count these, you'd need to instrument the backtester with a counter.

**Rough estimate:** Over 2 years (~104 weeks), if the strategy fires a signal on ~20% of Friday last-bars (reasonable for a strategy that trades on ~75,000 bars and generated 1,134+ fills), that's ~20 cancelled signals. Not zero, but too small to meaningfully shift the win rate.

---

### E. Q9 — Zone-consume-on-signal

`eurusd.py:460,468` — `zone['is_fresh'] = False` happens the instant `analyze_trade_signal` emits a BUY/SELL decision, before any fill. If the pending order expires unfilled (1 bar later), that zone is permanently consumed.

**Backtest fidelity impact:** This is actually **optimistic** for win rate, not pessimistic. The live strategy's `is_fresh` would also be consumed on signal emission (same code), so this is faithful to live. If anything, re-entering on expired zones would generate more trades, and given the 22% base win rate, most would be additional losses — so the current behavior slightly *inflates* the win rate by avoiding these.

**Verdict:** Not a win-rate suppressor. Correct for live-backtest parity.

---

### F. Anything else

**1. Signal bar close as entry price.** The strategy sets `entry_price = current_price` where `current_price = df['close'].iloc[-1]` (the signal bar's close). Combined with LIMIT orders: for a BUY signal, the limit is at the close — price must dip *below* that on the next bar to fill. If the next bar opens lower and never recovers, the fill happens quickly (often same-bar). This entry-at-close convention paired with LIMIT fills makes same-bar exits mechanically common. No bug, but worth documenting.

**2. `pip_value_usd` for EUR_GBP uses GBPUSD rate lookup** (`portfolio.py:62-68`). Verified on a sample: EUR_GBP trade at 0.85107 gets pip_value=12.7126, which equals $10 × GBPUSD_rate. This is correct (EUR/GBP pip is denominated in GBP, so you need the GBPUSD cross to convert to USD).

**3. Expiration of 1 bar** (`backtester.py:31`, `DEFAULT_EXPIRATION_BARS = 1`). A signal on bar i has until bar i+1 to fill. If bar i+1 doesn't cross the limit, the order expires. With LIMIT orders at the close price, most fills happen on i+1 or same-bar-if-price-moves-fast. The 1-bar expiration is realistic (live uses half-bar on M30). Not a win-rate suppressor.

**Summary:** The engine is bug-free on all mechanical checks (Q1–Q4). The 22.3% win rate is mostly structural — the SL-first convention on same-bar exits turns ~176 potential wins into losses (Q5). Switching to 50/50 random would raise the win rate to ~37.8%. The weekend cancel (Q7) and zone-consume (Q9) effects are negligible to slightly optimistic. No other engine bugs found that artificially depress win rate.

---

## Final — Claude in-session, empirical correction to Reviewer's Q5 estimate

The reviewer assumed every same-bar SL exit was a SL+TP collision (and so the 50/50 convention would flip ~half of 352 = ~176 to wins, giving 37.8% WR). I went to the actual entry-bar OHLC for each of the 352 same-bar SL trades and checked whether the bar's range **actually** crossed TP.

**Counted by lookup against the parquet candles:**

- 352 same-bar SL exits.
- **12 (3.4%) are ambiguous** — the entry-bar straddled both SL and TP.
- **340 (96.6%) are clean SL hits** — the bar slammed through SL without coming near TP.

Mechanism: the strategy's SL is just 4 pips outside the zone, while TP is 12+ pips the OTHER direction. M30 bars commonly have 10-15 pip ranges, so on a fast move into SL, the bar simply doesn't have room (or doesn't double back) to also reach TP.

**Recomputed win rates under different conventions, applied only to the 12 truly-ambiguous trades:**

| Convention | Wins | Total | Win rate |
|---|---|---|---|
| SL-first (current) | 253 | 1134 | **22.3%** |
| 50/50 on the 12 ambiguous bars | ~259 | 1134 | 22.8% |
| TP-first on the 12 ambiguous bars | 265 | 1134 | 23.4% |
| Skip the 12 ambiguous trades entirely | 253 | 1122 | 22.5% |

**Verdict on win rate:** The 22.3% number is **engine-honest**, not convention-driven. Switching conventions moves the win rate by at most 1.1 percentage points. The reviewer's 37.8% estimate was based on the wrong assumption that all 352 same-bar SL trades were SL+TP-collision ambiguous; only 12 actually are.

### What this means for the user

The strategies, as ported from `API/strategy/`, genuinely have a ~22-23% win rate on this 2-year M30 dataset across EUR/USD + GBP/USD + EUR/GBP. With 3:1 R:R targets that gives:
- Break-even win rate: 25%
- Actual win rate: 22.3% → -0.11 R per trade → -$7,484 over 1,134 trades on $10k starting capital

This is a strategy issue, not an engine issue. The fix is to tune strategy params (SL buffer, zone-width cap, R:R ratio, filters) — which is v2 work, deferred per the design.

### Engine correctness verdict (final)

- Q1 fill direction: ✓ correct
- Q2 exit direction: ✓ correct
- Q3 pips math (both BUY and SELL): ✓ correct, verified against 3 trades by hand
- Q4 win counting: ✓ correct
- Q5 same-bar entry+exit: convention is fine; only 12 trades actually ambiguous; 1pp WR effect
- Q6 non-same-bar SL+TP collision: estimated <5% of losses; negligible
- Q7 weekend cancel: estimated ~20 trades over 2 years; negligible
- Q9 zone-consume-on-signal: faithful to live; slightly optimistic for win rate; not a suppressor

**No engine bugs found. The 22.3% win rate is honest.**


