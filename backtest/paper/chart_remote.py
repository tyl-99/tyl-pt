"""
Per-pair candlestick chart renderer for paper trading.

Reads:
  - Candles from local parquet (the agent's incremental store, also re-fetchable
    from OANDA directly).
  - Trades / open positions / pending orders / decisions from Supabase if
    SUPABASE_URL is set, else from the local run-dir CSVs and state.json
    (lets you iterate without Supabase).

Writes:
  - <run_dir>/<PAIR>.html — self-contained, uses lightweight-charts via CDN.
"""

from __future__ import annotations

import datetime
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

from backtest.paper import db as paper_db
from backtest.paper.fetcher import find_parquet_for_pair


TEMPLATE_PATH = Path(__file__).parent / "template_paper_chart.html"


def _candles_payload(candles: pd.DataFrame) -> List[Dict[str, Any]]:
    out = []
    for ts, o, h, l, c in zip(
        candles["timestamp"], candles["open"], candles["high"],
        candles["low"], candles["close"]
    ):
        out.append({
            "time": int(pd.Timestamp(ts).timestamp()),
            "open": float(o), "high": float(h),
            "low": float(l),   "close": float(c),
        })
    return out


def _iso_to_unix(s: Optional[str]) -> Optional[int]:
    if not s:
        return None
    try:
        return int(pd.Timestamp(s).timestamp())
    except Exception:
        return None


def _build_items(
    trades_df: Optional[pd.DataFrame],
    open_positions: Dict[str, Dict[str, Any]],
    pending_orders: Dict[str, Dict[str, Any]],
    last_decisions: Dict[str, Dict[str, Any]],
    pair: str,
) -> List[Dict[str, Any]]:
    """Unified list of items to draw — closed trades, open position, pending order."""
    items: List[Dict[str, Any]] = []

    if trades_df is not None and not trades_df.empty:
        sub = trades_df[trades_df["pair"] == pair]
        for _, t in sub.iterrows():
            exit_reason = str(t.get("exit_reason") or "").lower()
            state = "closed_win" if exit_reason == "tp" else "closed_loss"
            items.append({
                "state": state,
                "side": str(t["side"]),
                "entry_time": _iso_to_unix(str(t["entry_time"])),
                "exit_time":  _iso_to_unix(str(t["exit_time"])),
                "entry_price": float(t["entry_price"]),
                "stop_loss":   float(t["stop_loss"]),
                "take_profit": float(t["take_profit"]),
                "exit_price":  float(t["exit_price"]) if pd.notna(t.get("exit_price")) else None,
                "exit_reason": exit_reason,
                "pips":       float(t["pips"])      if pd.notna(t.get("pips")) else None,
                "r_multiple": float(t["r_multiple"]) if pd.notna(t.get("r_multiple")) else None,
                "dollar_pl":  float(t["dollar_pl"]) if pd.notna(t.get("dollar_pl")) else None,
            })

    pos = open_positions.get(pair)
    if pos:
        # Unrealized P&L pulled from last_decision details if available.
        details = (last_decisions.get(pair) or {}).get("details") or {}
        unrealized = details.get("unrealized_pl_usd") if isinstance(details, dict) else None
        items.append({
            "state": "open",
            "side": pos["side"],
            "entry_time": _iso_to_unix(pos["entry_time"]),
            "entry_price": float(pos["entry_price"]),
            "stop_loss":   float(pos["stop_loss"]),
            "take_profit": float(pos["take_profit"]),
            "lots":        float(pos.get("lots") or 0),
            "unrealized_pl_usd": float(unrealized) if unrealized is not None else None,
        })

    pend = pending_orders.get(pair)
    if pend:
        items.append({
            "state": "pending",
            "side": pend["side"],
            "order_type": pend.get("order_type"),
            "signal_bar_time": _iso_to_unix(pend["signal_bar_time"]),
            "expires_after_bar_time": _iso_to_unix(pend["expires_after_bar_time"]),
            "expires_after_bar_time_iso": pend["expires_after_bar_time"],
            "entry_price": float(pend["entry_price"]),
            "stop_loss":   float(pend["stop_loss"]),
            "take_profit": float(pend["take_profit"]),
        })

    return items


