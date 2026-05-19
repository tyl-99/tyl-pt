"""
Bar-by-bar backtest engine. Time-interleaved across pairs so the shared portfolio
sees realized P&L from all pairs as it grows.

Contract with strategy:
  strategy.on_bar(df_history_up_to_and_including_i: pd.DataFrame) -> Optional[Signal]

The engine never passes future bars. The fill model lives in execution.py.
"""

from __future__ import annotations

import datetime
import logging
from typing import Any, Dict, List, Optional

import pandas as pd
from tqdm import tqdm

from .execution import (
    PendingOrder,
    Signal,
    Trade,
    check_exit,
    check_fill,
    is_last_bar_of_week,
)
from .portfolio import Portfolio

logger = logging.getLogger(__name__)


DEFAULT_EXPIRATION_BARS = 1  # pending order survives 1 bar past the signal bar


class Backtester:
    def __init__(self, pair_dfs: Dict[str, pd.DataFrame], strategies: Dict[str, Any],
                 portfolio: Portfolio, expiration_bars: int = DEFAULT_EXPIRATION_BARS):
        if set(pair_dfs.keys()) != set(strategies.keys()):
            raise ValueError("pair_dfs and strategies must share the same keys")
        for pair, df in pair_dfs.items():
            if df["timestamp"].is_monotonic_increasing is False:
                raise ValueError(f"{pair} timestamps not sorted")
        self.pair_dfs = {p: df.reset_index(drop=True) for p, df in pair_dfs.items()}
        self.strategies = strategies
        self.portfolio = portfolio
        self.expiration_bars = expiration_bars
        self.pending: Dict[str, Optional[PendingOrder]] = {p: None for p in pair_dfs}
        self.open_trade: Dict[str, Optional[Trade]] = {p: None for p in pair_dfs}
        self.timeline = self._build_master_timeline()

    def _build_master_timeline(self) -> List[datetime.datetime]:
        """Union of all timestamps across all pairs, sorted ascending."""
        all_ts = set()
        for df in self.pair_dfs.values():
            all_ts.update(df["timestamp"].tolist())
        return sorted(all_ts)

    def run(self, progress: bool = True) -> List[Trade]:
        """Run the backtest. Returns the closed-trade ledger."""
        pair_cursors = {p: 0 for p in self.pair_dfs}
        pair_index_for_ts: Dict[str, Dict[datetime.datetime, int]] = {
            p: {ts: i for i, ts in enumerate(df["timestamp"])}
            for p, df in self.pair_dfs.items()
        }

        iterator = tqdm(self.timeline, desc="backtesting") if progress else self.timeline
        for ts in iterator:
            for pair, df in self.pair_dfs.items():
                idx = pair_index_for_ts[pair].get(ts)
                if idx is None:
                    continue
                self._process_bar(pair, df, idx)
                pair_cursors[pair] = idx

        return self.portfolio.closed_trades

    def _process_bar(self, pair: str, df: pd.DataFrame, i: int) -> None:
        bar = df.iloc[i]
        bar_time = bar["timestamp"]
        bar_low = bar["low"]
        bar_high = bar["high"]

        # 1. Check exit on existing open trade (before any new fills).
        if self.open_trade[pair] is not None:
            trade = self.open_trade[pair]
            # Entry bar protection: if we just filled on this same bar, exit logic
            # has already run in step 2 for same-bar entry+exit.
            if trade.entry_time != bar_time:
                exit_result = check_exit(trade, bar_low, bar_high)
                if exit_result is not None:
                    exit_price, reason = exit_result
                    trade.close(bar_time, exit_price, reason, same_bar=False)
                    self.portfolio.record_trade(trade)
                    self.open_trade[pair] = None

        # 2. Check fill on pending order (only if no open position).
        if self.open_trade[pair] is None and self.pending[pair] is not None:
            pend = self.pending[pair]
            if i <= pend.expires_after_bar and i > pend.signal_bar_index:
                fill_price = check_fill(pend, bar_low, bar_high)
                if fill_price is not None:
                    lots, pip_value = self.portfolio.size_position(
                        pair, fill_price, pend.stop_loss, bar_time
                    )
                    if lots > 0:
                        trade = Trade(
                            pair=pair,
                            side=pend.side,
                            entry_time=bar_time,
                            entry_price=fill_price,
                            stop_loss=pend.stop_loss,
                            take_profit=pend.take_profit,
                            lots=lots,
                            pip_value_usd=pip_value,
                        )
                        self.open_trade[pair] = trade
                        self.pending[pair] = None
                        # Same-bar entry + exit check: did the rest of this bar's
                        # range cross SL or TP?
                        exit_result = check_exit(trade, bar_low, bar_high)
                        if exit_result is not None:
                            exit_price, reason = exit_result
                            trade.close(bar_time, exit_price, reason, same_bar=True)
                            self.portfolio.record_trade(trade)
                            self.open_trade[pair] = None
            elif i > pend.expires_after_bar:
                self.pending[pair] = None  # expired without fill

        # 3. Cancel pending order at last Friday bar of the week (weekend gap fix).
        if self.pending[pair] is not None:
            next_ts = df.iloc[i + 1]["timestamp"] if i + 1 < len(df) else None
            if is_last_bar_of_week(bar_time, next_ts):
                self.pending[pair] = None

        # 4. Ask strategy for a new signal using bars up to and including i.
        if self.open_trade[pair] is None:
            history = df.iloc[: i + 1]
            try:
                signal = self.strategies[pair].on_bar(history)
            except Exception as e:
                logger.warning("Strategy error for %s at %s: %s", pair, bar_time, e)
                signal = None
            if signal is not None:
                # Cancel any existing pending (cancel-and-replace).
                self.pending[pair] = PendingOrder(
                    pair=pair,
                    side=signal.side,
                    entry_price=signal.entry_price,
                    stop_loss=signal.stop_loss,
                    take_profit=signal.take_profit,
                    order_type=signal.order_type,
                    signal_bar_index=i,
                    signal_time=bar_time,
                    expires_after_bar=i + self.expiration_bars,
                )


def build_gbpusd_lookup(gbpusd_df: pd.DataFrame):
    """Returns a callable timestamp -> close price for EUR/GBP pip-value calculation.

    Uses asof-lookup so any timestamp resolves to the nearest prior close.
    """
    s = gbpusd_df.set_index("timestamp")["close"].sort_index()

    def lookup(ts: datetime.datetime) -> Optional[float]:
        try:
            idx = s.index.searchsorted(pd.Timestamp(ts), side="right") - 1
            if idx < 0:
                return None
            return float(s.iloc[idx])
        except Exception:
            return None

    return lookup
