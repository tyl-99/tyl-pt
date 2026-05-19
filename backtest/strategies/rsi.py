"""
RSI mean-reversion strategy.

Logic:
  - Compute RSI(period).
  - BUY when RSI crosses up through `oversold` (was below on prev bar).
  - SELL when RSI crosses down through `overbought` (was above on prev bar).
  - SL: entry ± atr_sl_mult × ATR(14).
  - TP: entry ± rr_ratio × risk.
"""

from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

from backtest.engine.execution import Signal


def _rsi(close: np.ndarray, period: int) -> float:
    if len(close) < period + 1:
        return float("nan")
    diff = np.diff(close[-(period + 1):])
    gains = np.where(diff > 0, diff, 0.0)
    losses = np.where(diff < 0, -diff, 0.0)
    avg_gain = gains.mean()
    avg_loss = losses.mean()
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


class RSIStrategy:
    def __init__(self, oanda_pair: str,
                 rsi_period: int = 14,
                 oversold: float = 30.0,
                 overbought: float = 70.0,
                 atr_period: int = 14,
                 atr_sl_mult: float = 1.5,
                 rr_ratio: float = 1.5,
                 cooldown_bars: int = 5):
        self.oanda_pair = oanda_pair
        self.rsi_period = rsi_period
        self.oversold = oversold
        self.overbought = overbought
        self.atr_period = atr_period
        self.atr_sl_mult = atr_sl_mult
        self.rr_ratio = rr_ratio
        self.cooldown_bars = cooldown_bars
        self._last_signal_idx = -10**9

    def on_bar(self, history: pd.DataFrame) -> Optional[Signal]:
        n = len(history)
        warmup = max(self.rsi_period, self.atr_period) + 2
        if n < warmup:
            return None
        if n - self._last_signal_idx < self.cooldown_bars:
            return None

        close = history["close"].to_numpy()
        high = history["high"].to_numpy()
        low = history["low"].to_numpy()

        rsi_now = _rsi(close, self.rsi_period)
        rsi_prev = _rsi(close[:-1], self.rsi_period)
        if np.isnan(rsi_now) or np.isnan(rsi_prev):
            return None

        h = high[-self.atr_period:]
        l = low[-self.atr_period:]
        prev_c = close[-self.atr_period - 1:-1]
        atr = float(np.maximum.reduce([h - l, np.abs(h - prev_c), np.abs(l - prev_c)]).mean())
        if atr <= 0:
            return None

        current_close = float(close[-1])
        risk = self.atr_sl_mult * atr

        if rsi_prev < self.oversold <= rsi_now:
            self._last_signal_idx = n
            return Signal(
                pair=self.oanda_pair, side="BUY",
                entry_price=current_close,
                stop_loss=current_close - risk,
                take_profit=current_close + risk * self.rr_ratio,
                order_type="LIMIT",
            )
        if rsi_prev > self.overbought >= rsi_now:
            self._last_signal_idx = n
            return Signal(
                pair=self.oanda_pair, side="SELL",
                entry_price=current_close,
                stop_loss=current_close + risk,
                take_profit=current_close - risk * self.rr_ratio,
                order_type="LIMIT",
            )
        return None


RSI_PARAMS = {"rsi_period", "oversold", "overbought", "atr_period", "atr_sl_mult", "rr_ratio", "cooldown_bars"}
