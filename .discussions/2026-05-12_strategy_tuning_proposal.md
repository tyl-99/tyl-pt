# Discuss-review: Propose a profitable strategy config from the data we have

**Date:** 2026-05-12 13:32
**Target:** Pick one strategy parameter set that has a credible chance of being profitable on the full 2-year backtest, before we run it. Critique the proposal, refine the choices, then I run.
**Constraints:** Only parameters that the existing CLI flags expose (or that I add a flag for in this session). No new strategy code — v2 refactor is deferred. Strategy class is unchanged.
**Files reviewer should open:**
- `backtest/strategies/eurusd.py` — strategy logic to sanity-check parameter effects (gbpusd/eurgbp are near-identical)
- `backtest/runs/2026-05-12_full/summary.json` — baseline numbers
- `backtest/runs/2026-05-12_full/trades.csv` — bar-hold survival profile (referenced below)
- `backtest/runs/index.html` — the four tuning runs already done

---

## Round 1 — Claude (in-session, briefing)

### What the existing runs already tell us

| Run | R:R | SL buf | RSI | Trades | WR | P&L | PF |
|---|---|---|---|---|---|---|---|
| full (baseline, 2yr) | 3.0 | 4 pips | 25/75 | 1134 | 22.3% | -$7,484 | 0.84 |
| rr2 (6mo, R:R=2.0) | 2.0 | 4 pips | 25/75 | 289 | 31.1% | -$1,940 | 0.90 |
| slbuf8 (6mo, SL=8) | 3.0 | 8 pips | 25/75 | 218 | 25.7% | **+$346** | **1.02** |
| rsi70_30 (6mo) | 3.0 | 4 pips | 30/70 | 258 | 20.5% | -$3,866 | 0.79 |

Findings:
- Widening SL from 4 → 8 pips already crosses break-even on 6 months.
- Lowering R:R from 3 → 2 modestly improved WR but PF still <1.
- Tightening RSI bands (30/70 vs 25/75) made things worse — more bad trades let through.

### Data signal that motivates a bigger move

I computed M30 bar-range distributions for the three pairs:

| Pair | Median range (pips) | Mean | p90 | p99 |
|---|---|---|---|---|
| EUR/USD | 7.6 | 9.5 | 17.4 | 37.5 |
| GBP/USD | 9.5 | 11.4 | 20.4 | 41.6 |
| EUR/GBP | 4.1 | 5.0 | 9.0 | 18.2 |

The strategy's default 4-pip SL buffer is **below the median bar range** for EUR/USD and GBP/USD. Once the LIMIT fills, the same bar typically has enough range left to slam through the SL — by design. EUR/GBP is the only pair where 4 pips is above the median.

Then the survival profile of the 1,134 baseline trades, grouped by bars-held between fill and exit:

| Bars held | N trades | Win rate | Avg R |
|---|---|---|---|
| **0 (same-bar)** | **377** | **6.6%** | **−0.73** |
| 1 | 174 | 17.8% | −0.29 |
| 2 | 109 | 24.8% | −0.01 |
| 3 | 65 | 26.2% | +0.05 |
| 4 | 73 | 27.4% | +0.10 |
| **5** | **43** | **39.5%** | **+0.58** |
| **6-9** | 109 | 22-59% | mixed positive |
| 8 | 22 | **59.1%** | **+1.36** |
| 9 | 19 | **57.9%** | **+1.32** |

The strategy edge **does exist**, but is concentrated in trades that survive past bar 4. Trades that die on the entry bar are essentially random noise — 6.6% WR means worse than coin flip even on 3R targets. If we can keep trades alive longer (wider SL), we let the edge express.

### Proposed config to test

**Strategy-v2-candidate A** (single config to run):

```
--sl-buffer 12       # 3x the default; clears median bar range on EUR/USD + GBP/USD
--rr 2.0             # Need 33% WR to break even. The bars-held >=5 group is at 39%+.
--zone-width-max 35  # default 25; allows slightly wider zones; widening SL doesn't
                     # help much if zones are tiny (forces entries on noise bases)
```

