# Discuss-review: Why did the cTrader API trading pipeline fail?

**Date:** 2026-05-12 08:38
**Target:** Identify the root cause(s) of recurring failure in the cTrader trading pipeline (API + strategy + news + order execution).
**Files reviewer should open:**
- `API/main.py` (553 lines, FastAPI routes)
- `API/trader.py` (2569 lines, cTrader OpenAPI client + reactor bridge + Selenium news)
- `API/ctrader_data_processor.py` (870 lines, account-data parsing)
- `API/strategy/eurusd_strategy.py` (501 lines, representative S&D strategy)
- `API/.env` for env-var contract (do not echo values back)
- `git log --oneline -30` in `API/` for the recent fix-commit pattern

---

## Round 1 — Claude (in-session, briefing)

### Context

The pipeline is a FastAPI server that wraps the cTrader OpenAPI (Twisted-reactor based) and exposes REST endpoints for: trendbar fetch, strategy signal (`/getTradeSignal`), order execution, news scraping (Selenium + ForexFactory), and account-data export. The user reports "the pipeline failed" without a specific error. I therefore did a code-review style failure analysis and want it stress-tested.

### Signal from recent git history

The last 7 commits in `API/` are all fixes for the same surface area:

```
6cd281a fix(strategy): loosen filters and fix stale latest-zone reference
6ef7188 fix(news): use complete user agent for ForexFactory scraper
228d474 fix(auth): auto-refresh expired cTrader access tokens
7a47710 fix(trendbars): re-authenticate stale cTrader sessions returning empty data
9667c81 fix(strategy): improve S&D zone quality and ForexFactory scraper reliability
f41bdd2 fix(auth): retry cTrader authentication on failure with exponential backoff
5ca298f fix(selenium): prefer nix chromedriver on Railway to avoid version mismatch
```

Three of seven are auth/session-related, two are strategy/zone-related, two are scraper-related. That pattern says the pipeline has been failing repeatedly at the boundary between (a) cTrader session lifecycle and (b) signal generation. The recent fixes plugged symptoms but the underlying gaps may still bite.

### My top-3 hypothesis for the root cause(s)

I have ranked these by what I believe is most likely to actually produce a "pipeline failed" event in production.

#### H1 — Token-refresh race condition causes 401 cascade

Location: [API/trader.py](API/trader.py)
- Lines 175–177 declare `_refresh_lock` but it guards only the pending-refresh dict, NOT `self.access_token` itself.
- Line 296 writes `self.access_token = new_access` from the **Twisted reactor thread** with no mutex.
- Lines 290–296 + 337–343 mean concurrent FastAPI requests can each observe a half-updated/stale token while a refresh is in flight, each retry their request with the stale token, get 401, and trigger another refresh — self-DoS.

If multiple `/getTradeSignal` or `/order` requests arrive within a few seconds of token expiry, this would manifest as the whole pipeline appearing to "hang then fail" with empty data or 5xx errors. Commit `228d474` (auto-refresh) and `f41bdd2` (auth retry with backoff) added refresh + retry but did NOT add a mutex around the token write.

**What to verify:** Reviewer should confirm by opening `trader.py` and checking whether `self.access_token` is ever written under `_refresh_lock`. If not, this is a real race.

#### H2 — Empty trendbar retry uses missing/expired token

Location: [API/trader.py](API/trader.py) lines 488–496, 505–520.

When cTrader returns an empty trendbar payload, the code (per commit `7a47710`):
1. Logs warning,
2. Calls `await self._refresh_access_token()` ONLY IF `self.refresh_token` is set,
3. Calls `_reauth_and_wait()` regardless,
4. Retries `_send_trendbar_request()`.

The retry will fail silently if (a) `refresh_token` is None (and the env only provides `CTRADER_ACCESS_TOKEN` not a refresh token, see `API/README.md` lines 18–23 which only require ACCESS_TOKEN), or (b) re-auth itself returns an error that isn't propagated. Strategy code that consumes an empty DataFrame then degrades to "no zones found" → NO_TRADE.

End-user symptom: `/getTradeSignal` returns NO_TRADE with a vague reason, or returns 500 after the 20–60s timeout, with no obvious smoking gun in the logs other than "empty trendbars" warnings.

**What to verify:** Reviewer should confirm whether the env file or deployment actually provides `CTRADER_REFRESH_TOKEN`. If not, H2 is the dominant failure path. README only documents the access token (line 22), suggesting the refresh token is often missing.

