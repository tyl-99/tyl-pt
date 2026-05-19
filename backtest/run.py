#!/usr/bin/env python3
"""
Backtest CLI. Loads parquet candle data, runs the engine, writes a run dir with
trades.csv, equity.csv, summary.json, report.html, and per-pair chart HTMLs.

NOTE: Strategy parameters are the LIVE strategy values. Do not param-tune on this
dataset without a reserved out-of-sample window — see house rule on data-snooping.

Usage:
    python backtest/run.py                                  # all 3 pairs, full date range
    python backtest/run.py --pairs EUR_USD GBP_USD
    python backtest/run.py --from 2024-06-01 --to 2025-01-01
    python backtest/run.py --equity 50000 --risk 0.02
"""

from __future__ import annotations

import argparse
import datetime
import logging
import sys
from pathlib import Path
from typing import Optional

# Allow running as `python backtest/run.py` (not just `python -m backtest.run`).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd
import yaml

from backtest.engine.backtester import Backtester, build_gbpusd_lookup
from backtest.engine.portfolio import Portfolio
from backtest.metrics.report import write_run
from backtest.strategies import make_strategy
from backtest.viz.chart import write_pair_chart
from backtest.viz.dashboard import write_dashboard
from backtest.viz.runs_index import write_runs_index


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
logger = logging.getLogger("backtest")

ROOT = Path(__file__).resolve().parent
CANDLES_DIR = ROOT / "data" / "candles"
RUNS_DIR = ROOT / "runs"

DEFAULT_PAIRS = ["EUR_USD", "GBP_USD", "EUR_GBP"]
DEFAULT_GRANULARITY = "M30"


def find_parquet(pair: str, granularity: str) -> Path:
    matches = sorted(CANDLES_DIR.glob(f"{pair}_{granularity}_*.parquet"))
    if not matches:
        raise SystemExit(f"No parquet for {pair} {granularity} in {CANDLES_DIR}. Run fetch_history.py first.")
    return matches[-1]  # most-recent dump


def load_pair_data(pairs, granularity, date_from, date_to):
    pair_data = {}
    for pair in pairs:
        path = find_parquet(pair, granularity)
        df = pd.read_parquet(path)
        df["timestamp"] = pd.to_datetime(df["timestamp"])
        if date_from is not None:
            df = df[df["timestamp"] >= date_from]
        if date_to is not None:
            df = df[df["timestamp"] <= date_to]
        df = df.reset_index(drop=True)
        if df.empty:
            raise SystemExit(f"{pair}: no bars in selected window {date_from} to {date_to}")
        pair_data[pair] = df
        logger.info("Loaded %s: %d bars (%s -> %s)  from %s",
                    pair, len(df), df["timestamp"].iloc[0], df["timestamp"].iloc[-1], path.name)
    return pair_data


