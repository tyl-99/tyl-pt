# Paper-trading deployment — your checklist

The agent runs 24/7 on Railway. It writes state + trades to Supabase. Your
laptop pulls from Supabase and renders the dashboard locally.

## What's wired up

```
Railway worker  ──── upserts state + inserts trades/equity/decisions ───►  Supabase
   │                                                                          │
   │  fetches candles from OANDA every 30 min                                  │
   ▼                                                                          │
  OANDA REST                                                                  │
                                                                              │
Your laptop  ◄──── pulls runs/positions/pending/trades/decisions ─────────────┘
   │
   ▼
  python -m backtest.paper.dashboard_remote --run <run_name> --open
```

---

## 1 · Supabase (5 min)

1. Go to https://supabase.com → New Project. Pick any region close to your
   Railway region. Save the database password (you won't need it).
2. In the project, open **SQL Editor** → New Query.
3. Paste the contents of `backtest/paper/schema.sql` → **Run**. Should see
   "Success, no rows returned."
4. Open **Project Settings → API**. Copy these two:
   - `Project URL` → this is `SUPABASE_URL`
   - `service_role` key (under "Project API keys") → `SUPABASE_SERVICE_KEY`
     (this bypasses Row-Level Security, which is fine for a private
     internal-only project; do NOT commit it anywhere.)

---

## 2 · Push the repo to GitHub (5 min)

The repo isn't a git repo yet — Railway needs one to deploy.

```bash
cd /Users/yeonglimtan/Documents/MyT
git init
git add .
git status            # check .env files are NOT staged (they shouldn't be)
git commit -m "Initial commit: paper trading + Supabase sync"
```

Then create a private repo on GitHub (https://github.com/new) and follow the
"push existing repo" instructions GitHub shows you. Roughly:

```bash
git remote add origin git@github.com:<you>/<repo>.git
git branch -M main
git push -u origin main
```

---

## 3 · Railway service (10 min)

Important: your existing cTrader API on Railway uses files inside `API/`. The
new paper-trading service uses files at repo root, so they don't collide.

1. https://railway.app → **New Project** → **Deploy from GitHub repo** →
   pick the repo.
2. After it picks up the build: **Settings → Service** → set:
   - **Root Directory**: leave blank (use repo root). Files used:
     `Procfile`, `railway.json`, `requirements.txt`, `runtime.txt`,
     `nixpacks.toml`.
3. **Settings → Networking**: don't expose a domain. This is a worker, not a
   web service.
4. **Variables** → add:

   ```
   OANDA_API_TOKEN         = <your practice-account token>
   OANDA_ENV               = practice
   SUPABASE_URL            = <from step 1>
   SUPABASE_SERVICE_KEY    = <from step 1>
   PAPER_CONFIG            = backtest/configs/v4_donchian_2pair.yaml
   PAPER_RUN_NAME          = railway_v4_001
   PAPER_STARTING_EQUITY   = 10000
   PAPER_RISK              = 0.01
   ```

5. **Deploy**. Watch the logs — first tick should arrive within ~30 min on the
   next M30 boundary. You should see lines like:

   ```
   creating new paper-run state at /app/backtest/paper/runs/railway_v4_001
   tick #1 done: equity=$10000.00 open=0 pending=2 events=2
   ```

6. Open Supabase → Table editor → `runs`. You should see a row with
   `run_name = railway_v4_001` and `tick_count` rising over time.

---

## 4 · Local viewing (1 min)

Add to your local `backtest/.env`:

```
SUPABASE_URL=<same as Railway>
SUPABASE_SERVICE_KEY=<same as Railway>
```

(Your existing `OANDA_API_TOKEN` and `OANDA_ENV` are reused for candles.)

Install supabase-py once:

```bash
/opt/miniconda3/bin/pip install 'supabase>=2.0.0'
```

Then view:

```bash
cd /Users/yeonglimtan/Documents/MyT
/opt/miniconda3/bin/python3.13 -m backtest.paper.dashboard_remote \
    --run railway_v4_001 --fetch-candles --open
```

That:
- Pulls the latest state, positions, pending, decisions, trades from Supabase
- Refreshes OANDA candles into your local parquet store
- Writes `backtest/paper/runs/railway_v4_001/dashboard.html` + per-pair charts
- Opens the dashboard in your browser

To keep it auto-refreshing, add `--watch` (re-renders every 60s; browser's
own meta-refresh picks up the new file).

In the dashboard, **click any pair name** → opens its candlestick chart.
In the chart, **tick "Show paper trades"** → boxes for closed/open/pending
entries appear. Hover for details.

---

## Notes / gotchas

- **First tick delay**: the agent waits for the next M30 boundary + 45s
  before its first tick. So plan for up to ~30 min of "nothing visible yet"
  after deploy.
- **Cost**: Railway free tier is 500 hrs/month. 24/7 is ~720 hrs, so you'll
  want the Hobby plan (~$5/mo). Supabase free tier easily covers this use case.
- **State recovery**: if Railway restarts your container, the agent reads
  state from Supabase on startup — open positions and pending orders are
  preserved across restarts. No volume needed.
- **Multiple strategies**: spin up a second Railway service with the same env
  vars but a different `PAPER_RUN_NAME` (and different `PAPER_CONFIG` if
  desired). Both write to the same Supabase. Switch between them locally with
  the `--run` flag.
- **Stopping the agent**: in Railway, just stop the service. State is in
  Supabase — nothing lost.
- **Going live (later)**: this paper agent does NOT place real orders. It
  simulates fills against OANDA candles. To trade real money you'd extend
  `ticker.py:check_fill` / `_close_trade` to send to OANDA orders API.
