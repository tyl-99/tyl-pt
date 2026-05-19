"""
Supabase sync layer for paper-trading.

Behaviour:
  - If env vars SUPABASE_URL + SUPABASE_SERVICE_KEY are set, all helpers
    write to / read from the Supabase database.
  - If they are NOT set, every function becomes a no-op (write side) or
    returns None (read side), and local-file storage is the source of truth.
    This keeps local development friction-free.

The schema this expects matches backtest/paper/schema.sql exactly.
"""

from __future__ import annotations

import datetime
import logging
import os
from dataclasses import asdict
from typing import Any, Dict, List, Optional

from backtest.paper.state import (
    LastDecision,
    PaperPending,
    PaperPosition,
    PaperState,
)

logger = logging.getLogger(__name__)

_client_singleton = None


def _client():
    """Lazy-init Supabase client. Returns None if env vars are missing."""
    global _client_singleton
    if _client_singleton is not None:
        return _client_singleton
    url = os.getenv("SUPABASE_URL")
    key = (
        os.getenv("SUPABASE_SERVICE_ROLE_KEY")
        or os.getenv("SUPABASE_SERVICE_KEY")
        or os.getenv("SUPABASE_ANON_KEY")
    )
    if not url or not key:
        return None
    try:
        from supabase import create_client  # type: ignore
    except ImportError:
        logger.warning("supabase-py not installed; DB sync disabled")
        return None
    _client_singleton = create_client(url, key)
    return _client_singleton


def is_enabled() -> bool:
    return _client() is not None


# ---------- Writes ----------------------------------------------------------

def upsert_state(state: PaperState) -> None:
    """UPSERT the full state to Supabase: runs row + per-pair positions, pending,
    last_decisions, last_processed_bars."""
    c = _client()
    if c is None:
        return
    try:
        c.table("runs").upsert({
            "run_name": state.run_name,
            "config_file": state.config_file,
            "pairs": list(state.pairs),
            "starting_equity": float(state.starting_equity),
            "current_equity": float(state.current_equity),
            "started_at": state.started_at,
            "last_tick_at": state.last_tick_at,
            "tick_count": int(state.tick_count),
        }).execute()

        # Positions: upsert each, then delete any rows for this run/pair that no longer exist locally.
        position_pairs = list(state.open_positions.keys())
        if position_pairs:
            c.table("positions").upsert([
                {"run_name": state.run_name, **asdict(p)}
                for p in state.open_positions.values()
            ]).execute()
        # Delete stale rows (closed positions).
        existing = c.table("positions").select("pair").eq("run_name", state.run_name).execute()
        stale = [r["pair"] for r in (existing.data or []) if r["pair"] not in position_pairs]
        for stale_pair in stale:
            c.table("positions").delete().eq("run_name", state.run_name).eq("pair", stale_pair).execute()

        # Pending orders: same pattern.
        pending_pairs = [p for p, v in state.pending_orders.items() if v is not None]
        if pending_pairs:
            c.table("pending_orders").upsert([
                {"run_name": state.run_name, **asdict(state.pending_orders[p])}
                for p in pending_pairs
            ]).execute()
        existing = c.table("pending_orders").select("pair").eq("run_name", state.run_name).execute()
        stale = [r["pair"] for r in (existing.data or []) if r["pair"] not in pending_pairs]
        for stale_pair in stale:
            c.table("pending_orders").delete().eq("run_name", state.run_name).eq("pair", stale_pair).execute()

        # Last decision per pair.
        if state.last_decision:
            c.table("last_decisions").upsert([
                {
                    "run_name": state.run_name, "pair": pair,
                    "bar_time": dec.bar_time, "decision": dec.decision,
                    "reason": dec.reason, "details": dec.details,
                }
                for pair, dec in state.last_decision.items()
            ]).execute()

        # Last processed bar per pair.
        if state.last_processed_bar_time:
            c.table("last_processed_bars").upsert([
                {"run_name": state.run_name, "pair": pair, "bar_time": bt}
                for pair, bt in state.last_processed_bar_time.items()
            ]).execute()
    except Exception as e:
        logger.exception("DB upsert_state failed: %s", e)


def insert_trade(run_name: str, trade_row: Dict[str, Any]) -> None:
    c = _client()
    if c is None:
        return
    try:
        c.table("trades").insert({"run_name": run_name, **trade_row}).execute()
    except Exception as e:
        logger.exception("DB insert_trade failed: %s", e)


def insert_equity(run_name: str, equity_row: Dict[str, Any]) -> None:
    c = _client()
    if c is None:
        return
    try:
        c.table("equity_snapshots").insert({"run_name": run_name, **equity_row}).execute()
    except Exception as e:
        logger.exception("DB insert_equity failed: %s", e)