def parse_args():
    p = argparse.ArgumentParser(
        description="Run the backtest end-to-end",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    # --- Data + portfolio ---
    p.add_argument("--pairs", nargs="+", default=DEFAULT_PAIRS, help="OANDA pair codes")
    p.add_argument("--granularity", default=DEFAULT_GRANULARITY)
    p.add_argument("--from", dest="date_from", default=None, help="Start date YYYY-MM-DD")
    p.add_argument("--to", dest="date_to", default=None, help="End date YYYY-MM-DD")
    p.add_argument("--equity", type=float, default=10_000.0, help="Starting equity in USD")
    p.add_argument("--risk", type=float, default=0.01, help="Fraction of equity risked per trade")
    p.add_argument("--expiration-bars", type=int, default=1, help="Pending order expires after this many bars")

    # --- Strategy tuning knobs (all override the live defaults) ---
    sg = p.add_argument_group("strategy tuning")
    sg.add_argument("--rr", dest="risk_reward_ratio", type=float, default=None,
                    help="Risk:reward ratio (live default 3.0)")
    sg.add_argument("--sl-buffer", dest="sl_buffer_pips", type=float, default=None,
                    help="Stop-loss buffer outside the zone, in pips (live default 4.0)")
    sg.add_argument("--zone-width-max", dest="zone_width_max_pips", type=float, default=None,
                    help="Max allowed zone width in pips (live default 25)")
    sg.add_argument("--zone-lookback", dest="zone_lookback", type=int, default=None,
                    help="Bars of lookback for zone detection (live default 300)")
    sg.add_argument("--base-max-candles", dest="base_max_candles", type=int, default=None)
    sg.add_argument("--move-min-ratio", dest="move_min_ratio", type=float, default=None)
    sg.add_argument("--ema-periods", dest="ema_periods", nargs="+", type=int, default=None,
                    help="Enable EMA trend filter with these periods (e.g. --ema-periods 50). Default: disabled.")
    sg.add_argument("--rsi-period", dest="rsi_period", type=int, default=None)
    sg.add_argument("--rsi-oversold", dest="rsi_oversold", type=float, default=None,
                    help="(live default 25.0)")
    sg.add_argument("--rsi-overbought", dest="rsi_overbought", type=float, default=None,
                    help="(live default 75.0)")
    sg.add_argument("--enable-volume-filter", dest="enable_volume_filter",
                    action=argparse.BooleanOptionalAction, default=None)
    sg.add_argument("--min-volume-factor", dest="min_volume_factor", type=float, default=None)
    sg.add_argument("--enable-session-hours", dest="enable_session_hours_filter",
                    action=argparse.BooleanOptionalAction, default=None)

    # --- Per-pair config + run output ---
    p.add_argument("--strategy-config", default=None,
                   help="YAML file with `defaults:` and `per_pair:` sections. "
                        "Precedence: hard defaults < yaml defaults < CLI flags < yaml per_pair.")
    p.add_argument("--run-name", default=None, help="Run directory name (auto if omitted)")
    p.add_argument("--no-charts", action="store_true", help="Skip per-pair chart HTML generation")
    return p.parse_args()


def _load_strategy_yaml(path: Optional[str]):
    """Returns (yaml_defaults_dict, yaml_per_pair_dict). Empty dicts if no file."""
    if not path:
        return {}, {}
    cfg_path = Path(path)
    if not cfg_path.exists():
        raise SystemExit(f"Strategy config file not found: {cfg_path}")
    with open(cfg_path) as f:
        data = yaml.safe_load(f) or {}
    yaml_defaults = data.get("defaults", {}) or {}
    yaml_per_pair = data.get("per_pair", {}) or {}
    return yaml_defaults, yaml_per_pair


def _resolve_per_pair_params(pairs, cli_overrides, yaml_defaults, yaml_per_pair):
    """Merge precedence chain into one params dict per pair.

    Precedence (lowest -> highest):
      1. Strategy class hard defaults (not handled here; strategy ctor uses them when key absent)
      2. YAML `defaults:` block
      3. CLI flags (already filtered to non-None values)
      4. YAML `per_pair[pair]:` block
    """
    result = {}
    source = {}
    for pair in pairs:
        params = {}
        per_param_source = {}
        for k, v in yaml_defaults.items():
            params[k] = v
            per_param_source[k] = "yaml:defaults"
        for k, v in cli_overrides.items():
            params[k] = v
            per_param_source[k] = "cli"
        per_pair = yaml_per_pair.get(pair, {}) or {}
        for k, v in per_pair.items():
            params[k] = v
            per_param_source[k] = "yaml:per_pair"
        result[pair] = params
        source[pair] = per_param_source
    return result, source


def _collect_strategy_params(args):
    """Pick up the strategy-tuning args that the user actually set (non-None)."""
    keys = [
        "zone_lookback", "base_max_candles", "move_min_ratio", "zone_width_max_pips",
        "risk_reward_ratio", "sl_buffer_pips",
        "ema_periods",
        "rsi_period", "rsi_oversold", "rsi_overbought",
        "enable_volume_filter", "min_volume_factor", "enable_session_hours_filter",
    ]
    return {k: getattr(args, k) for k in keys if getattr(args, k, None) is not None}


def main():
    args = parse_args()
    date_from = pd.Timestamp(args.date_from) if args.date_from else None
    date_to = pd.Timestamp(args.date_to) if args.date_to else None

    pair_data = load_pair_data(args.pairs, args.granularity, date_from, date_to)

    if "EUR_GBP" in pair_data and "GBP_USD" not in pair_data:
        raise SystemExit("EUR_GBP requires GBP_USD data for pip-value calc. Add --pairs ... GBP_USD.")
    gbpusd_lookup = build_gbpusd_lookup(pair_data["GBP_USD"]) if "GBP_USD" in pair_data else None

    portfolio = Portfolio(
        starting_equity=args.equity,
        risk_pct=args.risk,
        gbpusd_rate_lookup=gbpusd_lookup,
    )

    cli_overrides = _collect_strategy_params(args)
    yaml_defaults, yaml_per_pair = _load_strategy_yaml(args.strategy_config)
    per_pair_params, per_pair_source = _resolve_per_pair_params(
        list(pair_data.keys()), cli_overrides, yaml_defaults, yaml_per_pair,
    )
    strategies = {p: make_strategy(p, **per_pair_params[p]) for p in pair_data}

    logger.info("Starting backtest: %d pairs, equity=$%.0f, risk=%.2f%%, expiration_bars=%d",
                len(pair_data), args.equity, args.risk * 100, args.expiration_bars)
    if yaml_defaults or yaml_per_pair:
        logger.info("Strategy config: %s", args.strategy_config)
        logger.info("  yaml defaults: %s", yaml_defaults)
        logger.info("  yaml per_pair: %s", yaml_per_pair)
    if cli_overrides:
        logger.info("CLI overrides: %s", cli_overrides)
    for pair, params in per_pair_params.items():
        non_default = {k: v for k, v in params.items()}
        if non_default:
            logger.info("  effective %s: %s", pair, non_default)
    bt = Backtester(pair_data, strategies, portfolio, expiration_bars=args.expiration_bars)
    trades = bt.run(progress=True)
    logger.info("Backtest complete: %d trades, final equity $%.2f", len(trades), portfolio.equity)

    run_name = args.run_name or datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    run_dir = RUNS_DIR / run_name
    run_dir.mkdir(parents=True, exist_ok=True)

    # Record the effective strategy params per pair (what the dispatcher actually
    # resolved). This works for any strategy type, not just supply-demand.
    effective_params_by_pair = {pair: dict(per_pair_params[pair]) for pair in pair_data}
    # Keep flat `strategy_params` (first pair) as a legacy/index-friendly summary.
    effective_params = next(iter(effective_params_by_pair.values()))

    config = {
        "pairs": list(pair_data.keys()),
        "granularity": args.granularity,
        "date_from": str(date_from.date()) if date_from is not None else str(pair_data[args.pairs[0]]["timestamp"].iloc[0].date()),
        "date_to": str(date_to.date()) if date_to is not None else str(pair_data[args.pairs[0]]["timestamp"].iloc[-1].date()),
        "starting_equity": args.equity,
        "risk_pct": args.risk,
        "expiration_bars": args.expiration_bars,
        "strategy_params": effective_params,
        "strategy_params_by_pair": effective_params_by_pair,
        "strategy_params_source": per_pair_source,
        "strategy_overrides": cli_overrides,  # only what user passed on CLI
        "strategy_config_file": args.strategy_config,
        "yaml_defaults": yaml_defaults,
        "yaml_per_pair": yaml_per_pair,
    }
    summary = write_run(run_dir, args.equity, trades, config)
    logger.info("Wrote trades.csv / equity.csv / summary.json to %s", run_dir)

    if not args.no_charts:
        trades_df = pd.read_csv(run_dir / "trades.csv", parse_dates=["entry_time", "exit_time"])
        for pair, df in pair_data.items():
            out = write_pair_chart(
                out_path=run_dir / f"{pair}.html",
                pair=pair,
                candles=df,
                trades_df=trades_df,
                pair_stats=summary["per_pair"].get(pair, {}),
                granularity=args.granularity,
            )
            logger.info("  chart -> %s (%.1f MB)", out.name, out.stat().st_size / 1024 / 1024)

    dashboard_path = write_dashboard(run_dir)
    logger.info("Dashboard -> %s", dashboard_path)

    index_path = write_runs_index(RUNS_DIR)
    logger.info("Runs index -> %s (%d runs)", index_path, len(list(RUNS_DIR.glob("*/summary.json"))))

    print()
    print("=" * 60)
    print(f"  Run: {run_name}")
    print(f"  Trades: {summary['total_trades']}  |  Win rate: {summary['win_rate']*100:.1f}%")
    print(f"  P&L: ${summary['total_pl']:+,.2f}  |  Equity: ${summary['ending_equity']:,.2f}")
    print(f"  Max DD: ${summary['max_drawdown_usd']:,.0f} ({summary['max_drawdown_pct']*100:.1f}%)")
    print(f"  Sharpe: {summary['sharpe']:.2f}  |  Profit factor: {summary['profit_factor']:.2f}")
    print(f"  Open in browser: file://{dashboard_path.resolve()}")
    print("=" * 60)


if __name__ == "__main__":
    main()
