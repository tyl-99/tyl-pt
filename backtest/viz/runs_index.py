"""
Runs index page — scans backtest/runs/* for summary.json and renders a single
sortable HTML table with every past run's key stats and the strategy params
that were used.

Auto-regenerated at the end of every run.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


TEMPLATE_PATH = Path(__file__).parent / "template_index.html"


def _fmt_usd(x: Optional[float]) -> str:
    if x is None:
        return "-"
    if x > 0:
        return f"+${x:,.0f}"
    if x < 0:
        return f"-${abs(x):,.0f}"
    return "$0"


def _fmt_pct(x: Optional[float]) -> str:
    return "-" if x is None else f"{x*100:.1f}%"


def _parse_iso(s: str) -> Optional[datetime]:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def _relative_time(ts: Optional[datetime], now: datetime) -> str:
    if ts is None:
        return "-"
    delta = (now - ts).total_seconds()
    if delta < 0:
        return "just now"
    if delta < 60:
        return "just now"
    if delta < 3600:
        return f"{int(delta // 60)} min ago"
    if delta < 86400:
        return f"{int(delta // 3600)}h ago"
    if delta < 86400 * 7:
        return f"{int(delta // 86400)}d ago"
    return ts.strftime("%Y-%m-%d %H:%M")


def _safe_get(d: dict, *path, default=None):
    cur = d
    for p in path:
        if not isinstance(cur, dict) or p not in cur:
            return default
        cur = cur[p]
    return cur


def _load_runs(runs_dir: Path) -> List[Dict[str, Any]]:
    rows = []
    for summary_path in sorted(runs_dir.glob("*/summary.json")):
        try:
            summary = json.loads(summary_path.read_text())
        except Exception:
            continue
        run_dir = summary_path.parent
        cfg = summary.get("config", {})
        params = cfg.get("strategy_params", {})
        overrides = cfg.get("strategy_overrides", {})
        rows.append({
            "run_name": run_dir.name,
            "generated_at": summary.get("generated_at", ""),
            "generated_dt": _parse_iso(summary.get("generated_at", "")),
            "pairs": ",".join(cfg.get("pairs", [])),
            "date_from": cfg.get("date_from", ""),
            "date_to": cfg.get("date_to", ""),
            "rr": _safe_get(params, "risk_reward_ratio"),
            "sl_buf": _safe_get(params, "sl_buffer_pips"),
            "rsi_lo": _safe_get(params, "rsi_oversold"),
            "rsi_hi": _safe_get(params, "rsi_overbought"),
            "zone_w": _safe_get(params, "zone_width_max_pips"),
            "vol_filt": _safe_get(params, "enable_volume_filter"),
            "sess_filt": _safe_get(params, "enable_session_hours_filter"),
            "trades": summary.get("total_trades", 0),
            "wins": summary.get("wins", 0),
            "win_rate": summary.get("win_rate", 0.0),
            "pl": summary.get("total_pl", 0.0),
            "return_pct": summary.get("total_return_pct", 0.0),
            "max_dd": summary.get("max_drawdown_usd", 0.0),
            "sharpe": summary.get("sharpe", 0.0),
            "profit_factor": summary.get("profit_factor", 0.0),
            "overrides_count": len(overrides),
        })
    # newest run first by generated_at timestamp (falls back to run-name string sort).
    rows.sort(key=lambda r: r["generated_at"] or r["run_name"], reverse=True)
    return rows


def _render_table_rows(rows: List[Dict[str, Any]]) -> str:
    if not rows:
        return "<tr><td colspan='17' style='text-align:center; color:#8b95a5; padding:24px;'>No runs yet. Run <code>python backtest/run.py</code>.</td></tr>"
    now = datetime.now(timezone.utc)
    out = []
    for idx, r in enumerate(rows):
        pl = float(r["pl"] or 0)
        pl_cls = "pos" if pl > 0 else ("neg" if pl < 0 else "")
        pf = float(r["profit_factor"] or 0)
        pf_cls = "pos" if pf > 1.0 else ("neg" if 0 < pf < 1.0 else "")
        sharpe = float(r["sharpe"] or 0)
        sharpe_cls = "pos" if sharpe > 0 else ("neg" if sharpe < 0 else "")
        override_badge = (
            f"<span class='badge'>{r['overrides_count']}</span>"
            if r["overrides_count"] else ""
        )
        latest_marker = "<span class='latest'>LATEST</span>" if idx == 0 else ""
        rel = _relative_time(r["generated_dt"], now)
        row_class = " class='row-latest'" if idx == 0 else ""
        out.append(
            f"<tr{row_class}>"
            f"<td><a href='{r['run_name']}/report.html'>{r['run_name']}</a> {override_badge}{latest_marker}</td>"
            f"<td class='dim' title='{r['generated_at']}'>{rel}</td>"
            f"<td class='dim'>{r['pairs']}</td>"
            f"<td class='dim'>{r['date_from']} → {r['date_to']}</td>"
            f"<td class='num'>{r['rr'] if r['rr'] is not None else '-'}</td>"
            f"<td class='num'>{r['sl_buf'] if r['sl_buf'] is not None else '-'}</td>"
            f"<td class='num'>{int(r['rsi_lo']) if r['rsi_lo'] is not None else '-'}/{int(r['rsi_hi']) if r['rsi_hi'] is not None else '-'}</td>"
            f"<td class='num'>{r['zone_w'] if r['zone_w'] is not None else '-'}</td>"
            f"<td class='num'>{'✓' if r['vol_filt'] else '·'}</td>"
            f"<td class='num'>{'✓' if r['sess_filt'] else '·'}</td>"
            f"<td class='num'>{r['trades']}</td>"
            f"<td class='num'>{_fmt_pct(r['win_rate'])}</td>"
            f"<td class='num {pl_cls}'>{_fmt_usd(pl)}</td>"
            f"<td class='num {pl_cls}'>{_fmt_pct(r['return_pct'])}</td>"
            f"<td class='num neg'>{_fmt_usd(-float(r['max_dd'] or 0))}</td>"
            f"<td class='num {sharpe_cls}'>{sharpe:.2f}</td>"
            f"<td class='num {pf_cls}'>{pf:.2f}</td>"
            "</tr>"
        )
    return "\n".join(out)


def write_runs_index(runs_dir: Path) -> Path:
    runs_dir = Path(runs_dir)
    runs_dir.mkdir(parents=True, exist_ok=True)
    rows = _load_runs(runs_dir)

    template = TEMPLATE_PATH.read_text()
    html = (
        template
        .replace("__GENERATED_AT__", datetime.utcnow().isoformat(timespec="seconds") + "Z")
        .replace("__RUN_COUNT__", str(len(rows)))
        .replace("__TABLE_ROWS__", _render_table_rows(rows))
    )
    out = runs_dir / "index.html"
    out.write_text(html)
    return out