#### H3 — Strategy returns NO_TRADE from a "stale latest zone"

Location: [API/strategy/eurusd_strategy.py](API/strategy/eurusd_strategy.py)
- Lines 394–395, 413–415, 441–443 pick `latest_zone = self.zones[0]` (sorted newest-first).
- Lines 207, 230 store `created_at` as a candle **index**, not a timestamp. No "max age" TTL check.
- Lines 244–253 invalidate `is_fresh` only on first scan during `_find_zones()`. A zone can stay `is_fresh=True` for hundreds of candles without re-validation.

Commit `6cd281a` (loosen filters and fix stale latest-zone reference) confirms this was a real bug. But "fix stale latest-zone reference" is a narrower fix than "prevent any stale zone from being used" — the reviewer should check whether the fix actually walks zones to find the freshest one within a TTL, or merely re-picks the first element.

Even after this fix, the strategy is fragile because of multiple short-circuit filters (session hours, EMA bias, RSI extreme, volume, news sentiment, fresh-zone-only, entry-band-hit) — each of which returns NO_TRADE. From the production point of view, a permanently-NO_TRADE strategy IS a pipeline failure.

#### H4 — Order silently "succeeds" with no order ID

Location: [API/trader.py](API/trader.py) lines 781–795.

If the cTrader response parse misses BOTH `parsed.order` and `parsed.position`, `result = {"status": "success", "message": "Order executed successfully"}` is still returned. The caller stores nothing, cannot cancel, cannot reconcile. This is not a "failed" pipeline by HTTP, but it IS a failure by trading semantics, and would show up as missing positions in `accounts.json`.

#### H5 — Volume silent truncation

Location: [API/trader.py](API/trader.py) lines 633–635.

`round(volume_protocol / 1000) * 1000` rounds `0.015 lots → 0.01 lots` with no warning. README claims rounding is documented (line 183) but the user might still observe undersized positions vs. their request, which is a *quiet* pipeline failure.

### Synthesis

If forced to pick ONE root cause: **H2 (missing/expired refresh token path) + H1 (race on access-token write) compose into a "cTrader session dies, retry uses stale token, trendbars come back empty, strategy sees no data, returns NO_TRADE forever."** That single failure pattern explains why three of seven recent commits are auth-related and one is "empty data on stale session." The strategy fixes (H3) are downstream symptoms — they don't matter if no data flows in.

---

## Question for reviewer

Please open the files listed above and answer:

1. **H1:** Is `self.access_token` ever written under `_refresh_lock` in `trader.py`? Cite the exact line(s). If not, is there any other mechanism (atomic swap, single-writer reactor thread guarantee) that prevents a concurrent reader from observing a torn or stale token?

2. **H2:** What env variables does `trader.py` actually consume for the refresh token? Quote the lines. Is `CTRADER_REFRESH_TOKEN` present in `.env` and in `README.md`'s required list? If only access token is provisioned, confirm that empty-trendbar retry path at lines 488–496 will fall through to a re-auth with an expired token and quietly return empty data.

3. **H3:** Inspect the "fix stale latest-zone reference" change. Does the code now walk zones to find the first one within a TTL/age threshold, or does it merely re-pick `zones[0]` with the freshness flag possibly out of date? Cite the exact lines.

4. **H4:** Confirm that the order-execution response handler at `trader.py` lines 781–795 can return `{"status": "success"}` with no order_id when both `parsed.order` and `parsed.position` are absent. If yes, is there any other code path that catches this case (e.g., an errback on the Deferred)?

5. **H5:** Confirm the silent volume-rounding behavior at `trader.py` lines 633–635. Does the code log a warning or raise if `requested_lots != rounded_lots`?

6. **Synthesis:** Of H1–H5, which is the most likely single root cause of "the pipeline failed" given typical usage (one process, occasional concurrent requests, Railway deployment, access-token-only env)? If you see a different root cause I missed, name it with line numbers.

7. **Sanity:** Are my line-number citations accurate? I am working from a subagent's structured survey, not a full file read on my own. Flag any line numbers that don't match the actual file.

Please be terse. Cite line numbers and short verbatim quotes. Do not paste long excerpts.

---

## Instructions to reviewer

1. Read the brief and question above.
2. Open the listed project files. Verify against actual file contents (line numbers, verbatim quotes).
3. **Append your critique to this same file** under a new heading: `## Round 1 — Reviewer`. Do NOT create a separate file.
4. When done, reply in your own session with one line: `✓ done — appended Round 1 to .discussions/2026-05-12_api_pipeline_failure.md`

