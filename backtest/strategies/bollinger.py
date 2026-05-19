"""
Bollinger Band mean-reversion strategy.

Logic:
  - Compute 20-period SMA (middle band) and ±N-stddev bands.
  - BUY when close just crossed below the lower band (oversold relative to recent range).
  - SELL when close just crossed above the upper band (overbought).
  - Stop loss = entry ± atr_sl_mult × ATR(14).
  - Take profit = the SMA (middle band).
  - Skip the signal if TP is too close to entry (< min_tp_atr_mult × ATR) — avoids
    fragile trades where the reward isn't worth the risk.

Backtest-native: emits `Signal` directly, no live-class wrapper.
"""

from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

from backtest.engine.execution import Signal


PIP_SIZE = 0.0001  # All v1 pairs are non-JPY.


class BollingerBandStrategy:
    def __init__(self, oanda_pair: str,
                 bb_period: int = 20,
                 bb_std: float = 2.0,
                 atr_period: int = 14,
                 atr_sl_mult: float = 1.5,
                 min_tp_atr_mult: float = 1.0,
                 cooldown_bars: int = 5):
        self.oanda_pair = oanda_pair
        self.bb_period = bb_period
        self.bb_std = bb_std
        self.atr_period = atr_period
        self.atr_sl_mult = atr_sl_mult
        self.min_tp_atr_mult = min_tp_atr_mult
        self.cooldown_bars = cooldown_bars
        self._last_signal_idx = -10**9  # to enforce cooldown between signals

    def on_bar(self, history: pd.DataFrame) -> Optional[Signal]:
        n = len(history)
        warmup = max(self.bb_period, self.atr_period) + 1
        if n < warmup:
            return None
        if n - self._last_signal_idx < self.cooldown_bars:
            return None

        close = history["close"].to_numpy()
        high = history["high"].to_numpy()
        low = history["low"].to_numpy()

        # Bollinger bands on the latest bb_period closes.
        window = close[-self.bb_period:]
        sma = window.mean()
        std = window.std(ddof=0)
        if std == 0:
            return None
        upper = sma + self.bb_std * std
        lower = sma - self.bb_std * std

        # ATR via simple true-range mean.
        h = high[-self.atr_period:]
        l = low[-self.atr_period:]
        prev_c = close[-self.atr_period - 1:-1]
        tr = np.maximum.reduce([h - l, np.abs(h - prev_c), np.abs(l - prev_c)])
        atr = tr.mean()
        if atr <= 0:
            return None

        current_close = float(close[-1])
        prev_close = float(close[-2])

        # BUY when price just crossed below lower band (oversold reversal setup).
        if prev_close > lower and current_close <= lower:
            sl = current_close - self.atr_sl_mult * atr
            tp = sma
            if tp - current_close < self.min_tp_atr_mult * atr:
                return None
            self._last_signal_idx = n
            return Signal(
                pair=self.oanda_pair, side="BUY",
                entry_price=current_close, stop_loss=sl, take_profit=tp,
                order_type="LIMIT",
            )

        # SELL when price just crossed above upper band.
        if prev_close < upper and current_close >= upper:
            sl = current_close + self.atr_sl_mult * atr
            tp = sma
            if current_close - tp < self.min_tp_atr_mult * atr:
                return None
            self._last_signal_idx = n
            return Signal(
                pair=self.oanda_pair, side="SELL",
                entry_price=current_close, stop_loss=sl, take_profit=tp,
                order_type="LIMIT",
            )

        return None


BB_PARAMS = {"bb_period", "bb_std", "atr_period", "atr_sl_mult", "min_tp_atr_mult", "cooldown_bars"}
