#!/usr/bin/env python3
"""
Paper-trading agent — long-running loop.

Each M30 boundary (every 30 minutes on :00 and :30), wake up, run one tick,
then sleep until the next boundary plus a small offset to ensure OANDA has
published the completed candle.

Usage:
    python backtest/paper/agent.py --config backtest/configs/v4_donchian_2pair.yaml
    python backtest/paper/agent.py --config ... --run-name my_paper_test
    python backtest/paper/agent.py --config ... --once       # run one tick and exit
"""

from __future__ import annotations

import argparse
import datetime
import logging
import os
import signal
import sys
import time
from pathlib import Path

import yaml

# Make `backtest.*` importable when run as a script.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backtest.paper.state import PaperState, save_state, load_state, iso
from backtest.paper.ticker import run_tick, DEFAULT_EXPIRATION_BARS
from backtest.paper.dashboard import write_paper_dashboard
from backtest.paper import db as paper_db


logger = logging.getLogger("paper_agent")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")

PAPER_RUNS_DIR = Path(__file__).resolve().parent / "runs"

# Wait this many seconds past the M30 boundary before ticking, so OANDA has
# time to mark the just-closed candle "complete".
TICK_OFFSET_SECONDS = 45


def parse_args():
    # Env-var defaults so Railway can configure via environment.
    env_config = os.getenv("PAPER_CONFIG")
    env_run = os.getenv("PAPER_RUN_NAME")
    env_equity = float(os.getenv("PAPER_STARTING_EQUITY") or 10_000.0)
    env_risk = float(os.getenv("PAPER_RISK") or 0.01)
    env_expiration = int(os.getenv("PAPER_EXPIRATION_BARS") or DEFAULT_EXPIRATION_BARS)

    p = argparse.ArgumentParser(description="Paper-trading agent loop")
    p.add_argument("--config", default=env_config,
                   help="YAML strategy config (or set $PAPER_CONFIG)")
    p.add_argument("--run-name", default=env_run,
                   help="Run directory under paper/runs/ (or set $PAPER_RUN_NAME)")
    p.add_argument("--equity", type=float, default=env_equity,
                   help="Starting equity in USD (only used on first run)")
    p.add_argument("--risk", type=float, default=env_risk, help="Risk fraction per trade")
    p.add_argument("--expiration-bars", type=int, default=env_expiration)
    p.add_argument("--once", action="store_true", help="Run one tick then exit")
    p.add_argument("--no-wait", action="store_true",
                   help="Don't wait for next M30 boundary on first tick (test mode)")
    args = p.parse_args()
    if not args.config:
        p.error("--config (or $PAPER_CONFIG) is required")
    return args


def load_yaml_config(path: str):
    with open(path) as f:
        data = yaml.safe_load(f) or {}
    yaml_defaults = data.get("defaults", {}) or {}
    yaml_per_pair = data.get("per_pair", {}) or {}

    pairs = list(yaml_per_pair.keys())
    if not pairs:
        raise SystemExit(f"No per_pair entries in {path}")
    # Build effective per-pair params: defaults then per_pair overrides.
    per_pair_params = {}
    for pair in pairs:
        merged = dict(yaml_defaults)
        merged.update(yaml_per_pair[pair] or {})
        per_pair_params[pair] = merged
    return pairs, per_pair_params


def next_m30_boundary(now: datetime.datetime) -> datetime.datetime:
    if now.tzinfo is None:
        now = now.replace(tzinfo=datetime.timezone.utc)
    minute = now.minute
    target_minute = 30 if minute < 30 else 0
    target_hour_delta = 1 if target_minute == 0 else 0
    boundary = now.replace(minute=target_minute, second=0, microsecond=0)
    if target_hour_delta:
        boundary = boundary + datetime.timedelta(hours=1)
    if boundary <= now:
        boundary = boundary + datetime.timedelta(minutes=30)
    return boundary