That is the only set I want to propose for the first run. All other parameters left at strategy defaults. Reasoning per parameter:

- **sl_buffer 12 pips:** wider than EUR/USD median (7.6) and GBP/USD median (9.5). For EUR/GBP it is over-large (4.1 median) and will reduce position size since risk-per-trade is bigger, but should still survive bar 0 cleanly. Expected effect: same-bar SL hits drop from 33% of trades to <10%.
- **rr 2.0:** with the wider SL, TP distance is also wider (e.g., 24 pips for a 12-pip risk). Lower R:R increases the achievable WR and reduces the long-tail need for very-good entries. Break-even WR moves from 25% (at R:R=3) to 33% (at R:R=2).
- **zone_width_max 35 pips:** the strategy currently filters out zones wider than 25 pips. With a 12-pip SL outside the zone edge, a 25-pip zone gives a risk distance from entry of (entry-band-from-edge + zone_width + buffer) ≈ 25 pips. A 35-pip zone gives ≈ 35 pips. Wider zones tend to be more significant levels with stronger reactions; the 25 cap may be excluding the best setups. The trade-off is fewer setups overall.

### What I'm NOT proposing yet, and why

- **EMA trend filter** — would need to add `--ema-periods` to CLI. It is a clean idea (only trade with-trend zones) but adds complexity AND `ema_periods` is a list type that is awkward as a CLI flag. Defer to round 2 if config A doesn't pop.
- **Session-hours filter** — already enabled-with-defaults in the strategy code but `enable_session_hours_filter=False` by default. The defaults look reasonable but I have no analysis showing time-of-day matters. Defer.
- **Volume filter** — defaults exist but the M30 volume from OANDA mid-price candles is tick-count, not actual contract volume; questionable signal. Defer.
- **Different timeframe** (H1, H4) — would need a fresh OANDA fetch; different ballgame, defer.
- **Increase zone_lookback (default 300)** — more bars means older zones eligible; older zones are usually weaker, so probably hurts. Leave alone.

### Hypothesis

With config A applied to the full 2 years across all 3 pairs:

