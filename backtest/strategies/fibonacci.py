"""
Fibonacci retracement strategy.

Logic:
  - Look back `lookback` bars; find the swing high and swing low.
  - If swing low came before swing high → recent up-swing; look to BUY on retracement.
  - If swing high came before swing low → recent down-swing; look to SELL on retracement.
  - Compute fib retracement levels (38.2%, 50%, 61.8%) and trigger when price
    is within tolerance of any of them.
  - SL beyond the swing extreme. TP at rr_ratio × risk.

Entries use LIMIT orders at current close.
"""

from __future__ import annotations

from typing import Optional, Tuple

import numpy as np
import pandas as pd

from backtest.engine.execution import Signal


class FibonacciStrategy:
    def __init__(self, oanda_pair: str,
                 lookback: int = 50,
                 retrace_levels: Tuple[float, ...] = (0.382, 0.5, 0.618),
                 tolerance_atr: float = 0.3,
                 sl_buffer_atr: float = 0.5,
                 rr_ratio: float = 2.0,
                 atr_period: int = 14,
                 min_swing_atr: float = 2.0,
                 cooldown_bars: int = 10):
        self.oanda_pair = oanda_pair
        self.lookback = lookback
        self.retrace_levels = tuple(retrace_levels)
        self.tolerance_atr = tolerance_atr
        self.sl_buffer_atr = sl_buffer_atr
        self.rr_ratio = rr_ratio
        self.atr_period = atr_period
        self.min_swing_atr = min_swing_atr
        self.cooldown_bars = cooldown_bars
        self._last_signal_idx = -10**9

    def on_bar(self, history: pd.DataFrame) -> Optional[Signal]:
        n = len(history)
        if n < max(self.lookback, self.atr_period) + 2:
            return None
        if n - self._last_signal_idx < self.cooldown_bars:
            return None

        window = history.iloc[-self.lookback:]
        h = window["high"].to_numpy()
        l = window["low"].to_numpy()
        high_idx = int(h.argmax())
        low_idx = int(l.argmin())
        swing_high = float(h[high_idx])
        swing_low = float(l[low_idx])
        swing_range = swing_high - swing_low
        if swing_range <= 0:
            return None

        # ATR for tolerance + SL buffer.
        full_h = history["high"].to_numpy()[-self.atr_period:]
        full_l = history["low"].to_numpy()[-self.atr_period:]
        full_c_prev = history["close"].to_numpy()[-self.atr_period - 1:-1]
        atr = float(np.maximum.reduce([
            full_h - full_l,
            np.abs(full_h - full_c_prev),
            np.abs(full_l - full_c_prev),
        ]).mean())
        if atr <= 0:
            return None

        # Reject swings smaller than min_swing_atr × ATR — not meaningful.
        if swing_range < self.min_swing_atr * atr:
            return None

        current_close = float(history["close"].iloc[-1])
        tol = self.tolerance_atr * atr
        buf = self.sl_buffer_atr * atr

        # Up-swing: swing-low older than swing-high. Watch for BUY on pullback.
        if low_idx < high_idx:
            for lvl in self.retrace_levels:
                fib_price = swing_high - swing_range * lvl
                if abs(current_close - fib_price) <= tol and current_close < swing_high:
                    sl = swing_low - buf
                    risk = current_close - sl
                    if risk <= 0:
                        continue
                    tp = current_close + risk * self.rr_ratio
                    self._last_signal_idx = n
                    return Signal(
                        pair=self.oanda_pair, side="BUY",
                        entry_price=current_close, stop_loss=sl, take_profit=tp,
                        order_type="LIMIT",
                    )
        # Down-swing: swing-high older than swing-low. Watch for SELL on bounce.
        elif high_idx < low_idx:
            for lvl in self.retrace_levels:
                fib_price = swing_low + swing_range * lvl
                if abs(current_close - fib_price) <= tol and current_close > swing_low:
                    sl = swing_high + buf
                    risk = sl - current_close
                    if risk <= 0:
                        continue
                    tp = current_close - risk * self.rr_ratio
                    self._last_signal_idx = n
                    return Signal(
                        pair=self.oanda_pair, side="SELL",
                        entry_price=current_close, stop_loss=sl, take_profit=tp,
                        order_type="LIMIT",
                    )

        return None


FIB_PARAMS = {"lookback", "retrace_levels", "tolerance_atr", "sl_buffer_atr", "rr_ratio",
              "atr_period", "min_swing_atr", "cooldown_bars"}