def sleep_until(target: datetime.datetime) -> None:
    while True:
        now = datetime.datetime.now(datetime.timezone.utc)
        if now >= target:
            return
        remaining = (target - now).total_seconds()
        sleep_s = min(remaining, 30.0)
        if sleep_s <= 0:
            return
        logger.info("sleeping %.0fs until %s", remaining, target.isoformat(timespec="seconds"))
        time.sleep(sleep_s)


_stop_requested = False
def _handle_sigint(signum, frame):
    global _stop_requested
    logger.info("interrupt received — will stop after current tick")
    _stop_requested = True


def main():
    args = parse_args()
    signal.signal(signal.SIGINT, _handle_sigint)
    signal.signal(signal.SIGTERM, _handle_sigint)

    pairs, per_pair_params = load_yaml_config(args.config)

    run_name = args.run_name or f"paper_{datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d_%H%M%S')}"
    run_dir = PAPER_RUNS_DIR / run_name
    run_dir.mkdir(parents=True, exist_ok=True)

    # Load existing state: try local file first, then Supabase (for Railway
    # cold starts where the container has no local state but the DB does).
    state = load_state(run_dir)
    if state is None and paper_db.is_enabled():
        state = paper_db.load_state_from_db(run_name)
        if state is not None:
            logger.info("hydrated paper-run state from Supabase (tick #%d, equity $%.2f)",
                        state.tick_count, state.current_equity)
            save_state(state, run_dir)  # cache to local for fast access this run
    if state is None:
        logger.info("creating new paper-run state at %s", run_dir)
        state = PaperState(
            run_name=run_name,
            config_file=str(args.config),
            pairs=pairs,
            starting_equity=args.equity,
            started_at=iso(datetime.datetime.now(datetime.timezone.utc)),
            current_equity=args.equity,
        )
        save_state(state, run_dir)
    else:
        logger.info("resuming paper-run state from %s (tick #%d, equity $%.2f)",
                    run_dir, state.tick_count, state.current_equity)
        # If the YAML pair list changed since the previous run, that's a misconfig.
        if set(state.pairs) != set(pairs):
            logger.warning("YAML pairs %s differ from saved state pairs %s", pairs, state.pairs)
            state.pairs = pairs  # let it proceed but log

    if args.once:
        logger.info("running one tick and exiting")
        result = run_tick(state, run_dir, per_pair_params, risk_pct=args.risk, expiration_bars=args.expiration_bars)
        dash = write_paper_dashboard(run_dir)
        logger.info("tick complete: %s", result)
        logger.info("dashboard -> %s", dash)
        return

    # Main loop.
    if not args.no_wait:
        boundary = next_m30_boundary(datetime.datetime.now(datetime.timezone.utc))
        target = boundary + datetime.timedelta(seconds=TICK_OFFSET_SECONDS)
        logger.info("first tick scheduled for %s (next M30 boundary + %ds)",
                    target.isoformat(timespec="seconds"), TICK_OFFSET_SECONDS)
        sleep_until(target)

    while not _stop_requested:
        try:
            result = run_tick(state, run_dir, per_pair_params,
                              risk_pct=args.risk, expiration_bars=args.expiration_bars)
            dash = write_paper_dashboard(run_dir)
            n_events = len(result["events"])
            logger.info("tick #%d done: equity=$%.2f open=%d pending=%d events=%d refresh=%s",
                        result["tick"], result["equity"], result["open"], result["pending"],
                        n_events, result["refresh"])
            for ev in result["events"]:
                logger.info("  %s", ev)
        except Exception as e:
            logger.exception("tick failed: %s", e)

        if _stop_requested:
            break

        boundary = next_m30_boundary(datetime.datetime.now(datetime.timezone.utc))
        target = boundary + datetime.timedelta(seconds=TICK_OFFSET_SECONDS)
        logger.info("next tick at %s", target.isoformat(timespec="seconds"))
        sleep_until(target)

    logger.info("agent stopped — state saved at %s", run_dir)


if __name__ == "__main__":
    main()
