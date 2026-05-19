"""
Static-HTML dashboard for a backtest run.

Reads summary.json, trades.csv, equity.csv from a run directory and writes
report.html into the same directory. Per-pair candlestick HTML files are
referenced via [view] links and assumed to live alongside report.html.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd


TEMPLATE_PATH = Path(__file__).parent / "template_dashboard.html"


def _fmt_usd(x: float, signed: bool = True) -> str:
    if signed and x > 0:
        return f"+${x:,.0f}"
    if x < 0:
        return f"-${abs(x):,.0f}"
    return f"${x:,.0f}"


def _fmt_pct(x: float) -> str:
    return f"{x*100:.1f}%"


def _cls(x: float) -> str:
    if x > 0:
        return "pos"
    if x < 0:
        return "neg"
    return ""


def _equity_payload(equity_df: pd.DataFrame, starting_equity: float) -> List[Dict[str, Any]]:
    """[{time: unix-sec, value: equity}], sorted ascending, unique times."""
    out = []
    seen = set()
    # Use the first real equity timestamp (drop the synthetic "START" row's null ts).
    df = equity_df.dropna(subset=["timestamp"]).copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    df = df.sort_values("timestamp")
    if df.empty:
        return out
    # Anchor at one bar before the first trade exit with starting equity.
    first_ts = df["timestamp"].iloc[0] - pd.Timedelta(minutes=30)
    out.append({"time": int(first_ts.timestamp()), "value": float(starting_equity)})
    seen.add(out[0]["time"])
    for ts, eq in zip(df["timestamp"], df["equity"]):
        unix = int(pd.Timestamp(ts).timestamp())
        # lightweight-charts requires strictly-increasing unique times.
        while unix in seen:
            unix += 1
        seen.add(unix)
        out.append({"time": unix, "value": float(eq)})
    return out


def _pair_rows(per_pair: Dict[str, Any]) -> str:
    rows = []
    for pair in sorted(per_pair):
        s = per_pair[pair]
        pl = float(s["total_pl"])
        rows.append(
            f"<tr>"
            f"<td>{pair}</td>"
            f"<td class='num'>{int(s['trades'])}</td>"
            f"<td class='num'>{_fmt_pct(s['win_rate'])}</td>"
            f"<td class='num {_cls(pl)}'>{_fmt_usd(pl)}</td>"
            f"<td class='num neg'>{_fmt_usd(-float(s['max_drawdown_usd']))}</td>"
            f"<td class='num {_cls(s['avg_r'])}'>{float(s['avg_r']):+.2f}R</td>"
            f"<td><a href='{pair}.html'>view chart →</a></td>"
            f"</tr>"
        )
    return "\n".join(rows)


def _extreme_rows(trades_df: pd.DataFrame, n_each: int = 5) -> str:
    if trades_df.empty:
        return "<tr><td colspan='5' class='num'>no trades</td></tr>"
    sorted_df = trades_df.sort_values("r_multiple", ascending=False)
    top = sorted_df.head(n_each)
    bot = sorted_df.tail(n_each).iloc[::-1]
    combined = pd.concat([top, bot])
    rows = []
    for _, t in combined.iterrows():
        when = pd.Timestamp(t["entry_time"]).strftime("%Y-%m-%d %H:%M") if pd.notna(t["entry_time"]) else ""
        r = float(t["r_multiple"])
        dpl = float(t["dollar_pl"])
        rows.append(
            f"<tr>"
            f"<td>{when}</td>"
            f"<td>{t['pair']}</td>"
            f"<td>{t['side']}</td>"
            f"<td class='num {_cls(r)}'>{r:+.2f}</td>"
            f"<td class='num {_cls(dpl)}'>{_fmt_usd(dpl)}</td>"
            f"</tr>"
        )
    return "\n".join(rows)


def write_dashboard(run_dir: Path) -> Path:
    run_dir = Path(run_dir)
    summary = json.loads((run_dir / "summary.json").read_text())
    trades_df = pd.read_csv(run_dir / "trades.csv", parse_dates=["entry_time", "exit_time"])
    equity_df = pd.read_csv(run_dir / "equity.csv")

    cfg = summary.get("config", {})
    pairs = cfg.get("pairs", list(summary.get("per_pair", {}).keys()))
    granularity = cfg.get("granularity", "M30")
    date_from = cfg.get("date_from", "")
    date_to = cfg.get("date_to", "")
    starting_equity = float(summary["starting_equity"])
    expiration_bars = cfg.get("expiration_bars", 1)

    r_values = [float(r) for r in trades_df["r_multiple"].dropna().tolist()] if not trades_df.empty else []

    html = TEMPLATE_PATH.read_text()
    replacements = {
        "__RUN_ID__": run_dir.name,
        "__PAIRS__": ", ".join(pairs),
        "__GRANULARITY__": granularity,
        "__DATE_RANGE__": f"{date_from} to {date_to}" if date_from else "",
        "__STARTING_EQUITY__": f"{starting_equity:,.0f}",
        "__PL__": _fmt_usd(summary["total_pl"]),
        "__PL_CLASS__": _cls(summary["total_pl"]),
        "__TOTAL_RETURN__": _fmt_pct(summary["total_return_pct"]),
        "__WIN_RATE__": _fmt_pct(summary["win_rate"]),
        "__N_WINS__": str(int(summary["wins"])),
        "__N_TRADES__": str(int(summary["total_trades"])),
        "__MAX_DD__": _fmt_usd(-summary["max_drawdown_usd"]),
        "__MAX_DD_PCT__": _fmt_pct(summary["max_drawdown_pct"]),
        "__SHARPE__": f"{summary['sharpe']:.2f}",
        "__SHARPE_CLASS__": _cls(summary["sharpe"]),
        "__PROFIT_FACTOR__": f"{summary['profit_factor']:.2f}",
        "__PF_CLASS__": _cls(summary["profit_factor"] - 1.0),
        "__PAIR_ROWS__": _pair_rows(summary.get("per_pair", {})),
        "__EXTREME_ROWS__": _extreme_rows(trades_df),
        "__EQUITY_JSON__": json.dumps(_equity_payload(equity_df, starting_equity)),
        "__R_VALUES_JSON__": json.dumps(r_values),
        "__SAME_BAR_EXITS__": str(int(summary.get("same_bar_exits", 0))),
        "__EXPIRATION_BARS__": str(expiration_bars),
        "__GENERATED_AT__": summary.get("generated_at", datetime.utcnow().isoformat() + "Z"),
    }
    for k, v in replacements.items():
        html = html.replace(k, str(v))

    out = run_dir / "report.html"
    out.write_text(html)
    return out
