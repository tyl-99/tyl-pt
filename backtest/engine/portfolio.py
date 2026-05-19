"""
Portfolio: equity, position sizing, trade ledger.

Position sizing model (per design):
  - 1% of current account equity at risk per trade
  - lots = risk_dollars / (stop_pips * pip_value_usd_per_lot)
  - pip_value_usd_per_lot:
      EUR/USD, GBP/USD (USD as quote): $10
      EUR/GBP (GBP as quote): $10 * GBPUSD_rate_at_entry
"""

from __future__ import annotations

import datetime
from typing import Callable, Dict, List, Optional, Tuple

from .execution import Trade, pip_size


PIP_VALUE_STD_LOT = 10.0  # USD per pip for a 100k-unit position where USD is the quote
STANDARD_LOT_UNITS = 100_000.0


class Portfolio:
    def __init__(self, starting_equity: float = 10_000.0, risk_pct: float = 0.01,
                 gbpusd_rate_lookup: Optional[Callable[[datetime.datetime], Optional[float]]] = None):
        self.starting_equity = starting_equity
        self.risk_pct = risk_pct
        self.gbpusd_rate_lookup = gbpusd_rate_lookup
        self.closed_trades: List[Trade] = []
        self.equity_points: List[Tuple[datetime.datetime, float]] = []
        self._running_equity = starting_equity

    @property
    def equity(self) -> float:
        return self._running_equity

    def pip_value_usd_per_lot(self, pair: str, at_time: datetime.datetime) -> float:
        if pair in ("EUR_USD", "GBP_USD"):
            return PIP_VALUE_STD_LOT
        if pair == "EUR_GBP":
            rate = self.gbpusd_rate_lookup(at_time) if self.gbpusd_rate_lookup else None
            if rate is None or rate <= 0:
                raise RuntimeError(f"GBPUSD rate unavailable at {at_time} for EUR_GBP pip-value")
            return PIP_VALUE_STD_LOT * rate
        if "JPY" in pair:
            raise NotImplementedError("JPY pairs not in v1 scope")
        raise ValueError(f"Unsupported pair: {pair}")

    def size_position(self, pair: str, entry_price: float, stop_loss: float,
                      at_time: datetime.datetime) -> Tuple[float, float]:
        """Returns (lots, pip_value_usd_per_lot). Lots may be 0 if stop distance is invalid."""
        ps = pip_size(pair)
        stop_pips = abs(entry_price - stop_loss) / ps
        if stop_pips <= 0:
            return (0.0, 0.0)
        pip_value = self.pip_value_usd_per_lot(pair, at_time)
        risk_dollars = self._running_equity * self.risk_pct
        lots = risk_dollars / (stop_pips * pip_value)
        return (lots, pip_value)

    def record_trade(self, trade: Trade) -> None:
        """Add a closed trade to the ledger and update running equity."""
        self._running_equity += trade.dollar_pl
        trade.equity_after = self._running_equity
        self.closed_trades.append(trade)
        self.equity_points.append((trade.exit_time, self._running_equity))

    def reset(self) -> None:
        self._running_equity = self.starting_equity
        self.closed_trades.clear()
        self.equity_points.clear()
