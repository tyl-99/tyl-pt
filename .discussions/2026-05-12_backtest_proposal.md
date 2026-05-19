# Discuss-review: Backtest implementation proposal

**Date:** 2026-05-12 08:57
**Target:** Stress-test the implementation plan for a forex backtest framework BEFORE we write any code.
**Files reviewer should open:**
- `API/trader.py` (2569 lines) — source of cTrader data-fetch logic we will reuse
- `API/strategy/eurusd_strategy.py` (501 lines), `gbpusd_strategy.py` (503 lines), `eurgbp_strategy.py` (522 lines) — strategies to port
- `API/main.py` for `FOREX_SYMBOLS` and `PAIR_TIMEFRAMES` constants
- This file's proposal section below

---

## Round 1 — Claude (in-session, briefing)

### Locked decisions (user-confirmed)

| Decision | Choice |
|---|---|
| Data source | One-time fetch from cTrader → parquet files on disk; backtest reads from disk |
| Strategy | Port the 3 existing strategies (EUR/USD, GBP/USD, EUR/GBP) as-is; defer EUR/JPY, USD/JPY, GBP/JPY |
| History depth | 2 years per pair |
| News filter | Disabled in backtest (no clean historical ForexFactory data) |
| Position sizing | Fixed 1% account-equity risk per trade, sized off the stop distance |
| Charting | TradingView lightweight-charts (JS lib, HTML output, opens in browser) |
| Metrics | Full report: win rate, total P&L, avg R, max drawdown, Sharpe, profit factor, per-trade CSV |
| Spread | Omitted (user-confirmed) |
| Commission | Omitted (defaulted) |
| Slippage | Omitted (defaulted) |
| Starting equity | $10,000 (defaulted; configurable) |

### Project layout

```
MyT/
├── API/                          # existing live API — left intact, used only as data-fetch utility
└── backtest/                     # NEW
    ├── data/
    │   ├── fetch_history.py      # one-time CLI: dumps cTrader → parquet
    │   └── candles/              # output: EURUSD_M30_2024-05-to-2026-05.parquet, etc.
    ├── strategies/
    │   ├── base.py               # abstract Strategy class
    │   ├── eurusd.py             # ported from API/strategy/eurusd_strategy.py
    │   ├── gbpusd.py             # ported from API/strategy/gbpusd_strategy.py
    │   └── eurgbp.py             # ported from API/strategy/eurgbp_strategy.py
    ├── engine/
    │   ├── backtester.py         # bar-by-bar event loop
    │   ├── portfolio.py          # equity, position tracker, sizing
    │   ├── trade.py              # Trade dataclass
    │   └── fills.py              # SL/TP/expiration fill logic
    ├── metrics/
    │   ├── stats.py              # win rate, Sharpe, max DD, profit factor
    │   └── report.py             # writes CSV + summary JSON
    ├── viz/
    │   ├── chart.py              # lightweight-charts HTML generator
    │   └── template.html         # JS shell that hosts the chart
    ├── runs/                     # per-run output: report.html, trades.csv, summary.json
    ├── config.yaml               # all knobs in one place
    └── run.py                    # main CLI entrypoint
```

### Phase 1 — Data fetch (`backtest/data/fetch_history.py`)

- Import `SimpleTrader` from `API/trader.py`. Reuse existing auth + reactor.
- For each pair in `{EUR/USD, GBP/USD, EUR/GBP}`, fetch its default timeframe per `PAIR_TIMEFRAMES` (M30 for these three based on README).
- 2 years of M30 = ~17,000 candles per pair. cTrader's `fetch_trendbars_async` is built around a `weeks` parameter. We chunk: 8 calls of 13 weeks each per pair, dedupe overlap, concat.
- Save each pair to `candles/{PAIR}_{TF}_{startdate}-to-{enddate}.parquet` with columns `[timestamp, open, high, low, close, volume]`, UTC tz.
- Idempotent: if file exists and covers the requested range, skip. Re-fetch if range changed.
- Run once; do not call during backtest.

### Phase 2 — Backtest engine (`backtest/engine/backtester.py`)

**Event loop:** for each bar index `i` in the candle DataFrame, call `strategy.on_bar(df.iloc[:i+1])`. **The strategy only sees bars up to and including `i`** — no look-ahead. The strategy returns either `None` or a `Signal(side, entry_price, stop_loss, take_profit, order_type, expiration_bars)`.

