"""
PaperState — durable state for the paper-trading agent.

JSON serialisation, atomic-write so a crash mid-write doesn't corrupt state.
Per-pair open positions, pending orders, last-processed-bar timestamps.
"""

from __future__ import annotations

import datetime
import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass
class PaperPosition:
    pair: str
    side: str  # BUY / SELL
    entry_time: str  # ISO
    entry_price: float
    stop_loss: float
    take_profit: float
    lots: float
    pip_value_usd: float


@dataclass
class PaperPending:
    pair: str
    side: str
    order_type: str  # LIMIT / STOP
    entry_price: float
    stop_loss: float
    take_profit: float
    signal_bar_time: str  # ISO
    expires_after_bar_time: str  # ISO


@dataclass
class LastDecision:
    bar_time: str  # ISO
    decision: str  # BUY / SELL / NO_TRADE / ENTRY_PENDING
    reason: Optional[str] = None
    details: Optional[Dict[str, Any]] = None


@dataclass
class PaperState:
    run_name: str
    config_file: str
    pairs: List[str]
    starting_equity: float
    started_at: str  # ISO
    last_tick_at: Optional[str] = None
    tick_count: int = 0
    current_equity: float = 0.0
    open_positions: Dict[str, PaperPosition] = field(default_factory=dict)
    pending_orders: Dict[str, PaperPending] = field(default_factory=dict)
    last_decision: Dict[str, LastDecision] = field(default_factory=dict)
    last_processed_bar_time: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = asdict(self)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "PaperState":
        d = dict(d)
        d["open_positions"] = {
            k: PaperPosition(**v) for k, v in (d.get("open_positions") or {}).items()
        }
        d["pending_orders"] = {
            k: PaperPending(**v) for k, v in (d.get("pending_orders") or {}).items() if v is not None
        }
        d["last_decision"] = {
            k: LastDecision(**v) for k, v in (d.get("last_decision") or {}).items()
        }
        return cls(**d)


def _atomic_write_json(path: Path, obj: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(obj, f, indent=2, default=str)
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            try: os.remove(tmp_path)
            except OSError: pass


def save_state(state: PaperState, run_dir: Path) -> Path:
    out = Path(run_dir) / "state.json"
    _atomic_write_json(out, state.to_dict())
    # Mirror to Supabase if configured. Import lazily so this module has no hard
    # dependency on supabase-py for local-only use.
    try:
        from backtest.paper import db
        db.upsert_state(state)
    except Exception:
        # db.upsert_state already logs internally — never let DB failure break
        # local state persistence.
        pass
    return out


def load_state(run_dir: Path) -> Optional[PaperState]:
    p = Path(run_dir) / "state.json"
    if not p.exists():
        return None
    with open(p) as f:
        return PaperState.from_dict(json.load(f))


def iso(dt: datetime.datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.isoformat()


def parse_iso(s: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(s)
