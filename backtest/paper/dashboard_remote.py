"""
Render the paper-trading dashboard from Supabase (or local files as fallback).

This is the local "view" tool. You run it on your laptop:

    python -m backtest.paper.dashboard_remote --run <run_name>
    python -m backtest.paper.dashboard_remote --run <run_name> --open
    python -m backtest.paper.dashboard_remote --run <run_name> --watch

It writes (and re-writes on --watch):
    backtest/paper/runs/<run_name>/dashboard.html      ← main dashboard
    backtest/paper/runs/<run_name>/<PAIR>.html         ← one per pair, with chart

Open the dashboard in your browser; clicking a pair name opens its chart.

Data source priority:
    1. Supabase, if SUPABASE_URL + SUPABASE_SERVICE_KEY / SUPABASE_ANON_KEY set
    2. Local files (state.json + CSVs) in the run dir — useful for local dev
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import sys
import time
import webbrowser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

# Make `backtest.*` importable when run as a script.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backtest.paper import db as paper_db
from backtest.paper.chart_remote import render_pair_from_supabase_or_local
from backtest.paper.fetcher import find_parquet_for_pair, refresh_pair


logger = logging.getLogger("paper_dashboard_remote")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")

PAPER_RUNS_DIR = Path(__file__).resolve().parent / "runs"
TEMPLATE_PATH = Path(__file__).parent / "template_paper_dashboard.html"


# ---------- Source-agnostic data load --------------------------------------

def _load_from_supabase(run_name: str) -> Optional[Dict[str, Any]]:
    summary = paper_db.fetch_run_summary(run_name)
    if not summary:
        return None
    return {
        "run": summary,
        "open_positions": {p["pair"]: p for p in paper_db.fetch_open_positions(run_name)},
        "pending_orders": {p["pair"]: p for p in paper_db.fetch_pending_orders(run_name)},
        "last_decisions": {d["pair"]: d for d in paper_db.fetch_last_decisions(run_name)},
        "trades_df": pd.DataFrame(paper_db.fetch_trades(run_name) or []),
    }


def _load_from_local(run_dir: Path, run_name: str) -> Optional[Dict[str, Any]]:
    state_path = run_dir / "state.json"
    if not state_path.exists():
        return None
    state = json.loads(state_path.read_text())
    trades_p = run_dir / "trades.csv"
    trades_df = pd.read_csv(trades_p) if trades_p.exists() else pd.DataFrame()
    return {
        "run": {
            "run_name": state.get("run_name"),
            "pairs": state.get("pairs", []),
            "starting_equity": state.get("starting_equity"),
            "current_equity": state.get("current_equity"),
            "started_at": state.get("started_at"),
            "last_tick_at": state.get("last_tick_at"),
            "tick_count": state.get("tick_count", 0),
        },
        "open_positions": state.get("open_positions") or {},
        "pending_orders": state.get("pending_orders") or {},
        "last_decisions": state.get("last_decision") or {},
        "trades_df": trades_df,
    }


def load_data(run_dir: Path, run_name: str) -> Optional[Dict[str, Any]]:
    if paper_db.is_enabled():
        d = _load_from_supabase(run_name)
        if d is not None:
            return d
        logger.warning("Supabase has no run named %r, falling back to local", run_name)
    return _load_from_local(run_dir, run_name)


# ---------- HTML helpers (mirrors backtest/paper/dashboard.py) -------------

def _fmt_usd(x: float, signed: bool = True) -> str:
    if signed and x > 0: return f"+${x:,.2f}"
    if x < 0: return f"-${abs(x):,.2f}"
    return f"${x:,.2f}"


def _cls(x: float) -> str:
    return "pos" if x > 0 else ("neg" if x < 0 else "")


def _relative_time(iso_str: Optional[str], now: datetime.datetime) -> str:
    if not iso_str: return "-"
    try:
        ts = datetime.datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
    except Exception:
        return iso_str
    if ts.tzinfo is None: ts = ts.replace(tzinfo=datetime.timezone.utc)
    delta = (now - ts).total_seconds()
    if delta < 60: return "just now"
    if delta < 3600: return f"{int(delta // 60)} min ago"
    if delta < 86400: return f"{int(delta // 3600)}h ago"
    return ts.strftime("%Y-%m-%d %H:%M UTC")


def _pair_link(pair: str) -> str:
    return f"<a href='{pair}.html' style='color:#4d9eff;text-decoration:none;'>{pair}</a>"


def _open_positions_html(open_positions: Dict[str, Any], last_decisions: Dict[str, Any]) -> str:
    rows = []
    for pair, pos in open_positions.items():
        last_dec = last_decisions.get(pair) or {}
        details = last_dec.get("details") if isinstance(last_dec, dict) else None
        unrealized = details.get("unrealized_pl_usd") if isinstance(details, dict) else None
        unrealized_pips = details.get("unrealized_pips") if isinstance(details, dict) else None
        side = pos["side"]
        side_cls = "pos" if side == "BUY" else "neg"
        u_cls = _cls(unrealized) if unrealized is not None else ""
        rows.append(
            f"<tr><td>{_pair_link(pair)}</td>"
            f"<td class='{side_cls}'>{side}</td>"
            f"<td class='num'>{float(pos['lots']):.4f}</td>"
            f"<td class='num'>{float(pos['entry_price']):.5f}</td>"
            f"<td class='num'>{float(pos['stop_loss']):.5f}</td>"
            f"<td class='num'>{float(pos['take_profit']):.5f}</td>"
            f"<td class='num {u_cls}'>{(f'{unrealized_pips:+.1f}') if unrealized_pips is not None else '-'}</td>"
            f"<td class='num {u_cls}'>{_fmt_usd(unrealized) if unrealized is not None else '-'}</td>"
            "</tr>"
        )
    if not rows:
        return "<tr><td colspan='8' class='dim' style='text-align:center;padding:14px;'>none</td></tr>"
    return "\n".join(rows)


def _pending_html(pending_orders: Dict[str, Any]) -> str:
    rows = []
    for pair, pend in pending_orders.items():
        if not pend: continue
        rows.append(
            f"<tr><td>{_pair_link(pair)}</td>"
            f"<td>{pend['side']} {pend['order_type']}</td>"
            f"<td class='num'>{float(pend['entry_price']):.5f}</td>"
            f"<td class='num'>{float(pend['stop_loss']):.5f}</td>"
            f"<td class='num'>{float(pend['take_profit']):.5f}</td>"
            f"<td class='dim'>expires {str(pend['expires_after_bar_time'])[:16]}</td>"
            "</tr>"
        )
    if not rows:
        return "<tr><td colspan='6' class='dim' style='text-align:center;padding:14px;'>none</td></tr>"
    return "\n".join(rows)


def _decisions_html(last_decisions: Dict[str, Any]) -> str:
    rows = []
    for pair, dec in last_decisions.items():
        if not dec: continue
        bar_time = dec.get("bar_time", "")
        decision = dec.get("decision", "")
        reason = dec.get("reason") or ""
        details = dec.get("details") or {}
        side_cls = ("pos" if decision.startswith("BUY") else
                    "neg" if decision.startswith("SELL") else "dim")
        detail_str = ""
        if isinstance(details, dict) and details:
            parts = []
            for k in ("entry", "sl", "tp", "lots", "unrealized_pl_usd", "unrealized_pips"):
                if k in details and details[k] is not None:
                    if k == "unrealized_pl_usd":
                        parts.append(f"P&L {_fmt_usd(float(details[k]))}")
                    elif k == "unrealized_pips":
                        parts.append(f"{float(details[k]):+.1f} pips")
                    elif k == "lots":
                        parts.append(f"{float(details[k]):.4f} lots")
                    else:
                        parts.append(f"{k}={float(details[k]):.5f}")
            detail_str = " · ".join(parts)
        rows.append(
            f"<tr><td class='dim'>{str(bar_time)[:16]}</td>"
            f"<td>{_pair_link(pair)}</td>"
            f"<td class='{side_cls}'>{decision}</td>"
            f"<td class='dim'>{detail_str or reason}</td>"
            "</tr>"
        )
    if not rows:
        return "<tr><td colspan='4' class='dim' style='text-align:center;padding:14px;'>no decisions yet</td></tr>"
    return "\n".join(rows)


def _trades_html(trades_df: pd.DataFrame, n: int = 12) -> str:
    if trades_df is None or trades_df.empty:
        return "<tr><td colspan='7' class='dim' style='text-align:center;padding:14px;'>no closed trades yet</td></tr>"
    t = trades_df.tail(n).iloc[::-1] if "entry_time" not in trades_df.columns else \
        trades_df.sort_values("entry_time", ascending=False).head(n)
    rows = []
    for _, r in t.iterrows():
        side_cls = "pos" if r["side"] == "BUY" else "neg"
        pl = float(r["dollar_pl"])
        pl_cls = _cls(pl)
        rows.append(
            f"<tr><td class='dim'>{str(r['entry_time'])[:16]}</td>"
            f"<td>{_pair_link(str(r['pair']))}</td>"
            f"<td class='{side_cls}'>{r['side']}</td>"
            f"<td class='num'>{float(r['entry_price']):.5f}</td>"
            f"<td class='num'>{float(r['exit_price']):.5f}</td>"
            f"<td class='num {pl_cls}'>{float(r['pips']):+.1f}</td>"
            f"<td class='num {pl_cls}'>{_fmt_usd(pl)}</td></tr>"
        )
    return "\n".join(rows)


def _summary_stats(trades_df: pd.DataFrame) -> Dict[str, Any]:
    if trades_df is None or trades_df.empty:
        return {"trades": 0, "wins": 0, "win_rate": 0.0, "total_pl": 0.0}
    wins = int((trades_df["dollar_pl"] > 0).sum())
    return {
        "trades": len(trades_df),
        "wins": wins,
        "win_rate": wins / len(trades_df),
        "total_pl": float(trades_df["dollar_pl"].sum()),
    }


# ---------- Render entry point ---------------------------------------------

def render_dashboard(run_dir: Path, data: Dict[str, Any]) -> Path:
    run = data["run"]
    open_positions = data["open_positions"]
    pending_orders = data["pending_orders"]
    last_decisions = data["last_decisions"]
    trades_df = data["trades_df"]

    now = datetime.datetime.now(datetime.timezone.utc)
    stats = _summary_stats(trades_df)
    starting = float(run.get("starting_equity", 10000))
    current = float(run.get("current_equity", starting))
    return_pct = (current - starting) / starting if starting else 0.0

    template = TEMPLATE_PATH.read_text()
    pending_count = len([p for p in pending_orders.values() if p])
    html = (
        template
        .replace("__RUN_NAME__", str(run.get("run_name", "paper")))
        .replace("__STARTED_AT__", str(run.get("started_at", ""))[:16])
        .replace("__LAST_TICK_REL__", _relative_time(run.get("last_tick_at"), now))
        .replace("__LAST_TICK_ABS__", str(run.get("last_tick_at", ""))[:19])
        .replace("__TICK_COUNT__", str(run.get("tick_count", 0)))
        .replace("__PAIRS__", ", ".join(run.get("pairs", [])))
        .replace("__STARTING_EQUITY__", f"{starting:,.2f}")
        .replace("__CURRENT_EQUITY__", f"{current:,.2f}")
        .replace("__RETURN_PCT__", f"{return_pct*100:+.2f}%")
        .replace("__RETURN_CLASS__", _cls(current - starting))
        .replace("__N_TRADES__", str(stats["trades"]))
        .replace("__N_WINS__", str(stats["wins"]))
        .replace("__WIN_RATE__", f"{stats['win_rate']*100:.1f}%")
        .replace("__TOTAL_PL__", _fmt_usd(stats["total_pl"]))
        .replace("__TOTAL_PL_CLASS__", _cls(stats["total_pl"]))
        .replace("__N_OPEN__", str(len(open_positions)))
        .replace("__N_PENDING__", str(pending_count))
        .replace("__OPEN_POSITIONS_ROWS__", _open_positions_html(open_positions, last_decisions))
        .replace("__PENDING_ROWS__", _pending_html(pending_orders))
        .replace("__DECISIONS_ROWS__", _decisions_html(last_decisions))
        .replace("__TRADES_ROWS__", _trades_html(trades_df))
        .replace("__GENERATED_AT__", now.isoformat(timespec="seconds"))
    )

    out = run_dir / "dashboard.html"
    out.write_text(html)
    return out


def render_pair_charts(run_dir: Path, run_name: str, pairs: List[str],
                       fetch_latest: bool = False) -> List[Path]:
    out = []
    for pair in pairs:
        if fetch_latest:
            try:
                refresh_pair(pair)
            except Exception as e:
                logger.warning("OANDA refresh failed for %s: %s", pair, e)
        parquet_path = find_parquet_for_pair(pair)
        if parquet_path is None:
            logger.warning("no parquet candles for %s — skipping chart", pair)
            continue
        candles = pd.read_parquet(parquet_path)
        path = render_pair_from_supabase_or_local(run_dir, run_name, pair, candles)
        out.append(path)
    return out


def render_once(run_name: str, fetch_latest: bool = False) -> Optional[Path]:
    run_dir = PAPER_RUNS_DIR / run_name
    run_dir.mkdir(parents=True, exist_ok=True)
    data = load_data(run_dir, run_name)
    if data is None:
        logger.error("no data found for run %r (checked Supabase + %s)", run_name, run_dir)
        return None
    pairs = data["run"].get("pairs") or []
    render_pair_charts(run_dir, run_name, pairs, fetch_latest=fetch_latest)
    return render_dashboard(run_dir, data)


def main():
    p = argparse.ArgumentParser(description="Render paper-trading dashboard locally")
    p.add_argument("--run", required=True, help="run_name to view")
    p.add_argument("--open", action="store_true", help="Open dashboard.html in browser")
    p.add_argument("--watch", action="store_true",
                   help="Re-render every --interval seconds (default 60)")
    p.add_argument("--interval", type=int, default=60)
    p.add_argument("--fetch-candles", action="store_true",
                   help="Also call OANDA to refresh candles before rendering charts")
    args = p.parse_args()

    out = render_once(args.run, fetch_latest=args.fetch_candles)
    if out is None:
        sys.exit(1)
    logger.info("dashboard → %s", out)
    if args.open:
        webbrowser.open(out.as_uri())

    if args.watch:
        logger.info("watching — re-render every %ds (Ctrl-C to stop)", args.interval)
        try:
            while True:
                time.sleep(args.interval)
                out = render_once(args.run, fetch_latest=args.fetch_candles)
                if out:
                    logger.info("re-rendered %s", out)
        except KeyboardInterrupt:
            logger.info("stopped")


if __name__ == "__main__":
    main()