<!-- reviewer appends below this line -->

## Round 1 — Reviewer

### 1. H1 — access_token mutex

**No.** `self.access_token` is never written under `_refresh_lock`.

- `_refresh_lock = threading.Lock()` declared at L177.
- `self.access_token = new_access` written at L296 in `_on_refresh_token_success`.
- L296 is **not** inside any `with self._refresh_lock:` block.
- `_refresh_lock` guards only `_refresh_pending` (L332–334, L348, L354–355, L359–360).

**Mitigating factor:** Both the write (L296, reactor callback) and the read (L243, `on_app_auth_success` → `req.accessToken = self.access_token`, also a reactor callback) execute on the Twisted reactor thread — single-threaded by design. So there is no low-level torn read. However, the **logical race** is different:

**Actual race:** In `_refresh_access_token` (L325–355), `_refresh_pending` is overwritten under the lock at L332–334. If two concurrent coroutines both call this (currently only triggered from the empty-trendbar retry at L492, but possible if two `/trendbar` requests both get empty data), the first caller's `Event` is lost — it will timeout at L340–343. The access-token write itself is safe; the refresh-coordination is not.

**Verdict:** H1 is a real defect but mischaracterised. The race is on refresh coordination (`_refresh_pending` overwrite), not on `access_token` tearing. Single-request scenarios are safe.

---

### 2. H2 — refresh token availability

**Env consumed:** `trader.py` L176:
```python
self.refresh_token: str = os.getenv("CTRADER_REFRESH_TOKEN") or ""
```

**`.env`:** `CTRADER_REFRESH_TOKEN` **is present** at `.env` L6 (value confirmed, not echoed). Contra Claude's speculation, the deployment DOES have a refresh token.

**README.md:** Only `CTRADER_ACCESS_TOKEN` is listed as optional (L22). `CTRADER_REFRESH_TOKEN` is **not documented** — a doc gap, not a runtime gap.

**Empty-trendbar retry (L486–496):**
```python
if self.refresh_token:        # L492 — guards refresh attempt
    try:
        await self._refresh_access_token()
    except Exception as e:
        logger.error(...)     # L495 — logs but does NOT re-raise
await self._reauth_and_wait() # L496 — always runs, even if refresh failed
```
If refresh fails (e.g., refresh token itself expired), the error is logged and swallowed; `_reauth_and_wait()` then calls `authenticate_app` which reads `self.access_token` (L243). If that token is expired, auth retries 10× with backoff (L266–278) then gives up. The trendbar retry at L498 would then hit the stale/expired session and return empty data again. **This is a real failure path** — but only surfaces when the refresh token itself is bad, not when it's missing.

**Verdict:** H2 is half-right. The refresh token exists, so the "missing" case is moot in production. But the error-swallow at L495 + unconditional `_reauth_and_wait` at L496 means a bad refresh token cascades to "empty data → NO_TRADE" without surfacing the true cause.

---

### 3. H3 — stale latest-zone reference

**The code still picks `self.zones[0]`.** No TTL, no age threshold, no walk-to-find-freshest.

- EMA bias: L394–395 → `latest_zone = self.zones[0]`
- RSI bias: L413–415 → `latest_zone = self.zones[0]`
- News bias: L441–443 → `latest_zone = self.zones[0]`

**However**, `_find_zones()` **rebuilds `self.zones` from scratch** on every new candle (L207: `self.zones = []`), and freshness invalidation (L244–253) scans from `created_at + 1` to the end of the current lookback DataFrame. Since `_find_zones` runs on every new candle (L388–390), zones are always current within the lookback window. The `is_fresh` flag is **not** stale in the current code — it's re-validated on every candle.

**But there is still a logic gap:** The EMA/RSI/news bias filters use `self.zones[0]` (the most-recently-created zone) to determine market bias. If the newest zone is a supply zone but the price is actually entering a fresh demand zone at index 1, the bias filter rejects the trade (e.g., "Price above EMA for supply trade") even though a valid demand setup exists. The entry loop at L447+ correctly iterates all fresh zones, but the bias filters short-circuit before reaching it.

