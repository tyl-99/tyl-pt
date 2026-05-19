"""
Stats + persistence for a backtest run.

Produces:
  - trades.csv     per-trade ledger (one row per closed trade)
  - summary.json   aggregate stats: total P&L, win rate, max DD, Sharpe, etc.
  - equity.csv     equity curve (one row per closed trade with running equity)

The HTML dashboard and per-pair chart views consume these artifacts.
"""

from __future__ import annotations

import datetime
import json
import math
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd

from backtest.engine.execution import Trade


TRADING_DAYS_PER_YEAR = 252


def _safe_div(num: float, den: float) -> float:
    return num / den if den else 0.0


def trades_to_dataframe(trades: List[Trade]) -> pd.DataFrame:
    if not trades:
        return pd.DataFrame(columns=[
            "entry_time", "exit_time", "pair", "side", "entry_price", "stop_loss",
            "take_profit", "exit_price", "exit_reason", "same_bar_exit",
            "lots", "pips", "r_multiple", "dollar_pl", "equity_after",
        ])
    rows = [asdict(t) for t in trades]
    df = pd.DataFrame(rows)
    df = df[[
        "entry_time", "exit_time", "pair", "side", "entry_price", "stop_loss",
        "take_profit", "exit_price", "exit_reason", "same_bar_exit",
        "lots", "pip_value_usd", "pips", "r_multiple", "dollar_pl", "equity_after",
    ]]
    df = df.sort_values("exit_time").reset_index(drop=True)
    return df


def compute_max_drawdown(equity_curve: List[float]) -> Dict[str, float]:
    if not equity_curve:
        return {"max_drawdown_usd": 0.0, "max_drawdown_pct": 0.0}
    peak = equity_curve[0]
    max_dd_usd = 0.0
    max_dd_pct = 0.0
    for v in equity_curve:
        if v > peak:
            peak = v
        dd = peak - v
        if dd > max_dd_usd:
            max_dd_usd = dd
        if peak > 0:
            dd_pct = dd / peak
            if dd_pct > max_dd_pct:
                max_dd_pct = dd_pct
    return {"max_drawdown_usd": max_dd_usd, "max_drawdown_pct": max_dd_pct}


def compute_sharpe(daily_returns: List[float]) -> float:
    """Annualized Sharpe over the daily-return series (risk-free rate = 0)."""
    if len(daily_returns) < 2:
        return 0.0
    mean_r = sum(daily_returns) / len(daily_returns)
    var = sum((r - mean_r) ** 2 for r in daily_returns) / (len(daily_returns) - 1)
    if var <= 0:
        return 0.0
    std = math.sqrt(var)
    return (mean_r / std) * math.sqrt(TRADING_DAYS_PER_YEAR)


def equity_curve_with_starting(starting_equity: float, trades: List[Trade]) -> List[Dict[str, Any]]:
    points = [{"timestamp": None, "equity": starting_equity, "pair": "START"}]
    eq = starting_equity
    for t in sorted(trades, key=lambda x: x.exit_time or datetime.datetime.min):
        eq += t.dollar_pl
        points.append({"timestamp": t.exit_time, "equity": eq, "pair": t.pair})
    return points


def daily_returns_from_trades(starting_equity: float, trades: List[Trade]) -> List[float]:
    """Bucket trade-exit P&L by day, return list of daily-return fractions."""
    if not trades:
        return []
    by_day = defaultdict(float)
    for t in trades:
        if t.exit_time is None:
            continue
        d = t.exit_time.date()
        by_day[d] += t.dollar_pl
    sorted_days = sorted(by_day)
    equity = starting_equity
    rets = []
    for d in sorted_days:
        prev_eq = equity
        equity += by_day[d]
        if prev_eq > 0:
            rets.append((equity - prev_eq) / prev_eq)
    return rets


def compute_summary(starting_equity: float, trades: List[Trade]) -> Dict[str, Any]:
    closed = [t for t in trades if t.exit_time is not None]
    wins = [t for t in closed if t.dollar_pl > 0]
    losses = [t for t in closed if t.dollar_pl <= 0]
    total_pl = sum(t.dollar_pl for t in closed)
    gross_win = sum(t.dollar_pl for t in wins)
    gross_loss = -sum(t.dollar_pl for t in losses)
    equity_curve = [p["equity"] for p in equity_curve_with_starting(starting_equity, closed)]
    dd = compute_max_drawdown(equity_curve)
    sharpe = compute_sharpe(daily_returns_from_trades(starting_equity, closed))

    per_pair: Dict[str, Any] = {}
    by_pair: Dict[str, List[Trade]] = defaultdict(list)
    for t in closed:
        by_pair[t.pair].append(t)
    for pair, ts in by_pair.items():
        p_wins = [t for t in ts if t.dollar_pl > 0]
        p_eq = [p["equity"] for p in equity_curve_with_starting(starting_equity, ts)]
        p_dd = compute_max_drawdown(p_eq)
        per_pair[pair] = {
            "trades": len(ts),
            "wins": len(p_wins),
            "losses": len(ts) - len(p_wins),
            "win_rate": _safe_div(len(p_wins), len(ts)),
            "total_pl": sum(t.dollar_pl for t in ts),
            "avg_r": _safe_div(sum(t.r_multiple for t in ts), len(ts)),
            "max_drawdown_usd": p_dd["max_drawdown_usd"],
            "same_bar_exits": sum(1 for t in ts if t.same_bar_exit),
        }

    return {
        "starting_equity": starting_equity,
        "ending_equity": starting_equity + total_pl,
        "total_return_pct": _safe_div(total_pl, starting_equity),
        "total_trades": len(closed),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": _safe_div(len(wins), len(closed)),
        "total_pl": total_pl,
        "gross_win": gross_win,
        "gross_loss": gross_loss,
        "profit_factor": _safe_div(gross_win, gross_loss),
        "avg_r": _safe_div(sum(t.r_multiple for t in closed), len(closed)),
        "max_r": max((t.r_multiple for t in closed), default=0.0),
        "min_r": min((t.r_multiple for t in closed), default=0.0),
        "max_drawdown_usd": dd["max_drawdown_usd"],
        "max_drawdown_pct": dd["max_drawdown_pct"],
        "sharpe": sharpe,
        "same_bar_exits": sum(1 for t in closed if t.same_bar_exit),
        "per_pair": per_pair,
    }


def _serialise(value: Any) -> Any:
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _serialise(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_serialise(v) for v in value]
    return value


def write_run(
    run_dir: Path,
    starting_equity: float,
    trades: List[Trade],
    config: Dict[str, Any],
) -> Dict[str, Any]:
    """Persist trades.csv, equity.csv, summary.json under `run_dir`. Returns the summary."""
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)

    trades_df = trades_to_dataframe(trades)
    trades_df.to_csv(run_dir / "trades.csv", index=False)

    equity_pts = equity_curve_with_starting(starting_equity, [t for t in trades if t.exit_time])
    eq_df = pd.DataFrame(equity_pts)
    eq_df.to_csv(run_dir / "equity.csv", index=False)

    summary = compute_summary(starting_equity, trades)
    summary["config"] = config
    summary["generated_at"] = datetime.datetime.utcnow().isoformat() + "Z"
    with open(run_dir / "summary.json", "w") as f:
        json.dump(_serialise(summary), f, indent=2)

    return summary