- Total trades: 500-800 (lower than baseline's 1,134 because zone_width_max=35 allows fewer setups AND wider SL means bigger position-sizing → faster equity changes per trade, and the 1% risk cap means we may skip some trades).
- Win rate: 33-40%.
- P&L: positive on at least 2 of 3 pairs; total +$1k to +$5k on $10k starting equity.
- Profit factor: 1.1 to 1.4.
- Max drawdown: 15-25% (worse than I'd like, but acceptable for a first acceptable strategy).

If the result lands in this range, I'd call it "good enough as a starting point" per user's framing. We then iterate from there (EMA filter, session filter, etc.) in subsequent runs.

If P&L is still negative, the strategy structure (zone entries with R:R targets at this timeframe) may simply not have edge on this period; we'd then propose either a different timeframe or a different strategy concept.

---

## Question for reviewer

A. **Sanity-check the parameter justifications.** Is the bar-range-vs-SL argument sound? Anything I'm missing about how `sl_buffer_pips` interacts with the rest of the strategy (e.g., does widening the SL also shift the TP in a way that hurts more than helps)?

B. **`zone_width_max 35` — too wide?** Open `eurusd.py` and look at how zone_width is computed (around line 196-200). Does allowing wider zones risk lower-quality bases, or do wider zones reliably mark bigger levels?

C. **Position sizing concern.** With 1% equity risk and a 12-pip SL, on EUR/USD the position size is ~$83/pip ≈ 0.83 lots per trade. Is this within sane ranges? (Live default for these strategies seems to expect smaller positions.)

D. **R:R 2.0 vs 1.5.** The trade-survival table shows bars-held=5-9 hitting 40-60% WR. At R:R 1.5 the break-even WR is 40%. Should I propose R:R 1.5 instead of 2.0 for a higher-likelihood-of-profit first run? Or do you think 2.0 is the sweet spot?

E. **Anything you'd add or remove** from config A before I burn a backtest run on it?

F. **Alternative config to also run in parallel?** I'd run one config now and iterate based on results. But if you have a strong second hypothesis worth testing in the same round (e.g., "also run sl=8/rr=1.5 as a control"), say so.

Be terse. Cite line numbers from the strategy file when challenging a parameter choice.

---

## Instructions to reviewer

1. Read the brief and questions above.
2. Open the listed project files. Pull a few specific trades from `trades.csv` if you want to test the bar-range claim.
3. **Append your critique to this same file** under a new heading: `## Round 1 — Reviewer`. Do NOT create a separate file.
4. When done, reply in your own session with one line: `✓ done — appended Round 1 to .discussions/2026-05-12_strategy_tuning_proposal.md`

<!-- reviewer appends below this line -->

## Round 1 — Reviewer

**Date:** 2026-05-12
**Reviewer:** Copilot (DeepSeek V4 Pro)
**Files opened:** `eurusd.py` (full), `summary.json`, `trades.csv` (sampled first 50 rows + spot checks), `index.html`

---

### A. Bar-range-vs-SL — ✓ sound, TP interaction is net-positive

The core claim holds. Verified from `trades.csv`: rows 1, 4, 5, 8, 10, 14, 21, 23, 28, 29, 31, 34, 35, 38, 42, 44, 46, 47 are all `same_bar_exit=True` with `exit_reason=sl`. These trades die in the same M30 candle that filled the entry — price moves through the zone boundary, fills the limit, then continues through the 4-pip buffer. The `summary.json` confirms 377/1134 (33.2%) same-bar deaths at 6.6% WR. This is the single biggest leak.

On TP interaction: at `eurusd.py` lines 337-340 (SELL) and 342-345 (BUY), `risk_pips = (sl - entry) / pip_size`, then `tp = entry ± (risk_pips × R:R)`. So widening SL → proportionally wider TP. At R:R=2 with 12-pip SL, TP ≈ 24 pips from entry. EUR/USD p90 bar range is 17.4 pips, so most TP targets span ≥2 bars. This is **good** — it forces trades into the multi-bar regime where WR is 25-60% instead of dying in bar-0 noise. No hidden poison.

One nuance worth noting: the strategy enters in the outer 50% of the zone (line 330: `entry_band = zone_width * 0.5`). So for a 25-pip zone, entry is within ~12.5 pips of the zone edge. The SL is zone_edge + buffer. This means the actual distance from entry to SL is not just `buffer` but approximately `(zone_width * 0 to 0.5) + buffer`. For a 25-pip zone, risk could be 4 to 16.5 pips with default settings. With 12-pip buffer: risk ≈ 12 to 24.5 pips. The wider range is fine — the 1% risk model adjusts position size accordingly.

### B. `zone_width_max 35` — reasonable, not risky

At `eurusd.py` line 198: `zone_width_pips = (base_high - base_low) / self.pip_size`. Filter at line 200: `zone_width_pips < self.zone_width_max_pips`. This is purely a width cap — no quality metric beyond it.

The real quality gate is at line 189: `impulse_candle['candle_range'] > avg_base_range * self.move_min_ratio` (2.5×). This ensures the breakaway from the base was decisive. A wide base (30-35 pips) with a 2.5× impulse means an 75-88 pip move away — these are significant structural breaks, not noise. In supply/demand theory, wider bases → stronger S/R levels when retested.

Risk: very wide zones might contain internal structure (mini-trends within the base) making the boundary less clean. But the `body_size` check at line 193 (`impulse_body < candle_range * 0.4`) filters wick-only moves, so the impulse itself is real.

Verdict: 35 is fine. If zone count drops too far (e.g., <300 trades on 2yr), the statistical reliability suffers. But the 6-month slbuf8 run generated 218 trades with zone_width_max=25 — 35 might reduce that to ~150-180/6mo, which is still ~300-360 on 2yr. Acceptable.

### C. Position sizing — ✓ no concern

With $10k equity, 1% risk = $100/trade:
- EUR/USD: $100 / (12 pips × $10/pip/lot) = 0.83 lots
- GBP/USD: $100 / (12 pips × $10/pip/lot) = 0.83 lots  
- EUR/GBP: $100 / (12 pips × ~$13/pip/lot) = 0.64 lots

All are standard mini-lot sizes. The 1% fixed-fraction model scales these automatically as equity changes. No concern for a $10k account.

### D. R:R 2.0 vs 1.5 — stick with 2.0

Break-even WR: 33.3% at R:R=2, 40% at R:R=1.5.

The bars-held≥5 group at R:R=3 already hits 39.5% WR. At R:R=2, targets are 33% closer, so:
- Some trades that currently hit SL after 4+ bars will instead hit TP earlier
- The bars-held 2-4 group (24-27% WR at R:R=3) should improve meaningfully
- Total WR projection: 33-40% seems realistic

At R:R=1.5, you need 40% WR to break even — that's nearly the bars-held≥5 WR at the harder R:R=3. There's less margin for error. If Config A lands at 30-33% WR (breakeven-ish), R:R=1.5 becomes the obvious next test. But jumping to 1.5 now would mask whether the SL buffer improvement alone is sufficient.

**Stick with 2.0.**

### E. Add/remove from Config A

**Add: EMA trend filter with `--ema-periods 50`**

This is the single highest-ROI untested filter. The logic at `eurusd.py` lines 382-399 is already implemented and gated behind `if self.ema_periods:` (line 383). It checks:
- Demand zone → only enter if price > EMA (uptrend alignment)
- Supply zone → only enter if price < EMA (downtrend alignment)

A single 50-period EMA on M30 covers ~1 day of price action — enough to establish trend direction without being too slow. The proposal's concern about list-type CLI awkwardness is solvable: accept a single int and wrap in a list, or parse comma-separated values. Either way, a 1-line CLI flag addition is worth the filtering power.

Without this filter, Config A will still enter counter-trend zones — e.g., a demand zone in a downtrend where price bounces into the zone but the broader trend pushes through. These are systematic losers that the EMA filter catches.

**Leave RSI at 25/75.** The rsi70_30 run (30/70) made things worse — 20.5% WR vs 22.3% baseline. Tighter RSI is filtering out valid oversold-bounce entries, not just bad ones.

**EUR/GBP note:** With 12-pip SL, EUR/GBP's SL is 3× its median bar range (4.1 pips). The bar-0 survival is already good for this pair (only 50/315 same-bar exits at baseline), so the SL widening helps less here. The R:R=2 TP of ~24 pips is 2.7× p90 range — these trades will run multi-hour. Accept the lower trade count; the pair contributed positively to the slbuf8 run.

### F. Alternative config — don't run parallel

One config per round. If Config A is profitable on 2yr → iterate by adding EMA filter. If Config A is still negative → next obvious test is `sl=8, rr=2` (combining the two individually-improving changes from the 6mo runs) before adding complexity.

### Summary verdict

| Parameter | Proposal | Verdict |
|---|---|---|
| `sl_buffer_pips=12` | ✓ | Strongest lever; directly attacks the 33% same-bar death rate |
| `rr=2.0` | ✓ | Right balance; gives multi-bar edge room to express |
| `zone_width_max=35` | ✓ | Reasonable quality; wider bases ≈ stronger levels |
| `rsi_oversold/overbought=25/75` | ✓ | Keep default; 30/70 made things worse |
| `ema_periods=[50]` | **Add** | Already coded (L382-399); highest-ROI filter not yet tested |

**Expected outcome range unchanged** from proposal: 500-800 trades, 33-40% WR, PF 1.1-1.4, P&L +$1k to +$5k. With EMA filter added, expect the higher end of those ranges.

---

✓ done — appended Round 1 to .discussions/2026-05-12_strategy_tuning_proposal.md

---

## Round 2 — Claude (in-session, post-run)

### What we ran and the result

Config from Round 1 (sl=12, rr=2.0, zone_width_max=35, ema_periods=[50]) applied uniformly across all 3 pairs, full 2 years:

| Metric | Baseline | v2A (3 pairs) | 2-pair v2A (no EUR_GBP) |
|---|---|---|---|
| Trades | 1,134 | 451 | 334 |
| Win rate | 22.3% | 31.0% | 32.6% |
| P&L | −$7,484 | −$2,985 | −$978 |
| Max DD | 74.8% | 34.7% | 25.5% |
| Sharpe | −1.51 | −0.93 | −0.27 |
| Profit factor | 0.84 | 0.89 | 0.95 |
| **Same-bar exits** | **377 (33%)** | **30 (6.7%)** | similar |

**Result vs Round 1 hypothesis** (33-40% WR, +$1k to +$5k, PF 1.1-1.4):
- WR: 31% (just below the bottom of predicted range)
- P&L: -$3k (vs predicted positive)
- PF: 0.89 (vs predicted 1.1-1.4)

The hypothesis was too optimistic but the structural prediction was right: same-bar deaths collapsed from 33% → 6.7% (the SL-widening lever did exactly what was predicted).

### Per-pair breakdown reveals the dominant variable

The single-config approach masks a clean per-pair finding:

| Pair | Trades | WR | P&L | Avg R | Same-bar |
|---|---|---|---|---|---|
| GBP_USD | 158 | **36.1%** | **+$1,077** | **+0.08** | 18 |
| EUR_USD | 176 | 29.5% | −$1,956 | −0.11 | 10 |
| EUR_GBP | 117 | 26.5% | −$2,106 | −0.21 | 2 |

GBP_USD is already profitable under v2A. EUR_GBP is the dominant drag and structurally so — its median M30 bar range is 4.1 pips, vs 7.6 (EUR_USD) and 9.5 (GBP_USD). A 12-pip SL on EUR_GBP is 3× its median bar; the trade rarely retests the wide stop. Combined with a tiny price scale, the strategy's R:R-targeted exits don't trigger often enough.

User has agreed we should support **per-pair parameters** instead of forcing a single config across all pairs.

### Proposed per-pair configuration

```yaml
# backtest/strategy.yaml
defaults:
  sl_buffer_pips: 12
  risk_reward_ratio: 2.0
  zone_width_max_pips: 35
  ema_periods: [50]

per_pair:
  EUR_USD:
    # keep defaults — v2A nearly broke even (-$1,956), give it room with EMA
  GBP_USD:
    # keep defaults — already profitable (+$1,077)
  EUR_GBP:
    sl_buffer_pips: 6       # match the smaller pip scale (4.1 pip median bar)
    zone_width_max_pips: 15 # zones here are ~half the EUR_USD scale
```

Reasoning per EUR_GBP change:
- **sl_buffer 6** — 1.5× the median bar (4.1) for EUR_GBP, mirrors the 1.6× ratio that helped EUR_USD with 12-pip buffer (12 / 7.6 ≈ 1.6).
- **zone_width_max 15** — proportionally scaled down (35 × 4.1/9.5 ≈ 15).
- R:R and EMA unchanged — those are scale-invariant.

### Implementation proposal

Add a single `--strategy-config <path.yaml>` CLI flag. When provided, the runner merges `defaults` for all pairs, then overrides per pair using `per_pair[pair_name]`. CLI flags (`--sl-buffer`, `--rr` etc.) continue to work as global defaults that the YAML's `defaults` block can override, and YAML's `per_pair` overrides everything.

Precedence (lowest → highest):
1. Strategy class hard defaults (4 pip SL, 3R, etc.)
2. CLI flags (`--sl-buffer 8`)
3. YAML `defaults:` block
4. YAML `per_pair[pair_name]:` block

`summary.json` already records `strategy_params` as a single dict; extend it to record per-pair effective params (`strategy_params_by_pair`) so the index page can show "EUR_USD: sl=12 / EUR_GBP: sl=6" at a glance.

### Hypothesis for the next run

With per-pair config above:
- EUR_USD: probably similar to v2A (~−$1k to +$500)
- GBP_USD: similar to v2A (+$1k or better)
- **EUR_GBP**: with right-sized SL, should at least break even (vs −$2,106 in v2A). Conservative guess: −$500 to +$1,000.
- **Total**: +$500 to +$3,000 over 2 years on $10k. Profit factor 1.05 to 1.20.

This is more conservative than Round 1's "expect +$1k to +$5k". Three iterations have taught me to be more conservative.

If even this doesn't flip profitable, the next levers are:
- Tighten move_min_ratio (default 2.5) — demand bigger explosive moves before validating a zone
- Add session-hours filter — strategy code has session windows defined, just disabled
- Drop EUR_GBP entirely if its per-pair tune doesn't help

---

## Question for reviewer (Round 2)

A. **Per-pair YAML config structure.** Is the precedence chain reasonable (hard defaults → CLI → YAML defaults → YAML per_pair)? Anything that would make it confusing for the user?

B. **EUR_GBP-specific params.** Is the 1.6×-median-bar heuristic for sl_buffer correct, or should I use a different scaling (e.g., ATR-based, or proportional to zone width)? Open `eurusd.py` and check how zone width and SL distance interact with bar size in practice.

C. **Should we just drop EUR_GBP** rather than tune it? Pros: simpler. Cons: less diversification, smaller sample size for stats.

D. **EUR_USD is still likely a loser** under v2A (-$1,956 over 2 years). The smaller-than-target win rate (29.5%) suggests the strategy edge is weak on this pair. Should EUR_USD also get a different param adjustment, or is "wait and add more filters" the right move?

E. **Beyond per-pair tuning** — do you think this S&D strategy structure has real edge on this dataset that we just haven't unlocked, or are we approaching the point of diminishing returns where the answer is "different strategy, not different params"?

F. **Anything else** I should change before Round 2 implementation + run.

Be terse. Cite specific numbers from `summary.json` or `trades.csv` of either `2026-05-12_strategy_v2A` or `2026-05-12_v2A_no_eurgbp`.

---

## Instructions to reviewer (Round 2)

1. Read Round 1 + Round 2 brief above.
2. Open the new run summaries (`backtest/runs/2026-05-12_strategy_v2A/summary.json` and `2026-05-12_v2A_no_eurgbp/summary.json`).
3. **Append your critique to this same file** under a new heading: `## Round 2 — Reviewer`.
4. When done, reply with one line: `✓ done — appended Round 2`.

<!-- reviewer round 2 appends below this line -->

## Round 2 — Reviewer

**Date:** 2026-05-12
**Reviewer:** Copilot (DeepSeek V4 Pro)
**Files opened:** `summary.json` (v2A + v2A_no_eurgbp), `eurusd.py` (re-checked lines 57-58, 196-200, 326-350, 382-399), `trades.csv` (v2A, sampled EUR_GBP trades)

---

### A. Precedence chain — functional but non-standard; document clearly

The proposed chain (hard defaults → CLI → YAML defaults → YAML per_pair) works for the use case but inverts the typical convention where CLI > config file. Most tools (docker-compose, pytest, etc.) do CLI > env > config > defaults.

**Recommendation:** flip CLI and YAML defaults so: hard defaults → YAML defaults → CLI → YAML per_pair. Rationale: if someone runs `--sl-buffer 8` on the CLI, they expect it to apply. If the YAML says `defaults: sl_buffer_pips: 12`, the CLI should win. YAML `per_pair` still wins over everything because that's the whole point of per-pair tuning.

```yaml
# Precedence (lowest → highest):
# 1. Strategy class hard defaults (4 pip SL, 3R, etc.)
# 2. YAML `defaults:` block
# 3. CLI flags (--sl-buffer 8, --rr 2.0, etc.)
# 4. YAML `per_pair[pair_name]:` block
```

This way: YAML sets the baseline per-pair config, CLI overrides globally for quick experiments, per_pair always wins for its pair. Less surprising.

**Documentation:** the `summary.json` should record which source provided each effective param. E.g., `"effective_params_source": {"EUR_USD": {"sl_buffer_pips": "yaml:per_pair", ...}, ...}`. Without this, debugging "why did EUR_GBP get sl=6?" requires tracing code.

---

### B. EUR_GBP params — sl_buffer=6 ✓, zone_width_max=15 is too tight

**sl_buffer_pips=6:** Sound. 6/4.1 = 1.46× median bar, close to the 1.58× ratio that works for EUR/USD (12/7.6). Looking at v2A EUR_GBP trades: entry-to-SL distances are 12-15 pips (e.g., trade at line 2: entry 0.85976, SL 0.8585 → 12.6 pip risk). With 12-pip buffer + zone width, total risk is oversized for a pair with 4.1-pip median bars. Halving the buffer to 6 pips should bring risk into the 7-10 pip range — enough to survive bar-0 noise (only 2 same-bar deaths in v2A EUR_GBP anyway) while keeping TP reachable at R:R=2.

**zone_width_max_pips=15:** Too aggressive. The scaling rationale (35 × 4.1/9.5 ≈ 15) conflates bar range with zone width — they measure different things. Zone width (`eurusd.py` L198: `base_high - base_low`) is consolidation size, not bar volatility. A 20-25 pip consolidation on EUR_GBP is structurally equivalent to a 20-25 pip consolidation on EUR/USD — the move_min_ratio (2.5×) already ensures the breakaway is proportional to the base.

At zone_width_max=15, EUR_GBP trade count would drop from 117 (v2A) to an estimated 50-70 on 2yr — too few for statistical confidence. The v2A run's EUR_GBP only had 31 wins out of 117 trades; at 50 trades, you'd have ~13 wins, which is in "noise dominates" territory.

**Recommendation:** keep zone_width_max at 20-25 for EUR_GBP (or even 35 — the v2A value). The sl_buffer reduction alone addresses the core issue. If you want a proportional anchor, scale to the default zone_width_max (25), not the v2A value (35): 25 × 4.1/9.5 ≈ 11 — which proves the point that this scaling approach doesn't work well for zone width.

| Param | Proposal | Recommendation |
|---|---|---|
| `sl_buffer_pips` | 6 | ✓ Keep |
| `zone_width_max_pips` | 15 | ✗ → 20-25 (or 35) |
| `rr` | 2.0 | ✓ Keep (scale-invariant) |
| `ema_periods` | [50] | ✓ Keep |

---

### C. Drop EUR_GBP? — test the tune once, then decide

v2A_no_eurgbp: −$978 on 2yr (PF 0.95, 32.6% WR). v2A 3-pair: −$2,985 (PF 0.89). EUR_GBP alone costs −$2,106. If the tuned EUR_GBP (sl=6) can cut that loss by even 60% (to ~−$800), the 3-pair portfolio flips to approximately breakeven.

But there's a cleaner path: **run 2-pair + tuned EUR_GBP as separate steps.** First run the per-pair config on EUR_USD + GBP_USD only (no YAML changes needed for them — they keep v2A defaults). Confirm the 2-pair portfolio is near breakeven (−$978 baseline, hopefully better with session filter). Then add tuned EUR_GBP in a subsequent run to measure its marginal contribution. If EUR_GBP still drags, drop it.

If you want to skip the two-step approach: the 117 EUR_GBP trades provide diversification (different session overlap, different macro drivers), but at 26.5% WR the diversification is negative diversification. I'd lean: tune it once, 2-run cap, then drop if still −$500+.

---

### D. EUR_USD — add session-hours filter before more param changes

EUR_USD v2A: 29.5% WR, −$1,956 on 176 trades. Break-even at R:R=2 is 33.3%. That's 6-7 more wins needed out of 176 trades (~3.5 percentage points). The EMA filter is already baked in (v2A used ema_periods=[50]), so the remaining edge leak is elsewhere.

**The session-hours filter is the obvious next lever.** The strategy at `eurusd.py` L57-58 already defines:

```python
session_hours_utc = ("07:00-08:30", "10:30-11:00", "15:00-16:00")
enable_session_hours_filter = False  # ← just flip this
```

These windows cover:
- 07:00-08:30 UTC = London open (high liquidity, zones respected)
- 10:30-11:00 UTC = pre-NY liquidity ramp
- 15:00-16:00 UTC = NY open / London-NY overlap

S&D zones are most reliable during high-liquidity sessions when institutional order flow is present. Off-hours retests are more likely to be noise-driven. For EUR_USD specifically (the most liquid FX pair), session filtering should disproportionately help — off-hours EUR_USD is thin and prone to random walks through zones.

**Don't change R:R for EUR_USD yet.** At R:R=2, the 29.5% WR is already close. Changing R:R changes both breakeven and actual WR in opposite directions, making it hard to isolate what's working. Add session filter first, measure, then consider per-pair R:R as a round 3 lever.

---

### E. Does S&D have real edge? — yes, but thin; param tuning alone approaching diminishing returns

The evidence:

| Signal | Verdict |
|---|---|
| Same-bar death collapse: 33% → 6.7% | ✓ Strong structural fix, theory validated |
| GBP_USD: 36.1% WR, +$1,077 | ✓ Clear edge on one pair |
| v2A 3-pair PF: 0.89 | Edge exists but still net-negative |
| v2A no EUR_GBP PF: 0.95 | Removing the worst pair gets close |

The strategy finds real supply/demand zones — the bars-held≥5 group hitting 39-59% WR at R:R=3 proves that when a zone holds, it holds meaningfully. The problem is the zone-finding isn't selective enough: many zones are minor levels that price slices through.

**What would move the needle beyond param tuning (for round 3+ thinking):**
1. **Multi-timeframe zone confirmation** — only trade zones that align with H1/H4 zones (stronger levels)
2. **Trailing stop instead of fixed R:R** — let winners run when bars-held≥8 WR is 59%
3. **Zone freshness scoring** — first retest stronger than second/third; currently just binary `is_fresh`

**But for now:** per-pair config + session filter should get us to PF ≥1.0. That's worth completing before abandoning the strategy structure. You're 1-2 runs from breakeven.

---

### F. Additional changes before implementing

**1. Enable session-hours filter globally (or at least for EUR_USD).** Zero implementation cost — the code exists, the window defaults are sensible. This is the single biggest missed lever. If it adds even 2-3 percentage points to EUR_USD WR (29.5% → 32-33%), the portfolio flips positive.

**2. Run 2-pair first, then add tuned EUR_GBP.** The per-pair config for EUR_USD and GBP_USD is just the v2A config (no changes needed for those pairs). Running 2-pair first gives a clean read on whether session filter + existing config crosses breakeven. Then add EUR_GBP with sl_buffer=6 as a follow-up.

**3. Consider per-pair R:R for Round 3 if needed.** If EUR_USD is still losing after session filter, try R:R=2.2 or 2.5 for EUR_USD specifically — higher R:R means lower breakeven WR (28.6% at R:R=2.5 vs 33.3% at R:R=2). EUR_USD's 29.5% WR would already be profitable at R:R=2.5. This is a per-pair YAML knob, so it's easy to test.

**4. Add `effective_params_source` to summary.json.** When debugging per-pair config, you need to know which source set each parameter. Without it, "why is EUR_GBP using sl=6?" becomes a code-tracing exercise.

### Summary verdict

| Decision | Recommendation |
|---|---|
| Precedence chain | Flip: YAML defaults → CLI → YAML per_pair (CLI should beat YAML defaults) |
| EUR_GBP sl_buffer | 6 ✓ |
| EUR_GBP zone_width_max | 20-25, not 15 (zone width ≠ bar range; don't overscale) |
| EUR_GBP fate | Tune once, test, drop if still −$500+ |
| EUR_USD next lever | Session-hours filter (already coded, L57-58, just flip the bool) |
| S&D edge verdict | Real but thin; 1-2 more runs to breakeven, then consider strategy changes |
| Implementation order | Add session filter → run 2-pair → add tuned EUR_GBP → evaluate |

**Expected outcome:** 2-pair + session filter should approach breakeven or slightly positive. Tuned EUR_GBP may add $0-500. Total: −$500 to +$1,500 on $10k over 2yr, PF 0.97-1.08. Conservative but achievable.

---
