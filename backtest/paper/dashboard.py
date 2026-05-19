"""
Generate a live paper-trading dashboard HTML from state.json + trades.csv + equity.csv.
Auto-refreshes every 60s so you can leave it open in a browser.
"""

from __future__ import annotations

import datetime
import json
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd


TEMPLATE_PATH = Path(__file__).parent / "template_paper_dashboard.html"


def _fmt_usd(x: float, signed: bool = True) -> str:
    if signed and x > 0:
        return f"+${x:,.2f}"
    if x < 0:
        return f"-${abs(x):,.2f}"
    return f"${x:,.2f}"


def _cls(x: float) -> str:
    if x > 0:
        return "pos"
    if x < 0:
        return "neg"
    return ""


def _relative_time(iso_str: str, now: datetime.datetime) -> str:
    if not iso_str:
        return "-"
    try:
        ts = datetime.datetime.fromisoformat(iso_str)
    except Exception:
        return iso_str
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=datetime.timezone.utc)
    delta = (now - ts).total_seconds()
    if delta < 60: return "just now"
    if delta < 3600: return f"{int(delta // 60)} min ago"
    if delta < 86400: return f"{int(delta // 3600)}h ago"
    return ts.strftime("%Y-%m-%d %H:%M UTC")


def _open_positions_html(state: dict) -> str:
    rows = []
    for pair, pos in (state.get("open_positions") or {}).items():
        last_dec = (state.get("last_decision") or {}).get(pair, {})
        details = last_dec.get("details") if isinstance(last_dec, dict) else None
        unrealized = details.get("unrealized_pl_usd") if details and isinstance(details, dict) else None
        unrealized_pips = details.get("unrealized_pips") if details and isinstance(details, dict) else None
        side = pos["side"]
        side_cls = "pos" if side == "BUY" else "neg"
        u_cls = _cls(unrealized) if unrealized is not None else ""
        rows.append(
            f"<tr><td>{pair}</td>"
            f"<td class='{side_cls}'>{side}</td>"
            f"<td class='num'>{pos['lots']:.4f}</td>"
            f"<td class='num'>{pos['entry_price']:.5f}</td>"
            f"<td class='num'>{pos['stop_loss']:.5f}</td>"
            f"<td class='num'>{pos['take_profit']:.5f}</td>"
            f"<td class='num {u_cls}'>{(f'{unrealized_pips:+.1f}') if unrealized_pips is not None else '-'}</td>"
            f"<td class='num {u_cls}'>{_fmt_usd(unrealized) if unrealized is not None else '-'}</td>"
            "</tr>"
        )
    if not rows:
        return "<tr><td colspan='8' class='dim' style='text-align:center;padding:14px;'>none</td></tr>"
    return "\n".join(rows)


def _pending_html(state: dict) -> str:
    rows = []
    for pair, pend in (state.get("pending_orders") or {}).items():
        if pend is None:
            continue
        rows.append(
            f"<tr><td>{pair}</td>"
            f"<td>{pend['side']} {pend['order_type']}</td>"
            f"<td class='num'>{pend['entry_price']:.5f}</td>"
            f"<td class='num'>{pend['stop_loss']:.5f}</td>"
            f"<td class='num'>{pend['take_profit']:.5f}</td>"
            f"<td class='dim'>expires {pend['expires_after_bar_time'][:16]}</td>"
            "</tr>"
        )
    if not rows:
        return "<tr><td colspan='6' class='dim' style='text-align:center;padding:14px;'>none</td></tr>"
    return "\n".join(rows)


def _decisions_html(state: dict) -> str:
    rows = []
    for pair, dec in (state.get("last_decision") or {}).items():
        if not dec:
            continue
        bar_time = dec.get("bar_time", "")
        decision = dec.get("decision", "")
        reason = dec.get("reason") or ""
        details = dec.get("details") or {}
        side_cls = "pos" if decision.startswith("BUY") else ("neg" if decision.startswith("SELL") else "dim")
        detail_str = ""
        if isinstance(details, dict) and details:
            parts = []
            for k in ("entry", "sl", "tp", "lots", "unrealized_pl_usd", "unrealized_pips"):
                if k in details and details[k] is not None:
                    if k == "unrealized_pl_usd":
                        parts.append(f"P&L {_fmt_usd(details[k])}")
                    elif k == "unrealized_pips":
                        parts.append(f"{details[k]:+.1f} pips")
                    elif k == "lots":
                        parts.append(f"{details[k]:.4f} lots")
                    else:
                        parts.append(f"{k}={details[k]:.5f}")
            detail_str = " · ".join(parts)
        rows.append(
            f"<tr><td class='dim'>{bar_time[:16]}</td>"
            f"<td>{pair}</td>"
            f"<td class='{side_cls}'>{decision}</td>"
            f"<td class='dim'>{detail_str or reason}</td>"
            "</tr>"
        )
    if not rows:
        return "<tr><td colspan='4' class='dim' style='text-align:center;padding:14px;'>no decisions yet</td></tr>"
    return "\n".join(rows)