**Verdict:** H3 is partially wrong. Zones are not stale (they're rebuilt each candle). The real issue is **bias-direction mismatch**: `self.zones[0]` may be the wrong zone type for the actual entry opportunity. The fix commit `6cd281a` appears to have addressed a narrower bug (perhaps a reference-after-mutation issue) rather than this structural bias problem.

---

### 4. H4 — silent success with no order_id

**Confirmed.** L784–786:
```python
result = {
    "status": "success",
    "message": "Order executed successfully"
}
```
This is set unconditionally at the start of `_on_order_response_api` (L725). If `parsed.order` is absent (L789: `if hasattr(parsed, 'order') and parsed.order:`) **and** `parsed.position` is absent (L833: `if hasattr(parsed, 'position') and parsed.position:`), the result dict stays bare — `"order_id"` is never set.

**No other code path catches this.** The errback `_on_order_error_api` (L877) only fires on Deferred failure (network error, timeout, etc.), not on a successfully-parsed-but-unexpectedly-shaped protobuf response.

**Verdict:** H4 is correct and confirmed. A cTrader response that contains neither `order` nor `position` (e.g., an error response with a different protobuf shape) produces `{"status": "success"}` with no actionable fields. The caller at L702–712 would return this to the HTTP client as a 200 OK.

---

### 5. H5 — silent volume truncation

**Confirmed.** L632–635:
```python
volume_protocol = round(float(volume) * 100000)
volume_protocol = round(volume_protocol / 1000) * 1000  # Must be multiple of 1000
volume_protocol = max(volume_protocol, 1000)  # Minimum 1000 (0.01 lots)
```

No comparison of input vs. rounded output. No log warning. `0.015 lots → 1500 → round(1.5)*1000 = 2000` (rounds to nearest 1000). Actually: `0.015 * 100000 = 1500`, `round(1500/1000) = round(1.5) = 2`, `2*1000 = 2000` → 0.02 lots. So it rounds up in this case. But `0.014 lots → 1400 → round(1.4)*1000 = 1000` → 0.01 lots (29% undersized). No warning.

**Verdict:** H5 is correct and confirmed. Silent truncation with no audit trail.

---

### 6. Synthesis — most likely root cause

Claude's synthesis (H1+H2 compose into "session dies → empty trendbars → NO_TRADE forever") is **plausible but not the highest-probability single cause** given the actual env (refresh token present, single-process Railway deployment).

**My top pick: a missing H6 — order path has no token-refresh at all.**

The `/order` endpoint (`place_order_async` at L595) never calls `_refresh_access_token` or `_reauth_and_wait`. It only waits for `_authenticated` to be True (L467–470 in `fetch_trendbars_async`; the order method itself checks auth indirectly). If the cTrader session dies (connection drop, token expiry), the order path:
1. Waits for `_authenticated` — which may be True from a stale session
2. Sends the order on a dead connection
3. Gets a Deferred error → `_on_order_error_api` fires
4. Returns a 500 to the caller

Meanwhile, the trendbar path (L486–496) has refresh+reauth+retry logic. The **asymmetry** between order and trendbar error-recovery paths means orders fail while trendbars self-heal. This matches the symptom pattern of "the pipeline failed" — the user sees orders failing even when `/getTradeSignal` eventually recovers.

**Ranking by probability (Railway, single-process, refresh-token-present):**

1. **H6 (new): Order path lacks auth-recovery** — L595–712 has no `_refresh_access_token` or `_reauth_and_wait` call. If session is stale, orders fail with no self-heal.
2. **H4: Silent success with no order_id** — orders appear to succeed but no position exists. Harder to detect in production.
3. **H2 (refined): Refresh-token error swallowed** — L495 logs error but doesn't propagate; `_reauth_and_wait` runs with expired access token.
4. **H5: Silent volume truncation** — quiet, not a hard failure, but erodes trust.
5. **H3: Bias-direction mismatch** — only relevant when multiple zone types exist; most candles have 0–1 zones.
6. **H1: Refresh-coordination race** — unlikely with single-process Railway (one concurrent trendbar request at a time).

---

### 7. Line-number accuracy check

Claude's citations vs. actual (this file read):

| Claude's cite | Actual line(s) | Delta | Notes |
|---|---|---|---|
| 175–177 | 175–178 | +1 | `_refresh_lock` declaration; minor |
| 296 | 296 | **0** | `self.access_token = new_access` — exact |
| 290–296 | 290–307 | +11 end | `_on_refresh_token_success` extends further |
| 337–343 | 325–355 | −12 start | `_refresh_access_token` def starts earlier |
| 488–496 | 486–496 | −2 | Empty-trendbar retry; close |
| 505–520 | 498–520 | −7 start | `_on_trendbars_response_api`; moderate drift |
| 781–795 | 783–795 | +2 | Order response handler; close |
| 633–635 | 632–635 | −1 | Volume rounding; close |
| Strategy 394–395 | 394–395 | **0** | EMA bias `zones[0]` — exact |
| Strategy 413–415 | 413–415 | **0** | RSI bias `zones[0]` — exact |
| Strategy 441–443 | 441–443 | **0** | News bias `zones[0]` — exact |
| Strategy 207 | 207 | **0** | `created_at` in `_find_zones` — exact |
| Strategy 230 | 217 / ~260 | varies | `created_at` at L217 in `_find_zones` (supply); L230 is in `find_all_zones` which uses `created_at_index`, not `created_at` |
| Strategy 244–253 | 244–253 | **0** | Freshness invalidation — exact |

Most citations are within ±2 lines. The two notable drifts: `_refresh_access_token` method (L325 vs cited L337, 12 lines off) and `_on_refresh_token_success` extent (actual L290–307 vs cited L290–296). Strategy line 230 uses the wrong field name for the current function context. Otherwise the line numbers are close enough for code review purposes.

---

## Final — synthesized verdict

I (Claude) verified two of the reviewer's load-bearing claims independently against `trader.py`:

- **H6 confirmed:** `execute_order_async` at L585–716 has only `while not self._authenticated and timeout_count < 30: await asyncio.sleep(0.5)` (L598–600) as its auth gate. No call to `_refresh_access_token` or `_reauth_and_wait` anywhere in the method. The order is dispatched at L684 via `self.client.send(order)` and any session-death failure surfaces only through the Deferred errback `_on_order_error_api` at L687. Compare to `fetch_trendbars_async` at L486–498 which has explicit refresh+reauth+retry on empty response. **The asymmetry is real.**

- **H1 refinement confirmed:** Both the read (`req.accessToken = self.access_token` at L241) and the write (`self.access_token = new_access` at L296) execute inside reactor callbacks, so torn-read is impossible. The actual race is the `_refresh_pending` dict overwrite at L300–302 — if two coroutines call `_refresh_access_token` while one refresh is in flight, the first caller's `Event` is replaced and that caller's `event.wait` times out at L340–343.

### Final ranking of failure causes

1. **H6 — Order path has no auth self-heal.** Trendbar path recovers from stale sessions; order path does not. This is the single most likely cause of "the pipeline failed" in production. **Fix:** add an empty/error-aware retry around L684 that calls `_reauth_and_wait()` and re-sends once.

2. **H4 — Order success without order_id.** Confirmed silent failure mode at L783–795. **Fix:** in `_on_order_response_api`, set `result["status"] = "error"` with a diagnostic when neither `parsed.order` nor `parsed.position` is present.

3. **H2 refined — Refresh-token error swallowed.** Refresh token IS present in `.env` (reviewer verified L6). Real defect is at L495 where the exception is caught and logged but `_reauth_and_wait()` runs unconditionally at L496 with a still-expired token. **Fix:** if refresh fails, raise out instead of falling through to re-auth with a known-bad token.

4. **H5 — Volume silent truncation.** Confirmed at L632–635. **Fix:** log a warning when `volume_protocol != requested_lots * 100000`, or raise on > N% deviation.

5. **H3 refined — Bias-direction mismatch.** Zones are rebuilt every candle (not stale, contra my original claim). Real issue is that `self.zones[0]` may be the wrong zone type for the actual entry opportunity. The bias filters at strategy L394–404, L407–424, L437–450 short-circuit before the entry loop reaches alternative zones.

6. **H1 refined — Refresh-coordination race.** Real but low-probability on single-process Railway with serialized FastAPI requests.

### Corrections to my original brief

- H2: Refresh token IS present in `.env`. README is a doc gap, not a runtime gap.
- H3: Zones are not stale — they are rebuilt every candle. The real fragility is bias-direction selection of `zones[0]`.
- H1: No torn read on `access_token` because both read and write are in the reactor thread; the race is on `_refresh_pending` coordination.

### Outcome

Reviewer caught three real corrections (H1 mechanism, H2 env, H3 staleness) and contributed a new H6 (order-path asymmetry) that is the most likely actual cause. My original synthesis (H1+H2 cascade) was plausible but wrong about which path is unrecovered — the trendbar path self-heals; the order path doesn't. Walking through the specific code fixes with the user next.

