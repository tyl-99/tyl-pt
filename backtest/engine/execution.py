"""
Trade-lifecycle primitives: Signal, PendingOrder, Trade.

Fill model (per design):
  - Strategy emits a Signal at bar i close.
  - Pending order can fill from bar i+1 onward, if the bar's [low, high] crosses entry_price.
  - Once filled, SL/TP checked each subsequent bar; if both touched same bar -> SL first.
  - Same-bar entry+exit: entry first, then SL-first on the remainder of that bar.
  - Pending orders cancelled at last Friday bar of the trading week (weekend gap fix).
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field
from typing import Optional, Tuple


def pip_size(pair: str) -> float:
    return 0.01 if "JPY" in pair else 0.0001


@dataclass
class Signal:
    pair: str
    side: str  # "BUY" or "SELL"
    entry_price: float
    stop_loss: float
    take_profit: float
    order_type: str = "LIMIT"  # "LIMIT" or "STOP"


@dataclass
class PendingOrder:
    pair: str
    side: str
    entry_price: float
    stop_loss: float
    take_profit: float
    order_type: str
    signal_bar_index: int
    signal_time: datetime.datetime
    expires_after_bar: int  # absolute bar index; cancel after this


@dataclass
class Trade:
    pair: str
    side: str
    entry_time: datetime.datetime
    entry_price: float
    stop_loss: float
    take_profit: float
    lots: float
    pip_value_usd: float  # dollars per pip per standard lot (100k units)
    exit_time: Optional[datetime.datetime] = None
    exit_price: Optional[float] = None
    exit_reason: Optional[str] = None  # "tp", "sl", "weekend_cancel" (n/a here), "manual"
    same_bar_exit: bool = False
    dollar_pl: float = 0.0
    pips: float = 0.0
    r_multiple: float = 0.0
    equity_after: float = 0.0
    notes: str = ""

    def close(self, exit_time: datetime.datetime, exit_price: float, reason: str, same_bar: bool = False) -> None:
        self.exit_time = exit_time
        self.exit_price = exit_price
        self.exit_reason = reason
        self.same_bar_exit = same_bar
        ps = pip_size(self.pair)
        direction = 1.0 if self.side == "BUY" else -1.0
        self.pips = (exit_price - self.entry_price) * direction / ps
        self.dollar_pl = self.pips * self.pip_value_usd * self.lots
        risk_pips = abs(self.entry_price - self.stop_loss) / ps
        self.r_multiple = self.pips / risk_pips if risk_pips > 0 else 0.0


def check_fill(order: PendingOrder, bar_low: float, bar_high: float) -> Optional[float]:
    """Returns the fill price if this bar fills the pending order, else None.

    LIMIT BUY:  fill if bar_low  <= entry_price (price dipped to or below entry).
    LIMIT SELL: fill if bar_high >= entry_price.
    STOP BUY:   fill if bar_high >= entry_price (breakout up).
    STOP SELL:  fill if bar_low  <= entry_price (breakout down).
    All fills at entry_price (no spread, no slippage per design).
    """
    if order.order_type == "LIMIT":
        if order.side == "BUY" and bar_low <= order.entry_price:
            return order.entry_price
        if order.side == "SELL" and bar_high >= order.entry_price:
            return order.entry_price
    elif order.order_type == "STOP":
        if order.side == "BUY" and bar_high >= order.entry_price:
            return order.entry_price
        if order.side == "SELL" and bar_low <= order.entry_price:
            return order.entry_price
    return None


def check_exit(trade: Trade, bar_low: float, bar_high: float) -> Optional[Tuple[float, str]]:
    """Returns (exit_price, reason) if this bar exits the trade, else None.

    Same-bar SL+TP collision -> SL first (conservative).
    """
    if trade.side == "BUY":
        sl_hit = bar_low <= trade.stop_loss
        tp_hit = bar_high >= trade.take_profit
    else:
        sl_hit = bar_high >= trade.stop_loss
        tp_hit = bar_low <= trade.take_profit
    if sl_hit:
        return (trade.stop_loss, "sl")
    if tp_hit:
        return (trade.take_profit, "tp")
    return None


def is_last_bar_of_week(bar_time: datetime.datetime, next_bar_time: Optional[datetime.datetime]) -> bool:
    """True if this is the last bar before a weekend gap.

    Forex closes Fri ~22:00 UTC, opens Sun ~22:00 UTC. We detect by gap size: if the
    next bar is more than 6 hours away, this bar is the last of the week.
    """
    if next_bar_time is None:
        return True
    return (next_bar_time - bar_time).total_seconds() > 6 * 3600