def _trades_html(run_dir: Path, n: int = 12) -> str:
    p = run_dir / "trades.csv"
    if not p.exists():
        return "<tr><td colspan='7' class='dim' style='text-align:center;padding:14px;'>no closed trades yet</td></tr>"
    t = pd.read_csv(p)
    t = t.tail(n).iloc[::-1]
    rows = []
    for _, r in t.iterrows():
        side_cls = "pos" if r["side"] == "BUY" else "neg"
        pl = float(r["dollar_pl"])
        pl_cls = _cls(pl)
        rows.append(
            f"<tr><td class='dim'>{str(r['entry_time'])[:16]}</td>"
            f"<td>{r['pair']}</td>"
            f"<td class='{side_cls}'>{r['side']}</td>"
            f"<td class='num'>{float(r['entry_price']):.5f}</td>"
            f"<td class='num'>{float(r['exit_price']):.5f}</td>"
            f"<td class='num {pl_cls}'>{float(r['pips']):+.1f}</td>"
            f"<td class='num {pl_cls}'>{_fmt_usd(pl)}</td></tr>"
        )
    return "\n".join(rows)


def _summary_stats(run_dir: Path, state: dict) -> Dict[str, Any]:
    p = run_dir / "trades.csv"
    if not p.exists():
        return {"trades": 0, "wins": 0, "win_rate": 0.0, "total_pl": 0.0}
    t = pd.read_csv(p)
    if t.empty:
        return {"trades": 0, "wins": 0, "win_rate": 0.0, "total_pl": 0.0}
    wins = int((t["dollar_pl"] > 0).sum())
    return {
        "trades": len(t),
        "wins": wins,
        "win_rate": wins / len(t),
        "total_pl": float(t["dollar_pl"].sum()),
    }


def write_paper_dashboard(run_dir: Path) -> Path:
    run_dir = Path(run_dir)
    state_path = run_dir / "state.json"
    if not state_path.exists():
        raise FileNotFoundError(f"No state.json in {run_dir}")
    with open(state_path) as f:
        state = json.load(f)

    now = datetime.datetime.now(datetime.timezone.utc)
    stats = _summary_stats(run_dir, state)
    starting = float(state.get("starting_equity", 10000))
    current = float(state.get("current_equity", starting))
    return_pct = (current - starting) / starting if starting else 0.0

    template = TEMPLATE_PATH.read_text()
    html = (
        template
        .replace("__RUN_NAME__", state.get("run_name", "paper"))
        .replace("__STARTED_AT__", str(state.get("started_at", ""))[:16])
        .replace("__LAST_TICK_REL__", _relative_time(state.get("last_tick_at", ""), now))
        .replace("__LAST_TICK_ABS__", str(state.get("last_tick_at", ""))[:19])
        .replace("__TICK_COUNT__", str(state.get("tick_count", 0)))
        .replace("__PAIRS__", ", ".join(state.get("pairs", [])))
        .replace("__STARTING_EQUITY__", f"{starting:,.2f}")
        .replace("__CURRENT_EQUITY__", f"{current:,.2f}")
        .replace("__RETURN_PCT__", f"{return_pct*100:+.2f}%")
        .replace("__RETURN_CLASS__", _cls(current - starting))
        .replace("__N_TRADES__", str(stats["trades"]))
        .replace("__N_WINS__", str(stats["wins"]))
        .replace("__WIN_RATE__", f"{stats['win_rate']*100:.1f}%")
        .replace("__TOTAL_PL__", _fmt_usd(stats["total_pl"]))
        .replace("__TOTAL_PL_CLASS__", _cls(stats["total_pl"]))
        .replace("__N_OPEN__", str(len(state.get("open_positions") or {})))
        .replace("__N_PENDING__", str(len([p for p in (state.get("pending_orders") or {}).values() if p])))
        .replace("__OPEN_POSITIONS_ROWS__", _open_positions_html(state))
        .replace("__PENDING_ROWS__", _pending_html(state))
        .replace("__DECISIONS_ROWS__", _decisions_html(state))
        .replace("__TRADES_ROWS__", _trades_html(run_dir))
        .replace("__GENERATED_AT__", now.isoformat(timespec="seconds"))
    )

    out = run_dir / "dashboard.html"
    out.write_text(html)
    return out
