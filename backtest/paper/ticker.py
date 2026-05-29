"""
One-tick logic for paper trading.

Each tick:
  1. Refresh candles from OANDA (append new completed M30 bars to local parquet).
  2. For each tracked pair, process EACH new bar since last-processed:
       - Check exit on any open position
       - Check fill on any pending order
       - Run strategy.on_bar(history_up_to_this_bar) → maybe a new signal
       - Update pending orders accordingly
  3. Persist state, append trades/equity/decisions CSVs.

This uses the SAME engine primitives as the backtest (check_fill, check_exit,
pip_size, position-sizing). Live results should match backtest semantics exactly.
"""

from __future__ import annotations

import csv
import datetime
import logging
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from backtest.engine.execution import (
    PendingOrder as EnginePendingOrder,
    Signal,
    Trade,
    check_exit,
    check_fill,
    is_last_bar_of_week,
    pip_size,
)
from backtest.engine.backtester import build_gbpusd_lookup
from backtest.engine.portfolio import PIP_VALUE_STD_LOT
from backtest.strategies import make_strategy
from backtest.paper.fetcher import find_parquet_for_pair, refresh_pair
from backtest.paper.state import (
    LastDecision,
    PaperPending,
    PaperPosition,
    PaperState,
    iso,
    parse_iso,
    save_state,
)
from backtest.paper import db as paper_db


logger = logging.getLogger(__name__)


DEFAULT_EXPIRATION_BARS = 1


def _now_iso() -> str:
    return iso(datetime.datetime.now(datetime.timezone.utc))


