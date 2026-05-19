"""
Per-pair candlestick HTML generator using TradingView lightweight-charts.

One self-contained HTML file per pair, all data inlined as JSON. No server.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd


TEMPLATE_PATH = Path(__file__).parent / "template_chart.html"


def _candles_payload(candles: pd.DataFrame) -> List[Dict[str, Any]]:
    """Convert OHLC DataFrame to lightweight-charts bar format. Times are unix seconds."""
    out = []
    for ts, o, h, l, c in zip(
        candles["timestamp"], candles["open"], candles["high"], candles["low"], candles["close"]
    ):
        out.append({
            "time": int(pd.Timestamp(ts).timestamp()),
            "open": float(o), "high": float(h), "low": float(l), "close": float(c),
        })
    return out


def _trades_payload(trades_df: pd.DataFrame, pair: str) -> List[Dict[str, Any]]:
    if trades_df.empty:
        return []
    df = trades_df[trades_df["pair"] == pair]
    out = []
    for _, t in df.iterrows():
        entry_ts = pd.Timestamp(t["entry_time"]).timestamp() if pd.notna(t["entry_time"]) else None
        exit_ts = pd.Timestamp(t["exit_time"]).timestamp() if pd.notna(t["exit_time"]) else None
        if entry_ts is None:
            continue
        out.append({
            "entry_time": int(entry_ts),
            "exit_time": int(exit_ts) if exit_ts is not None else None,
            "side": str(t["side"]),
            "entry_price": float(t["entry_price"]),
            "exit_price": float(t["exit_price"]) if pd.notna(t["exit_price"]) else None,
            "stop_loss": float(t["stop_loss"]),
            "take_profit": float(t["take_profit"]),
            "exit_reason": str(t["exit_reason"]) if pd.notna(t["exit_reason"]) else None,
            "pips": float(t["pips"]) if pd.notna(t["pips"]) else 0.0,
            "r_multiple": float(t["r_multiple"]) if pd.notna(t["r_multiple"]) else 0.0,
        })
    return out


def _fmt_pct(x: float) -> str:
    return f"{x*100:.1f}%"


def _fmt_usd(x: float) -> str:
    sign = "+" if x > 0 else ""
    return f"{sign}${x:,.0f}"


def write_pair_chart(
    out_path: Path,
    pair: str,
    candles: pd.DataFrame,
    trades_df: pd.DataFrame,
    pair_stats: Dict[str, Any],
    granularity: str,
) -> Path:
    template = TEMPLATE_PATH.read_text()

    date_from = pd.Timestamp(candles["timestamp"].iloc[0]).date()
    date_to = pd.Timestamp(candles["timestamp"].iloc[-1]).date()

    n_trades = int(pair_stats.get("trades", 0))
    n_wins = int(pair_stats.get("wins", 0))
    win_rate = float(pair_stats.get("win_rate", 0.0))
    pl = float(pair_stats.get("total_pl", 0.0))
    max_dd = float(pair_stats.get("max_drawdown_usd", 0.0))
    avg_r = float(pair_stats.get("avg_r", 0.0))

    html = (
        template
        .replace("__PAIR__", pair)
        .replace("__GRANULARITY__", granularity)
        .replace("__DATE_RANGE__", f"{date_from} to {date_to}")
        .replace("__N_TRADES__", str(n_trades))
        .replace("__N_WINS__", str(n_wins))
        .replace("__WIN_RATE__", _fmt_pct(win_rate))
        .replace("__PL__", _fmt_usd(pl))
        .replace("__MAX_DD__", _fmt_usd(-max_dd))
        .replace("__AVG_R__", f"{avg_r:+.2f}")
        .replace("__CANDLES_JSON__", json.dumps(_candles_payload(candles)))
        .replace("__TRADES_JSON__", json.dumps(_trades_payload(trades_df, pair)))
    )

    out_path = Path(out_path)
    out_path.write_text(html)
    return out_path