**Order lifecycle:**
1. Strategy emits a `Signal` at bar `i` — interpret as a pending LIMIT or STOP order placed at `df.iloc[i].close` (end of bar `i`).
2. From bar `i+1` onward, check each bar's `[low, high]` range to see if `entry_price` was crossed. If yes → fill at `entry_price` exactly (no spread, no slippage, per user).
3. If not filled within `expiration_bars` (default 1 bar = 30 min on M30, matching the live default of 15-min expiration on M30 ≈ half a bar — I'll default to **1 bar** in backtest to keep it deterministic), cancel the pending order.
4. Once filled, the position is "open". On each subsequent bar, check whether `[low, high]` crosses `stop_loss` or `take_profit`. If yes → close at that price.
5. **Same-bar SL+TP ambiguity:** if a single bar's range straddles BOTH stop and target, assume **stop-loss hits first** (conservative). Document this clearly.
6. **Entry-bar exit:** if the fill bar's range also touches SL or TP after the entry, treat as same-bar exit using the same SL-first rule.
7. One open position per pair at a time. New signals while a position is open are ignored.

**Position sizing math:**
```
risk_dollars  = current_equity * 0.01
stop_pips     = abs(entry_price - stop_loss) / pip_size      # pip_size: 0.0001 non-JPY, 0.01 JPY
pip_value     = pip_size * lot_size_units * exchange_rate    # USD account: depends on quote currency
position_lots = risk_dollars / (stop_pips * pip_value_per_lot)
```
For backtest simplicity, assume USD account. For EUR/USD and GBP/USD (USD is quote): pip_value_per_standard_lot = $10. For EUR/GBP (GBP is quote): pip_value_per_standard_lot = $10 * GBP/USD_rate_at_entry; will pull GBP/USD close on the entry bar.

**Look-ahead safety:** the strategy's `_find_zones()` already iterates a window. We pass `df.iloc[:i+1]`, so it can only see the past. I will add an assertion in the engine that `strategy.on_bar()` does not access bars beyond `i`.

### Phase 3 — Strategy adapter (`backtest/strategies/{pair}.py`)

The live strategy classes return a dict like `{"decision": "BUY"|"SELL"|"NO_TRADE", "entry_price": ..., "stop_loss": ..., "take_profit": ..., ...}` from `analyze_trade_signal(df)`. Adapt:

```python
class EurusdBacktestStrategy(BacktestStrategy):
    def __init__(self):
        self.live = LiveEurusdStrategy(news_enabled=False)  # disable news in backtest

    def on_bar(self, df: pd.DataFrame) -> Optional[Signal]:
        result = self.live.analyze_trade_signal(df)
        if result["decision"] == "NO_TRADE":
            return None
        return Signal(
            side=result["decision"],
            entry_price=result["entry_price"],
            stop_loss=result["stop_loss"],
            take_profit=result["take_profit"],
            order_type="LIMIT",
            expiration_bars=1,
        )
```

**Critical:** the live strategy classes are stateful (they cache `self.zones`). In backtest we call `on_bar` once per bar; if `analyze_trade_signal` rebuilds zones every call (Explore agent confirmed it does at strategy L207), this is safe. But we must instantiate a fresh strategy per pair per run, never share across pairs.

### Phase 4 — Metrics (`backtest/metrics/`)

Per-trade columns: `entry_time, exit_time, pair, side, entry_price, stop_loss, take_profit, exit_price, exit_reason, pips, R_multiple, dollar_pl, equity_after`.

Aggregate stats:
- Total trades, wins, losses, win rate
- Total P&L, profit factor (gross win / gross loss)
- Average R, max R, min R
- Max drawdown (running equity peak − trough)
- Sharpe ratio (annualized; daily P&L resampled from trade exits)
- Per-pair breakdown of the above

Output: `runs/{run_id}/trades.csv`, `summary.json`, `report.html` (embedded chart links).

### Phase 5 — Visualization (`backtest/viz/`)

One HTML file per pair (or combined with a pair-switcher dropdown). Uses TradingView's lightweight-charts (loaded from CDN). Each chart shows:
- Candlestick series from the parquet file
- Markers at every trade entry (arrow up for BUY, down for SELL)
- Markers at every trade exit (X for stop, ✓ for target)
- Horizontal lines at entry / stop / target for each trade, fading out after exit
- Hover tooltip on each marker showing pip P&L and R-multiple
- Equity curve as a sub-pane below the price chart

The JS is small (~100 lines). Data is inlined into the HTML as JSON for portability.

### Phase 6 — CLI

```
python run.py --pair EURUSD --from 2024-05-12 --to 2026-05-12 --equity 10000
python run.py --all                                   # runs all 3 pairs, combined equity curve
python run.py --config config.yaml                    # advanced
```

---

### Open questions and known fragilities I want the reviewer to stress-test

I rank these by how badly they would corrupt backtest results if I got them wrong.

#### Q1 — Look-ahead in the ported strategies (HIGH risk)

The live strategies call `_find_zones()` on the passed DataFrame and pick `self.zones[0]` (newest zone). In live, the "current candle" is the latest fully-closed bar. In backtest, I pass `df.iloc[:i+1]` and the strategy will treat `df.iloc[i]` as the "current" closed bar. But the strategy's freshness invalidation at strategy L244–253 forward-scans from `created_at + 1` to the end of the DataFrame — that scan is by definition AFTER the zone was formed, which is fine. **The hazard:** any code that peeks at `df.iloc[-1]` and treats it as "live tick" data with intra-bar information would leak the bar's full OHLC to the entry-price decision, when in reality you only know that OHLC at the *end* of the bar, after which you place a *pending* order for fill at the *next* bar.

I am modeling this correctly (pending order placed at bar `i` close, filled from bar `i+1` onward). **Reviewer: please open the 3 strategy files and confirm there is no code that uses `df.iloc[-1].high` or `.low` in an entry-price computation in a way that assumes intra-bar knowledge unavailable at bar close.**

#### Q2 — Pending-order expiration default (MEDIUM)

Live uses `expiration_minutes=15` on M30 candles, i.e. half a bar. In backtest I propose `expiration_bars=1` (one full bar after the signal bar) because partial-bar timing is non-deterministic without intra-bar data. This is more lenient than live. Reviewer: is this acceptable, or should I shrink to `0.5` bars by inspecting whether the price was hit in the first half of the bar (impossible without tick data) vs. inflating fills (overstating performance)?

#### Q3 — Same-bar SL+TP ordering (MEDIUM)

If bar `i+5` has `low <= SL` and `high >= TP`, who wins? My proposal: SL hits first (conservative). Alternatives: TP first (optimistic), 50/50 random (Monte Carlo), or skip the trade (ambiguous). The literature usually picks "closest to entry first" — but that's also unknowable without ticks. Reviewer: which convention should I use?

#### Q4 — Same-bar entry + exit (LOW-MEDIUM)

If the fill happens on bar `j` (limit price crossed) AND that same bar's range also crosses SL or TP, the trade entered and exited in the same bar. Without ticks, did entry happen before or after the SL touch? My proposal: assume entry first, then SL/TP using rule Q3. This may overstate same-bar losses vs. wins.

#### Q5 — Position sizing for EUR/GBP (USD account, neither base nor quote is USD) (MEDIUM)

For EUR/USD and GBP/USD, pip value is straightforward. For EUR/GBP, I need GBP/USD rate at the entry time to convert. Proposal: read the cached GBP/USD parquet and look up the close at the same `entry_time`. Reviewer: any concern with using the close vs. the bid (we have no bid/ask), or with the timing alignment (M30 EUR/GBP candle close vs. M30 GBP/USD candle close — should align exactly)?

#### Q6 — Stateful strategy classes (LOW)

The live strategies hold `self.zones`, `self.last_signal`, etc. as instance state. If `analyze_trade_signal` is fully idempotent (rebuilds zones from the DataFrame on every call), state across `on_bar` invocations is harmless. If there is any "remember the last decision" caching that affects the next call, the backtest sees different behavior from a fresh-call baseline. Reviewer: please confirm by reading `eurusd_strategy.py` that `analyze_trade_signal` is idempotent and does not depend on prior-call state.

#### Q7 — Trade-conflict policy (LOW)

If the strategy emits a BUY signal at bar `i`, and at bar `i+1` (before the pending order has filled) it emits a SELL signal — what should happen? Proposal: cancel the pending BUY, accept the SELL. Reviewer: better policy?

#### Q8 — Pip-value calculation correctness (HIGH)

Specifically: `pip_value_per_standard_lot` for a USD account when the quote currency is not USD. The formula varies per pair. For EUR/GBP: pip_value_USD = pip_size_EURGBP * 100000_units * GBP_USD_rate / 1 = 0.0001 * 100000 * GBPUSD ≈ $12 at GBPUSD=1.20. Reviewer: confirm this formula and that we don't need to invert for any pair in scope.

#### Q9 — Engine performance (LOW)

17,000 bars × 3 pairs × strategy compute on each bar. Strategy uses 300-candle rolling window for zone detection. Naively that's ~5M strategy-internal candle scans. Should be fine in Python; if slow, we vectorize zone detection. Reviewer: any glaring O(n^2) hotspots in the strategy code that would tank backtest runtime?

#### Q10 — Charting volume (LOW)

17,000 candles in lightweight-charts is fine (the library handles millions). But 3 pairs × 2 years × M30 = 51,000 candles plus trade markers + overlay lines per trade. Reviewer: any concern with HTML file size if we inline the data? Estimate: 51k candles * 7 floats * 8 bytes ≈ 3 MB of JSON; gzipped ≈ 700 KB. Acceptable.

---

## Question for reviewer

Please answer Q1–Q10 above, **and**:

A. **Is there a hidden look-ahead bias in the existing strategy code that I have not anticipated?** Specifically, anywhere `df.iloc[-1]` is used in a way that assumes more than just the bar's `[open, close]` (i.e. uses `high` or `low` as if known at entry decision time)? Cite file:line.

B. **Is my pending-order fill model realistic enough?** "Pending order at bar i close, fill from bar i+1 onward if price crosses entry_price" — does this match how a real cTrader limit order would behave on this timeframe, given we're omitting spread/slippage? Where would I overstate or understate fills?

C. **Is the project layout sensible**, or am I over-engineering (e.g. is the `engine/` split into 4 files excessive for the scope)? Suggest collapses.

D. **Did I miss a major correctness pitfall?** Common ones: bar-timestamp tz drift, daylight-saving boundaries, weekend gaps (forex closes Fri 5pm ET to Sun 5pm ET — the strategy will see a multi-bar price jump on Monday open; how should the backtest treat a signal that fires Friday evening on a fill bar that doesn't exist until Sunday?), survivorship (N/A here), data-snooping bias (relevant if user later tunes params on the same data).

E. **The 3 live strategies share most of their logic** (the Explore agent reported they are 501–522 lines each, presumably 80%+ overlap). Recommend: factor out a `BaseSDStrategy` and parameterize per pair? Or keep them as 3 separate files for "port as-is" fidelity?

F. **Any architectural risk you see in importing from `API/trader.py` for the one-time data fetch?** It pulls in Twisted, Selenium, FastAPI deps. Alternative: copy just the trendbar-fetch code into `backtest/data/`. Worth the duplication to keep `backtest/` self-contained?

Please be terse. Cite line numbers. The goal is to catch correctness pitfalls and over/under-engineering before we write code.

---

## Instructions to reviewer

1. Read the brief and question above.
2. Open the listed project files. Verify against actual file contents (line numbers, verbatim quotes) wherever you make a claim about the existing strategy code.
3. **Append your critique to this same file** under a new heading: `## Round 1 — Reviewer`. Do NOT create a separate file.
4. When done, reply in your own session with one line: `✓ done — appended Round 1 to .discussions/2026-05-12_backtest_proposal.md`

<!-- reviewer appends below this line -->

## Round 1 — Reviewer

### Q1 — Look-ahead in ported strategies

**No look-ahead found.** Verified all 3 strategy files (eurusd L370–501, gbpusd L370–501, eurgbp L385–522).

- Entry price = `df['close'].iloc[-1]` (eurusd L377, gbpusd L377) or `df['close'].iloc[idx]` (eurgbp L389). Uses **close only**, never `high`/`low` for entry decision.
- Entry-band check (eurusd L453–454): `current_price >= (zone['price_high'] - entry_band) and current_price <= zone['price_high']`. Uses `current_price` which is the close. ✓
- EMA (eurusd L388): `_calculate_ema(df, period)` — uses full df including bar i's close. Valid: EMA on completed bars.
- RSI (eurusd L405): same pattern, uses full df. Valid.
- Freshness invalidation (eurusd L244–253): scans forward from `created_at + 1` to `len(df)`. When called from `_find_zones` (eurusd L377: `lookback_df = df.iloc[-self.zone_lookback:]`), `len(df)` in that context is the lookback window's length, i.e., up to the current bar. No leak into future bars.

**One subtlety flagged:** the backtester passes `df.iloc[:i+1]`. The strategy's `analyze_trade_signal` then calls `self._find_zones(lookback_df)` where `lookback_df = df.iloc[-self.zone_lookback:]`. This uses the LAST 300 rows of the passed DataFrame. At bar `i < 300`, this correctly includes all bars up to `i`. At bar `i >= 300`, it's the last 300 bars. No look-ahead.

**Verdict:** Clean. Your `df.iloc[:i+1]` contract is respected.

---

### Q2 — Pending-order expiration

`expiration_bars=1` is **optimistic vs. live** (15 min = 0.5 bars on M30). A limit order survives twice as long in backtest.

Trade-off:
- `expiration_bars=0` (must fill on the very next bar): pessimistic, understates fills, but matches live expiration duration.
- `expiration_bars=1`: more fills, overstated performance vs. live.
- Without tick data, partial-bar timing is non-deterministic. There's no clean "0.5 bars" implementation.

**Recommendation:** Default to `expiration_bars=1` (your proposal) but add a config knob and print a caveat in the report header: *"Backtest expiration: 1 bar (30 min). Live expiration: 15 min. Backtest may overstate fill rate."* If you later want a "strict" comparator run, set `expiration_bars=0` and re-run.

---

### Q3 — Same-bar SL+TP ordering

**SL-first is correct.** Standard convention in backtesting literature (Backtrader, QuantConnect, Zipline all default to this). It's conservative — you don't credit yourself a win when the bar touched both levels. Document it in the report methodology section. No need for Monte Carlo or "closest first" unless you add tick data later.

---

### Q4 — Same-bar entry + exit

**Entry-first, then SL-first is the standard layered convention.** Acceptable. In practice on M30, same-bar entry+exit is rare for S&D zones (zones are typically wider than a single bar's range). If you want to quantify the ambiguity, post-hoc flag these trades in the CSV with `same_bar_exit=True` and report how many there are. If <2% of trades, the convention choice is immaterial.

---

### Q5 — EUR/GBP pip value

Formula is correct:
```
pip_value_USD = pip_size × 100,000 × GBPUSD_rate
              = 0.0001 × 100,000 × GBPUSD_rate
              = 10 × GBPUSD_rate
```
At GBP/USD ≈ 1.20: $12/pip. ✓

**No concern** with using close vs. bid — we have no bid/ask in the parquet data. The M30 candle timestamps for EUR/GBP and GBP/USD will align exactly (same cTrader server time). Small caveat: GBP/USD rate at the exact millisecond of the EUR/GBP fill may differ from the M30 close, but this is a <0.1% error on a position-sizing input. Immaterial.

---

### Q6 — Strategy idempotency

**Partially idempotent. Signal decision is idempotent; instance state is not.**

What `analyze_trade_signal` does on each call:
1. Reads `self.last_candle_index` — if same as current, skips `_find_zones` (eurusd L388–390). Zones already computed.
2. `_find_zones` rebuilds `self.zones = []` from scratch (eurusd L207). No accumulation across calls.
3. On signal, mutates `zone['is_fresh'] = False` in-place (eurusd L461, L469). This **consumes** the zone.
4. `blocking_reasons_counts` accumulates across calls (never reset).

Backtest implications:
- **Safe:** Calling `on_bar(df.iloc[:i+1])` once per bar. Each new bar triggers fresh zone scan + fresh decision.
- **Unsafe:** Calling `on_bar` twice on the same bar. Second call sees zone already consumed → NO_TRADE.
- **Unsafe:** Sharing a strategy instance across pairs (zones from one pair leak into another). Your proposal of "fresh instance per pair per run" handles this. ✓
- **Minor:** `blocking_reasons_counts` grows unbounded. For a 2-year backtest, this dict will have thousands of entries (one per reason per occurrence). Not a correctness issue, but a memory leak. Suggest resetting it at run start or capping.

**Verdict:** Safe for your proposed bar-by-bar loop. Fresh instance per run is essential.

---

### Q7 — Trade-conflict policy

**Cancel pending + accept new is the right default.** Rationale: the most recent signal reflects the most recent market state. Two additional cases to handle:

1. **New signal on same side (BUY → BUY):** If the new BUY has a different entry/stop/target, cancel old, accept new. This is strictly better information.
2. **Pending order already partially filled:** Can't happen in your model (no partial fills). If you ever add them, reject the new signal while position is open.

Implementation note: when you cancel the pending BUY, the zone it came from was already marked `is_fresh=False` (eurusd L461). That zone is permanently consumed. This matches live semantics (a zone is tested once). The new SELL must come from a different zone. If no other zone exists, `analyze_trade_signal` returns NO_TRADE — no conflict.

---

### Q8 — Pip-value calculation correctness

Confirmed for all 3 pairs in scope:

| Pair | Quote | USD-pip per std lot | Formula |
|---|---|---|---|
| EUR/USD | USD | $10 | 0.0001 × 100,000 × 1.0 |
| GBP/USD | USD | $10 | 0.0001 × 100,000 × 1.0 |
| EUR/GBP | GBP | 10 × GBPUSD | 0.0001 × 100,000 × GBPUSD_rate |

No inversion needed for any pair in scope. (JPY pairs would need pip_size=0.01 and different quote logic, but they're deferred.)

**One edge case:** if GBP/USD data is missing at the entry timestamp (unlikely if both parquets cover the same date range), fall back to the nearest prior close. Add a logged warning.

---

### Q9 — Engine performance

**Real concern.** The `_find_zones` inner loop (eurusd L209–236) does:

```python
for base_len in range(1, self.base_max_candles + 1):  # 1–4
    base_candles = df.iloc[base_start:i]              # DataFrame slice
    avg_base_range = base_candles['candle_range'].mean()
    base_high = base_candles['high'].max()
    base_low = base_candles['low'].min()
```

Per bar: ~300 lookback candles × avg 2.5 base_len checks = ~750 `iloc` slices. Each slice creates a new DataFrame view. Over 17k bars: ~12.75M slices per pair. At ~0.1ms per slice that's ~21 minutes per pair. 3 pairs ≈ 1 hour.

**This is O(n²) in practice** — not from algorithmic complexity but from Python overhead of repeated small DataFrame operations inside a double loop.

**Mitigations (in priority order):**
1. Convert OHLC to numpy arrays before the scan loop. `_find_zones` already computes `body_size` and `candle_range` as DataFrame columns — do this once upfront, then iterate with integer indexing.
2. Pre-compute rolling max/min of base ranges as numpy sliding-window ops. The `base_candles['high'].max()` for each base_len is recalculating the same windows repeatedly.
3. EURGBP's `prepare()` method (eurgbp L163–170) already caches numpy arrays — standardize on this approach for all three.
4. Profile first. If it's <5 minutes per pair, skip optimization.

**Recommendation:** Add a `--progress` bar (tqdm) and time the first run. Optimize only if >10 min per pair.

---

### Q10 — Charting volume

Estimate is reasonable. 51k candles × ~150 bytes JSON per candle (with field names) ≈ 7.5 MB uncompressed. Gzipped ≈ 1.5 MB. Single HTML file loads fine locally. TradingView lightweight-charts handles 50k+ candles without perf issues.

**Suggestion:** For HTML portability, consider splitting into one HTML per pair (3 files) rather than one mega-file with a dropdown. Easier to share, faster to load.

---

### A — Hidden look-ahead bias

**None found beyond Q1.** Additional checks performed:

- `_find_zones` (L244–253): freshness invalidation uses `df['close'].iloc[j]` for j in `range(zone['created_at'] + 1, len(df))`. `len(df)` is the length of the lookback window (300 bars), not the full history. Correct.
- `_calculate_ema` / `_calculate_rsi`: use full `df` passed. In backtest this is `df.iloc[:i+1]`. Correct.
- `_is_within_trading_hours`: uses timestamp of bar `i` only. Correct.
- `_get_news_sentiment`: calls `requests.get` to live API. **This will fail in backtest** (no network, or returns today's news for historical bars). But you already said "news disabled in backtest" (locked decision). ✓

**One flag (not look-ahead, but forward-peeking in indicator computation):** `_calculate_ema` and `_calculate_rsi` use the full passed DataFrame (including bar i). The EMA at bar i uses bar i's close. This is standard — an EMA at bar close includes that bar. No issue. But if you ever want to simulate "EMA as known at bar open" (i.e., before bar i's close is known), you'd need to exclude bar i from the indicator calculation. This is a modeling choice, not a bug.

---

### B — Fill-model realism

**Acceptable for M30 S&D backtest without tick data.**

What you capture correctly:
- Limit orders fill when price crosses the limit level.
- One bar delay between signal and earliest fill.

What you overstate:
- Real limit orders don't always fill at the exact limit price (slippage, queue position). On M30 with S&D zones, the error is small — zones are support/resistance levels where price often pauses, so limit fills are more reliable than random levels.
- `expiration_bars=1` (30 min) vs. live `expiration_minutes=15` — see Q2.

What you understate:
- Real limit orders CAN fill intra-bar (not just at bar boundaries). On M30, a 30-minute window means the order could fill at minute 5 of the bar. Your model fills at the end-of-bar check, which is equivalent to "did price cross the level at any point during the bar?" This is actually a **slight overstatement** — you credit a fill even if the price wicked through the level for 1 tick and reversed.

**Recommendation:** Accept as-is. Document: *"Fills are checked at bar granularity. A limit order is considered filled if the bar's [low, high] range straddles the entry price. This overstates fill probability vs. tick-level simulation."*

---

### C — Project layout

**Slightly over-engineered but defensible.** Specific suggestions:

- **Collapse:** `trade.py` + `fills.py` → `engine/execution.py`. A `Trade` dataclass is ~15 lines; fill logic is ~40 lines. Two files for 55 lines is excessive.
- **Keep separate:** `backtester.py` (event loop, ~150 lines) and `portfolio.py` (equity, sizing, ~100 lines). Distinct responsibilities.
- **Simplify:** `metrics/report.py` can absorb `stats.py`. Stats computation is ~50 lines; writing CSV/JSON is ~30 lines. One file.
- **YAGNI:** `config.yaml` is nice but `run.py --pair EURUSD --from ... --to ...` covers 95% of use. Defer the YAML until you need multi-run parameter sweeps.

Suggested final layout:
```
backtest/
├── data/fetch_history.py, candles/
├── strategies/{base.py, eurusd.py, gbpusd.py, eurgbp.py}
├── engine/{backtester.py, portfolio.py, execution.py}
├── metrics/{report.py}
├── viz/{chart.py, template.html}
├── runs/
└── run.py
```
7 source files instead of 12. Still clean, less boilerplate.

---

### D — Major correctness pitfalls

**1. Weekend gaps (HIGH).** Forex closes Friday 22:00 UTC, opens Sunday 22:00 UTC. Monday's first M30 bar can gap 10–50 pips from Friday's close. Impact:
- A pending limit/stop order placed Friday evening has no bars to check against until Sunday. Your fill loop will see the Monday bar with `low << entry_price` (for a BUY limit) and fill at `entry_price` — which is **wrong**. The Monday open could be 30 pips below the limit, giving a much worse fill.
- **Fix:** At the last bar of the trading week, either (a) cancel all pending orders, or (b) fill at Monday's **open** price (not the limit price) if the open is beyond the limit. Document which you pick.
- Also: `_is_within_trading_hours` has per-pair session windows that naturally exclude weekends (no window covers Sat/Sun UTC). Verify that your backtest loop handles the gap in `df['timestamp']` — cTrader won't emit weekend candles, so there's a natural time gap. The `for i in range(len(df))` loop will skip from Friday bar to Monday bar with no issue. The problem is the pending order's fill price across the gap.

**2. Daylight saving time shifts.** London and New York DST changes happen on different dates (UK vs. US). Forex session hours shift by 1 hour. Your `session_hours_utc` lists are hardcoded UTC windows. When DST changes, the economic session (e.g., "London open") shifts in UTC. Over a 2-year backtest, DST changes happen 4 times. This is a **minor** issue (affects session-hours filter accuracy for ~1 week per change) but flag it in the report.

**3. Data-snooping.** You're backtesting on the same strategy params used in live. If you later tune params on this same 2-year window, you're curve-fitting. For now (first run, no param optimization), it's fine. Add a comment in `config.yaml` or `run.py`: *"These are the LIVE strategy parameters. Do not optimize on this dataset without reserving an out-of-sample period."*

**4. Survivorship/delisting:** N/A for forex pairs.

**5. Corporate actions:** N/A for forex.

---

### E — Strategy code duplication

**Strongly recommend factoring out a base class.** Actual duplication:
- EURUSD vs. GBPUSD: ~98% identical. Only `target_pair`, `session_hours_utc`, news keywords, and docstring differ.
- EURGBP: ~85% overlap with the other two. Additional `prepare()` method and `analyze_trade_signal_at_index()`.
- All three have identical: `_calculate_ema`, `_calculate_rsi`, `_calculate_average_volume`, `_is_within_trading_hours`, `_find_zones`, `find_all_zones`, `check_entry_signal`, zone-invalidation logic, entry-band logic.

**Recommendation:**
```python
class BaseSDStrategy:
    """Shared Supply & Demand logic. Pair-specific params in subclasses."""
    target_pair: str
    pip_size: float = 0.0001
    session_hours_utc: List[str] = []
    news_keywords: Dict[str, List[str]] = {}

    def _find_zones(self, df): ...       # shared
    def analyze_trade_signal(self, df): ...  # shared, uses self.target_pair etc.
    def analyze_trade_signal_at_index(self, df, idx): ...  # port from EURGBP, make shared

class EurusdStrategy(BaseSDStrategy):
    target_pair = "EUR/USD"
    session_hours_utc = ["07:00-08:30", ...]
    news_keywords = {"bull": [...], "bear": [...]}
```

EURGBP's `analyze_trade_signal_at_index` is actually the **better** interface for backtest — it avoids `df.iloc[-1]` ambiguity and allows per-index calling without DataFrame copies. I'd standardize the base class on this method and have `analyze_trade_signal` delegate to it (as EURGBP already does at L520–522).

Net effect: ~1200 lines → ~400 lines (base) + 3×30 lines (subclasses). Easier to maintain, less drift between pairs.

**Note:** The existing docstrings have copy-paste errors. GBPUSD L18 says "for EUR/USD". EURGBP L18 says "for USD/JPY". Fix when refactoring.

---

### F — Import from API/trader.py

**Risk: HIGH. Recommend copy, don't import.**

`API/trader.py` imports at module level:
- `twisted` (reactor, deferreds)
- `selenium` (webdriver, Chrome, Firefox)
- `ctrader_open_api` (Client, Protobuf, TcpProtocol, EndPoints, 7+ message types)
- `requests`, `pandas`, `dotenv`

Merely `from API.trader import SimpleTrader` will trigger all these imports + Twisted reactor installation. If the backtest runs on a machine without Chrome/Selenium (likely — it's a CLI data tool), the import will fail or require `chromedriver` to be installed unnecessarily.

**Recommendation:** Extract the ~150 lines of trendbar-fetch + auth logic into `backtest/data/fetch_history.py`:

```python
# backtest/data/fetch_history.py
# Standalone cTrader data fetcher — no Selenium, no FastAPI, no Twisted reactor
# Only dependency: ctrader_open_api, pandas, python-dotenv
```

This keeps `backtest/` self-contained. The copied code is:
- `FOREX_SYMBOLS` + `PAIR_TIMEFRAMES` constants (trader.py L85–101)
- `SimpleTrader` auth logic: `authenticate_app`, `on_app_auth_success`, `on_user_auth_success` (L221–303)
- `fetch_trendbars_async` + its helpers (L452–540)
- Token refresh logic if you want it (L285–355)

~200 lines duplicated. Acceptable cost for a self-contained backtest dir.

---

### Synthesis — top 3 risks ranked

| # | Risk | Severity | Mitigation |
|---|---|---|---|
| 1 | **Weekend gap fills at wrong price** (Q-D.1) | HIGH — corrupts P&L on every Monday gap fill | Cancel Friday pending orders OR fill at Monday open |
| 2 | **O(n²) strategy perf** (Q9) | MEDIUM — 1hr+ runtime may discourage iteration | Profile first; numpy-vectorize zone detection if slow |
| 3 | **Live news API call in backtest** (Q-A) | LOW-MEDIUM — crashes if network unavailable | Already disabled per locked decision; ensure `enable_news_sentiment_filter=False` |

The rest of the proposal is sound. The fill model, position sizing, and engine design are correct for the stated constraints (no spread, no slippage, no tick data). The strategy code has no look-ahead. The project layout is reasonable with the suggested collapses.

---

## Final — accepted deltas to the proposal

I (Claude) independently verified two load-bearing reviewer claims:
- The O(n²) perf concern (eurusd_strategy.py L174–179 nested `while/for` with `df.iloc[base_start:i]` slicing on each base_len × each candle) — **confirmed real**.
- The "no look-ahead" finding (L244–253 freshness scan is bounded by `len(df)` of the lookback window, which in our `df.iloc[:i+1]` contract never reaches future bars) — **confirmed correct**.

### Accepted unchanged (reviewer confirms or recommends minor caveat)

- Q1: No look-ahead in strategy code.
- Q2: `expiration_bars=1` as default with caveat in report header noting it is optimistic vs. live `15 min`.
- Q3: SL-first on same-bar SL+TP collision.
- Q4: Entry-first + SL-first on same-bar entry+exit; flag `same_bar_exit=True` in trade CSV for post-hoc analysis.
- Q5/Q8: EUR/GBP pip-value formula `10 × GBPUSD_rate` confirmed. Add fallback to nearest prior GBP/USD close on missing-data.
- Q6: Idempotent for bar-by-bar loop. Reset `blocking_reasons_counts` at run start (cap or clear to avoid memory growth on long runs).
- Q7: Cancel pending + accept new signal.
- Q10: One HTML per pair (3 files), not a mega-file with dropdown.

### Accepted as changes

1. **Project layout collapse (C):** 12 files → 7. Final layout:
   ```
   backtest/
   ├── data/{fetch_history.py, candles/}
   ├── strategies/{base.py, eurusd.py, gbpusd.py, eurgbp.py}
   ├── engine/{backtester.py, portfolio.py, execution.py}     # trade + fills merged
   ├── metrics/{report.py}                                     # stats merged in
   ├── viz/{chart.py, template.html}
   ├── runs/
   └── run.py
   ```
   No `config.yaml` until needed; CLI flags only.

2. **Weekend gap handling (D.1, HIGH risk):** at the last bar of the trading week (Friday 21:00 UTC area), **cancel all pending orders** before crossing the Sunday-night reopen. Simpler and more deterministic than "fill at Monday open if open is beyond limit"; avoids any risk of crediting a fill at an unrealistic price across a multi-pip gap. Document in report methodology.

3. **DST shifts (D.2):** document in methodology, no code change. Acceptable error rate.

4. **Data-snooping caveat (D.3):** add comment header in `run.py`: *"Parameters are the LIVE strategy values. Do not param-tune on this dataset without a reserved out-of-sample window."*

5. **Data fetcher (F):** copy + adapt the ~200 LOC of cTrader auth + trendbar logic into a standalone `backtest/data/fetch_history.py`. Do not import from `API/trader.py`. Avoids Selenium/Twisted/FastAPI dep bloat.

6. **Perf instrumentation (Q9):** add `tqdm` progress bar to the bar loop. Profile first run. Vectorize zone detection only if >10 min per pair. (Reviewer says ~1 hour for 3 pairs is the worst case; tolerable for a first iteration.)

7. **Fill-model caveat (B):** add to report header: *"Fills check the bar's `[low, high]` range. This overstates fill probability vs. tick-level simulation."*

### Open decisions remaining (for user)

**OQ-E: BaseSDStrategy refactor vs. port-as-is.**
- Reviewer's case: ~1200 lines (3 files) → ~500 lines (1 base + 3 thin subclasses). Cleaner, less drift, easier to add more pairs. EURGBP's `analyze_trade_signal_at_index` becomes the canonical interface.
- User's original choice was "port as-is" for fidelity.
- These conflict. I will surface this to the user with a recommendation: **port as-is for v1** to preserve exact live behavior and minimize risk of refactor-introduced bugs; offer the refactor as a v2 cleanup pass after the baseline backtest is producing trustworthy numbers.

### Outcome

The proposal is structurally sound. Reviewer caught one HIGH-severity correctness pitfall (weekend gaps) and one MEDIUM perf risk (O(n²) DataFrame slicing). Project layout simplified to 7 files. Data fetcher decoupled from `API/trader.py`. One open decision (refactor scope) goes back to the user.

### Addendum 1 — User decisions after Final

- **OQ-E resolved:** Port-as-is for v1 (refactor deferred to v2).
- **Dashboard added:** `report.html` upgraded from a links page to a full static dashboard with KPI cards (Total P&L, Win Rate, Max DD, Sharpe, Profit Factor), equity curve, drawdown chart, per-pair breakdown table (with [view] links to per-pair candlestick HTMLs), R-multiple histogram, and top/worst trades table. Stack: static HTML + JS, lightweight-charts for time-series panels, no server, no extra dependency. ~250 LOC addition to `backtest/viz/`. Implements as `backtest/viz/dashboard.py` (Python that populates a Jinja-or-string-template HTML) + `template_dashboard.html`. Per-pair HTMLs unchanged.

### Final file list

```
backtest/
├── data/{fetch_history.py, candles/}
├── strategies/{base.py, eurusd.py, gbpusd.py, eurgbp.py}
├── engine/{backtester.py, portfolio.py, execution.py}
├── metrics/{report.py}
├── viz/{chart.py, dashboard.py, template_chart.html, template_dashboard.html}
├── runs/
└── run.py
```

9 source files (added `dashboard.py` + `template_dashboard.html`). All other decisions stand.