def _csv_append(path: Path, row: Dict[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    exists = path.exists()
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(row.keys()))
        if not exists:
            w.writeheader()
        w.writerow(row)


def _pip_value_per_lot(pair: str, at_time: datetime.datetime, gbpusd_lookup) -> float:
    if pair in ("EUR_USD", "GBP_USD"):
        return PIP_VALUE_STD_LOT
    if pair == "EUR_GBP":
        rate = gbpusd_lookup(at_time) if gbpusd_lookup else None
        if rate is None or rate <= 0:
            raise RuntimeError(f"GBPUSD rate unavailable at {at_time} for EUR_GBP pip-value")
        return PIP_VALUE_STD_LOT * rate
    raise NotImplementedError(f"Unsupported pair: {pair}")


def _size_position(equity: float, risk_pct: float, pair: str, entry: float,
                   stop: float, at_time: datetime.datetime, gbpusd_lookup) -> Tuple[float, float]:
    ps = pip_size(pair)
    stop_pips = abs(entry - stop) / ps
    if stop_pips <= 0:
        return (0.0, 0.0)
    pv = _pip_value_per_lot(pair, at_time, gbpusd_lookup)
    risk_dollars = equity * risk_pct
    lots = risk_dollars / (stop_pips * pv)
    return (lots, pv)


def _close_trade(state: PaperState, run_dir: Path, pair: str, pos: PaperPosition,
                 exit_time: datetime.datetime, exit_price: float, reason: str,
                 same_bar: bool) -> Trade:
    t = Trade(
        pair=pair,
        side=pos.side,
        entry_time=parse_iso(pos.entry_time),
        entry_price=pos.entry_price,
        stop_loss=pos.stop_loss,
        take_profit=pos.take_profit,
        lots=pos.lots,
        pip_value_usd=pos.pip_value_usd,
    )
    t.close(exit_time, exit_price, reason, same_bar=same_bar)
    state.current_equity += t.dollar_pl
    t.equity_after = state.current_equity
    trade_row = {
        "entry_time": t.entry_time.isoformat(),
        "exit_time": t.exit_time.isoformat(),
        "pair": t.pair, "side": t.side,
        "entry_price": t.entry_price, "stop_loss": t.stop_loss, "take_profit": t.take_profit,
        "exit_price": t.exit_price, "exit_reason": t.exit_reason, "same_bar_exit": t.same_bar_exit,
        "lots": t.lots, "pip_value_usd": t.pip_value_usd,
        "pips": t.pips, "r_multiple": t.r_multiple, "dollar_pl": t.dollar_pl,
        "equity_after": t.equity_after,
    }
    _csv_append(run_dir / "trades.csv", trade_row)
    paper_db.insert_trade(state.run_name, trade_row)
    return t


def _process_new_bars_for_pair(
    state: PaperState, run_dir: Path, pair: str,
    df: pd.DataFrame, strategy, risk_pct: float, expiration_bars: int,
    gbpusd_lookup,
) -> List[Dict[str, Any]]:
    """Walk the new (unprocessed) bars in df. Returns log entries describing each bar's events."""
    last_ts_str = state.last_processed_bar_time.get(pair)
    last_ts = parse_iso(last_ts_str) if last_ts_str else None

    events_log = []
    # Iterate from the first unprocessed bar to the end.
    n = len(df)
    if last_ts is None:
        start_idx = max(0, n - 1)  # cold start: only the latest bar
    else:
        # Find the first bar strictly after last_ts.
        # Parquet timestamps are tz-naive; last_ts from state is tz-aware. Strip tz for comparison.
        last_ts_naive = pd.Timestamp(last_ts).tz_localize(None) if pd.Timestamp(last_ts).tz else pd.Timestamp(last_ts)
        ts_series = pd.to_datetime(df["timestamp"])
        candidates = ts_series[ts_series > last_ts_naive]
        if candidates.empty:
            return events_log  # nothing new
        start_idx = candidates.index[0]

    for i in range(start_idx, n):
        bar = df.iloc[i]
        bar_time = pd.Timestamp(bar["timestamp"]).to_pydatetime().replace(tzinfo=datetime.timezone.utc)
        bar_low, bar_high = float(bar["low"]), float(bar["high"])

        # 1. Check exit on open position (if entry was on a prior bar).
        if pair in state.open_positions:
            pos = state.open_positions[pair]
            if parse_iso(pos.entry_time) != bar_time:
                exit_result = check_exit(
                    Trade(pair=pair, side=pos.side, entry_time=parse_iso(pos.entry_time),
                          entry_price=pos.entry_price, stop_loss=pos.stop_loss,
                          take_profit=pos.take_profit, lots=pos.lots,
                          pip_value_usd=pos.pip_value_usd),
                    bar_low, bar_high,
                )
                if exit_result is not None:
                    exit_price, reason = exit_result
                    t = _close_trade(state, run_dir, pair, pos, bar_time, exit_price, reason, same_bar=False)
                    del state.open_positions[pair]
                    events_log.append({
                        "bar_time": iso(bar_time), "pair": pair,
                        "event": "exit", "reason": reason, "pl_usd": t.dollar_pl,
                    })

        # 2. Check fill on pending order.
        if pair not in state.open_positions and pair in state.pending_orders:
            pend = state.pending_orders[pair]
            signal_bar_t = parse_iso(pend.signal_bar_time)
            expires_t = parse_iso(pend.expires_after_bar_time)
            if signal_bar_t < bar_time <= expires_t:
                eng_pend = EnginePendingOrder(
                    pair=pair, side=pend.side, entry_price=pend.entry_price,
                    stop_loss=pend.stop_loss, take_profit=pend.take_profit,
                    order_type=pend.order_type,
                    signal_bar_index=-1, signal_time=signal_bar_t,
                    expires_after_bar=-1,
                )
                fill_price = check_fill(eng_pend, bar_low, bar_high)
                if fill_price is not None:
                    lots, pv = _size_position(state.current_equity, risk_pct, pair,
                                              fill_price, pend.stop_loss, bar_time, gbpusd_lookup)
                    if lots > 0:
                        pos = PaperPosition(
                            pair=pair, side=pend.side,
                            entry_time=iso(bar_time), entry_price=fill_price,
                            stop_loss=pend.stop_loss, take_profit=pend.take_profit,
                            lots=lots, pip_value_usd=pv,
                        )
                        state.open_positions[pair] = pos
                        del state.pending_orders[pair]
                        events_log.append({
                            "bar_time": iso(bar_time), "pair": pair,
                            "event": "fill", "side": pos.side,
                            "entry_price": fill_price, "lots": lots,
                        })
                        # Same-bar exit check.
                        exit_result = check_exit(
                            Trade(pair=pair, side=pos.side, entry_time=bar_time,
                                  entry_price=fill_price, stop_loss=pos.stop_loss,
                                  take_profit=pos.take_profit, lots=lots, pip_value_usd=pv),
                            bar_low, bar_high,
                        )
                        if exit_result is not None:
                            exit_price, reason = exit_result
                            t = _close_trade(state, run_dir, pair, pos, bar_time, exit_price, reason, same_bar=True)
                            del state.open_positions[pair]
                            events_log.append({
                                "bar_time": iso(bar_time), "pair": pair,
                                "event": "exit_same_bar", "reason": reason, "pl_usd": t.dollar_pl,
                            })
            elif bar_time > expires_t:
                del state.pending_orders[pair]
                events_log.append({
                    "bar_time": iso(bar_time), "pair": pair, "event": "pending_expired",
                })

        # 3. Cancel pending on weekend gap.
        if pair in state.pending_orders:
            next_ts = pd.Timestamp(df.iloc[i + 1]["timestamp"]).to_pydatetime().replace(tzinfo=datetime.timezone.utc) if i + 1 < n else None
            if is_last_bar_of_week(bar_time, next_ts):
                del state.pending_orders[pair]
                events_log.append({"bar_time": iso(bar_time), "pair": pair, "event": "pending_cancel_weekend"})

        # 4. Ask strategy for a new signal (if no open position).
        if pair not in state.open_positions:
            history = df.iloc[: i + 1]
            try:
                signal = strategy.on_bar(history)
            except Exception as e:
                logger.warning("strategy error on %s at %s: %s", pair, bar_time, e)
                signal = None

            if signal is not None:
                # Compute expires-after-bar time = bar_time + expiration_bars × 30min.
                expires = bar_time + datetime.timedelta(minutes=30 * expiration_bars)
                state.pending_orders[pair] = PaperPending(
                    pair=pair, side=signal.side, order_type=signal.order_type,
                    entry_price=signal.entry_price, stop_loss=signal.stop_loss,
                    take_profit=signal.take_profit,
                    signal_bar_time=iso(bar_time),
                    expires_after_bar_time=iso(expires),
                )
                state.last_decision[pair] = LastDecision(
                    bar_time=iso(bar_time), decision=f"{signal.side}_{signal.order_type}",
                    details={"entry": signal.entry_price, "sl": signal.stop_loss, "tp": signal.take_profit},
                )
                decision_row = {
                    "bar_time": iso(bar_time), "pair": pair, "decision": f"{signal.side}_{signal.order_type}",
                    "entry": signal.entry_price, "sl": signal.stop_loss, "tp": signal.take_profit,
                }
                _csv_append(run_dir / "decisions.csv", decision_row)
                paper_db.insert_decision(state.run_name, decision_row)
                events_log.append({"bar_time": iso(bar_time), "pair": pair, "event": "signal",
                                   "side": signal.side, "entry": signal.entry_price})
            else:
                state.last_decision[pair] = LastDecision(
                    bar_time=iso(bar_time), decision="NO_TRADE",
                )

        state.last_processed_bar_time[pair] = iso(bar_time)

    return events_log


def run_tick(state: PaperState, run_dir: Path, yaml_per_pair_params: Dict[str, Dict[str, Any]],
             risk_pct: float = 0.01, expiration_bars: int = DEFAULT_EXPIRATION_BARS) -> Dict[str, Any]:
    """Run a single tick: refresh candles, process new bars, persist state.

    Returns a summary dict for logging.
    """
    state.tick_count += 1
    state.last_tick_at = _now_iso()

    refresh_summary = {}
    for pair in state.pairs:
        try:
            n = refresh_pair(pair)
            refresh_summary[pair] = n
            logger.info("refresh %s: +%d new bars", pair, n)
        except Exception as e:
            logger.error("refresh failed for %s: %s", pair, e, exc_info=True)
            refresh_summary[pair] = -1

    # Load candles for each pair (use the rolling parquet).
    pair_dfs = {}
    for pair in state.pairs:
        p = find_parquet_for_pair(pair)
        if p is None:
            logger.error("no parquet for %s — skipping (CANDLES_DIR exists? %s)",
                         pair, find_parquet_for_pair.__globals__.get('CANDLES_DIR'))
            continue
        df = pd.read_parquet(p)
        pair_dfs[pair] = df
        logger.info("loaded %s: %d bars, last=%s", pair, len(df),
                    str(df["timestamp"].iloc[-1]) if len(df) else "EMPTY")

    # Build the GBPUSD rate lookup if needed.
    gbpusd_lookup = build_gbpusd_lookup(pair_dfs["GBP_USD"]) if "GBP_USD" in pair_dfs else None

    all_events = []
    for pair in state.pairs:
        if pair not in pair_dfs:
            continue
        params = dict(yaml_per_pair_params.get(pair, {}))
        strategy = make_strategy(pair, **params)
        events = _process_new_bars_for_pair(
            state, run_dir, pair, pair_dfs[pair],
            strategy, risk_pct, expiration_bars, gbpusd_lookup,
        )
        all_events.extend(events)

    # Mark-to-market unrealised P&L on open positions (for display only).
    for pair, pos in state.open_positions.items():
        df = pair_dfs.get(pair)
        if df is None or df.empty:
            continue
        last_close = float(df["close"].iloc[-1])
        ps = pip_size(pair)
        direction = 1.0 if pos.side == "BUY" else -1.0
        unrealized_pips = (last_close - pos.entry_price) * direction / ps
        # Attach the latest unrealised pl to last_decision for display.
        state.last_decision[pair] = LastDecision(
            bar_time=state.last_processed_bar_time.get(pair, _now_iso()),
            decision=f"{pos.side}_OPEN",
            details={
                "entry": pos.entry_price, "sl": pos.stop_loss, "tp": pos.take_profit,
                "lots": pos.lots, "unrealized_pips": unrealized_pips,
                "unrealized_pl_usd": unrealized_pips * pos.pip_value_usd * pos.lots,
            },
        )

    # Persist state + append equity snapshot.
    save_state(state, run_dir)
    equity_row = {
        "timestamp": state.last_tick_at,
        "tick": state.tick_count,
        "equity": state.current_equity,
        "open_positions": len(state.open_positions),
        "pending_orders": len(state.pending_orders),
    }
    _csv_append(run_dir / "equity.csv", equity_row)
    paper_db.insert_equity(state.run_name, equity_row)

    return {
        "tick": state.tick_count,
        "refresh": refresh_summary,
        "events": all_events,
        "equity": state.current_equity,
        "open": len(state.open_positions),
        "pending": len(state.pending_orders),
    }