def _pair_stats(trades_df: Optional[pd.DataFrame], pair: str) -> Dict[str, Any]:
    if trades_df is None or trades_df.empty:
        return {"trades": 0, "wins": 0, "win_rate": 0.0, "pl": 0.0}
    sub = trades_df[trades_df["pair"] == pair]
    if sub.empty:
        return {"trades": 0, "wins": 0, "win_rate": 0.0, "pl": 0.0}
    wins = int((sub["dollar_pl"] > 0).sum())
    return {
        "trades": len(sub),
        "wins": wins,
        "win_rate": wins / len(sub),
        "pl": float(sub["dollar_pl"].sum()),
    }


def _fmt_usd(x: float) -> str:
    if x > 0: return f"+${x:,.2f}"
    if x < 0: return f"-${abs(x):,.2f}"
    return f"${x:,.2f}"


def _cls(x: float) -> str:
    return "pos" if x > 0 else ("neg" if x < 0 else "dim")


def write_paper_chart(
    out_path: Path,
    pair: str,
    run_name: str,
    candles: pd.DataFrame,
    trades_df: Optional[pd.DataFrame],
    open_positions: Dict[str, Dict[str, Any]],
    pending_orders: Dict[str, Dict[str, Any]],
    last_decisions: Dict[str, Dict[str, Any]],
    granularity: str = "M30",
) -> Path:
    template = TEMPLATE_PATH.read_text()
    stats = _pair_stats(trades_df, pair)
    items = _build_items(trades_df, open_positions, pending_orders, last_decisions, pair)
    n_open = sum(1 for it in items if it["state"] == "open")
    n_pending = sum(1 for it in items if it["state"] == "pending")

    html = (
        template
        .replace("__PAIR__", pair)
        .replace("__RUN_NAME__", run_name)
        .replace("__GRANULARITY__", granularity)
        .replace("__N_TRADES__", str(stats["trades"]))
        .replace("__N_WINS__", str(stats["wins"]))
        .replace("__WIN_RATE__", f"{stats['win_rate']*100:.1f}%")
        .replace("__PL__", _fmt_usd(stats["pl"]))
        .replace("__PL_CLS__", _cls(stats["pl"]))
        .replace("__N_OPEN__", str(n_open))
        .replace("__N_PENDING__", str(n_pending))
        .replace("__CANDLES_JSON__", json.dumps(_candles_payload(candles)))
        .replace("__ITEMS_JSON__", json.dumps(items))
    )

    out_path = Path(out_path)
    out_path.write_text(html)
    return out_path


# -------- Data-source helpers (Supabase OR local) ---------------------------

def _load_local_trades(run_dir: Path) -> Optional[pd.DataFrame]:
    p = run_dir / "trades.csv"
    if not p.exists():
        return None
    return pd.read_csv(p)


def _load_local_state(run_dir: Path) -> Optional[Dict[str, Any]]:
    import json as _json
    p = run_dir / "state.json"
    if not p.exists():
        return None
    with open(p) as f:
        return _json.load(f)


def render_pair_from_supabase_or_local(
    run_dir: Path, run_name: str, pair: str, candles: pd.DataFrame,
) -> Path:
    """Pulls trade/pos/pending data from Supabase if available, else local files."""
    if paper_db.is_enabled():
        run_summary = paper_db.fetch_run_summary(run_name) or {}
        trades_data = paper_db.fetch_trades(run_name, pair=pair) or []
        trades_df = pd.DataFrame(trades_data) if trades_data else None
        open_positions = {p["pair"]: p for p in paper_db.fetch_open_positions(run_name)}
        pending_orders = {p["pair"]: p for p in paper_db.fetch_pending_orders(run_name)}
        last_decisions = {d["pair"]: d for d in paper_db.fetch_last_decisions(run_name)}
    else:
        trades_df = _load_local_trades(run_dir)
        state = _load_local_state(run_dir) or {}
        open_positions = state.get("open_positions") or {}
        pending_orders = state.get("pending_orders") or {}
        last_decisions = state.get("last_decision") or {}

    out_path = run_dir / f"{pair}.html"
    return write_paper_chart(
        out_path=out_path, pair=pair, run_name=run_name,
        candles=candles, trades_df=trades_df,
        open_positions=open_positions, pending_orders=pending_orders,
        last_decisions=last_decisions,
    )


def render_all_pairs(run_dir: Path, run_name: str, pairs: List[str]) -> List[Path]:
    """Convenience: render a chart for each pair using local parquet candles."""
    out_paths = []
    for pair in pairs:
        parquet_path = find_parquet_for_pair(pair)
        if parquet_path is None:
            continue
        candles = pd.read_parquet(parquet_path)
        out = render_pair_from_supabase_or_local(run_dir, run_name, pair, candles)
        out_paths.append(out)
    return out_paths