def insert_decision(run_name: str, decision_row: Dict[str, Any]) -> None:
    c = _client()
    if c is None:
        return
    try:
        c.table("decisions").insert({"run_name": run_name, **decision_row}).execute()
    except Exception as e:
        logger.exception("DB insert_decision failed: %s", e)


# ---------- Reads -----------------------------------------------------------

def load_state_from_db(run_name: str) -> Optional[PaperState]:
    """Hydrate a full PaperState from Supabase. Returns None if no such run."""
    c = _client()
    if c is None:
        return None
    try:
        run_res = c.table("runs").select("*").eq("run_name", run_name).execute()
        if not run_res.data:
            return None
        run = run_res.data[0]

        pos_res = c.table("positions").select("*").eq("run_name", run_name).execute()
        pend_res = c.table("pending_orders").select("*").eq("run_name", run_name).execute()
        dec_res = c.table("last_decisions").select("*").eq("run_name", run_name).execute()
        lpb_res = c.table("last_processed_bars").select("*").eq("run_name", run_name).execute()

        open_positions: Dict[str, PaperPosition] = {}
        for r in pos_res.data or []:
            open_positions[r["pair"]] = PaperPosition(
                pair=r["pair"], side=r["side"],
                entry_time=r["entry_time"], entry_price=float(r["entry_price"]),
                stop_loss=float(r["stop_loss"]), take_profit=float(r["take_profit"]),
                lots=float(r["lots"]), pip_value_usd=float(r["pip_value_usd"]),
            )

        pending_orders: Dict[str, PaperPending] = {}
        for r in pend_res.data or []:
            pending_orders[r["pair"]] = PaperPending(
                pair=r["pair"], side=r["side"], order_type=r["order_type"],
                entry_price=float(r["entry_price"]),
                stop_loss=float(r["stop_loss"]), take_profit=float(r["take_profit"]),
                signal_bar_time=r["signal_bar_time"],
                expires_after_bar_time=r["expires_after_bar_time"],
            )

        last_decision: Dict[str, LastDecision] = {}
        for r in dec_res.data or []:
            last_decision[r["pair"]] = LastDecision(
                bar_time=r["bar_time"], decision=r["decision"],
                reason=r.get("reason"), details=r.get("details"),
            )

        last_processed_bar_time: Dict[str, str] = {
            r["pair"]: r["bar_time"] for r in (lpb_res.data or [])
        }

        return PaperState(
            run_name=run["run_name"],
            config_file=run["config_file"],
            pairs=list(run["pairs"]),
            starting_equity=float(run["starting_equity"]),
            started_at=run["started_at"],
            last_tick_at=run.get("last_tick_at"),
            tick_count=int(run.get("tick_count") or 0),
            current_equity=float(run["current_equity"]),
            open_positions=open_positions,
            pending_orders=pending_orders,
            last_decision=last_decision,
            last_processed_bar_time=last_processed_bar_time,
        )
    except Exception as e:
        logger.exception("DB load_state_from_db failed: %s", e)
        return None


def fetch_run_summary(run_name: str) -> Optional[Dict[str, Any]]:
    c = _client()
    if c is None:
        return None
    res = c.table("runs").select("*").eq("run_name", run_name).execute()
    if not res.data:
        return None
    return res.data[0]


def fetch_open_positions(run_name: str) -> List[Dict[str, Any]]:
    c = _client()
    if c is None:
        return []
    return c.table("positions").select("*").eq("run_name", run_name).execute().data or []


def fetch_pending_orders(run_name: str) -> List[Dict[str, Any]]:
    c = _client()
    if c is None:
        return []
    return c.table("pending_orders").select("*").eq("run_name", run_name).execute().data or []


def fetch_last_decisions(run_name: str) -> List[Dict[str, Any]]:
    c = _client()
    if c is None:
        return []
    return c.table("last_decisions").select("*").eq("run_name", run_name).execute().data or []


def fetch_trades(run_name: str, pair: Optional[str] = None,
                 limit: Optional[int] = None) -> List[Dict[str, Any]]:
    c = _client()
    if c is None:
        return []
    q = c.table("trades").select("*").eq("run_name", run_name)
    if pair:
        q = q.eq("pair", pair)
    q = q.order("entry_time", desc=True)
    if limit:
        q = q.limit(limit)
    return q.execute().data or []


def fetch_equity_curve(run_name: str) -> List[Dict[str, Any]]:
    c = _client()
    if c is None:
        return []
    return (
        c.table("equity_snapshots").select("*")
         .eq("run_name", run_name).order("timestamp").execute().data
    ) or []


def list_runs() -> List[Dict[str, Any]]:
    c = _client()
    if c is None:
        return []
    return c.table("runs").select("*").order("started_at", desc=True).execute().data or []
