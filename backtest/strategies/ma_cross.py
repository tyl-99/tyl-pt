"""
Moving-average crossover (trend-following).

Logic:
  - Compute fast SMA and slow SMA.
  - BUY (STOP just above current close) when fast crosses above slow on the latest bar
    AND the slope of slow is positive over the lookback.
  - SELL when fast crosses below slow AND slope of slow is negative.
  - SL = ATR-based.
  - TP = rr_ratio × risk.

Uses STOP orders so the trade only fills if the breakout continues a bit, filtering
out false crosses.
"""

from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

from backtest.engine.execution import Signal


PIP_SIZE = 0.0001


class MACrossStrategy:
    def __init__(self, oanda_pair: str,
                 fast: int = 10,
                 slow: int = 30,
                 atr_period: int = 14,
                 atr_sl_mult: float = 2.0,
                 rr_ratio: float = 2.0,
                 slope_lookback: int = 5,
                 buffer_pips: float = 1.0,
                 cooldown_bars: int = 5):
        self.oanda_pair = oanda_pair
        self.fast = fast
        self.slow = slow
        self.atr_period = atr_period
        self.atr_sl_mult = atr_sl_mult
        self.rr_ratio = rr_ratio
        self.slope_lookback = slope_lookback
        self.buffer_pips = buffer_pips
        self.cooldown_bars = cooldown_bars
        self._last_signal_idx = -10**9

    def on_bar(self, history: pd.DataFrame) -> Optional[Signal]:
        n = len(history)
        warmup = max(self.slow, self.atr_period) + self.slope_lookback + 1
        if n < warmup:
            return None
        if n - self._last_signal_idx < self.cooldown_bars:
            return None

        close = history["close"].to_numpy()
        high = history["high"].to_numpy()
        low = history["low"].to_numpy()

        fast_now = close[-self.fast:].mean()
        slow_now = close[-self.slow:].mean()
        fast_prev = close[-self.fast - 1:-1].mean()
        slow_prev = close[-self.slow - 1:-1].mean()
        slow_slope = slow_now - close[-self.slow - self.slope_lookback:-self.slope_lookback].mean()

        h = high[-self.atr_period:]
        l = low[-self.atr_period:]
        prev_c = close[-self.atr_period - 1:-1]
        atr = float(np.maximum.reduce([h - l, np.abs(h - prev_c), np.abs(l - prev_c)]).mean())
        if atr <= 0:
            return None

        current_close = float(close[-1])
        buf = self.buffer_pips * PIP_SIZE
        risk = self.atr_sl_mult * atr

        # Bullish cross + uptrending slow
        if fast_prev <= slow_prev and fast_now > slow_now and slow_slope > 0:
            entry = current_close + buf
            self._last_signal_idx = n
            return Signal(
                pair=self.oanda_pair, side="BUY",
                entry_price=entry,
                stop_loss=entry - risk,
                take_profit=entry + risk * self.rr_ratio,
                order_type="STOP",
            )
        # Bearish cross + downtrending slow
        if fast_prev >= slow_prev and fast_now < slow_now and slow_slope < 0:
            entry = current_close - buf
            self._last_signal_idx = n
            return Signal(
                pair=self.oanda_pair, side="SELL",
                entry_price=entry,
                stop_loss=entry + risk,
                take_profit=entry - risk * self.rr_ratio,
                order_type="STOP",
            )
        return None


MA_PARAMS = {"fast", "slow", "atr_period", "atr_sl_mult", "rr_ratio", "slope_lookback", "buffer_pips", "cooldown_bars"}
