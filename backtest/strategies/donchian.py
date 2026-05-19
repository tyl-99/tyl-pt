"""
Donchian channel breakout (Turtle-style) strategy.

Logic:
  - Upper channel = max(high) over the last `channel_period` bars.
  - Lower channel = min(low) over the last `channel_period` bars.
  - BUY on STOP order at upper_channel + buffer when current close approaches the level.
  - SELL on STOP order at lower_channel - buffer.
  - SL = opposite channel.
  - TP = entry ± risk × risk_reward_ratio.
  - Cooldown after each signal to avoid back-to-back entries.

Backtest-native: emits `Signal` directly. Uses STOP orders (price must breakout
beyond the channel to fill).
"""

from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

from backtest.engine.execution import Signal


PIP_SIZE = 0.0001


class DonchianStrategy:
    def __init__(self, oanda_pair: str,
                 channel_period: int = 20,
                 risk_reward_ratio: float = 2.0,
                 buffer_pips: float = 1.0,
                 cooldown_bars: int = 5):
        self.oanda_pair = oanda_pair
        self.channel_period = channel_period
        self.risk_reward_ratio = risk_reward_ratio
        self.buffer_pips = buffer_pips
        self.cooldown_bars = cooldown_bars
        self._last_signal_idx = -10**9

    def on_bar(self, history: pd.DataFrame) -> Optional[Signal]:
        n = len(history)
        if n < self.channel_period + 1:
            return None
        if n - self._last_signal_idx < self.cooldown_bars:
            return None

        high = history["high"].to_numpy()
        low = history["low"].to_numpy()
        close = history["close"].to_numpy()

        # Channel excluding the current bar itself.
        upper = float(high[-self.channel_period - 1:-1].max())
        lower = float(low[-self.channel_period - 1:-1].min())

        current_close = float(close[-1])
        buf = self.buffer_pips * PIP_SIZE

        # Only emit a breakout signal when the current close is already approaching
        # the channel edge. This avoids placing far-away pending stops that get
        # picked off by stale price data on unrelated bars.
        approach_window = (upper - lower) * 0.2  # within 20% of channel range

        # BUY on STOP above upper channel.
        if current_close >= upper - approach_window:
            entry = upper + buf
            sl = lower
            risk = entry - sl
            if risk <= 0:
                return None
            tp = entry + risk * self.risk_reward_ratio
            self._last_signal_idx = n
            return Signal(
                pair=self.oanda_pair, side="BUY",
                entry_price=entry, stop_loss=sl, take_profit=tp,
                order_type="STOP",
            )

        # SELL on STOP below lower channel.
        if current_close <= lower + approach_window:
            entry = lower - buf
            sl = upper
            risk = sl - entry
            if risk <= 0:
                return None
            tp = entry - risk * self.risk_reward_ratio
            self._last_signal_idx = n
            return Signal(
                pair=self.oanda_pair, side="SELL",
                entry_price=entry, stop_loss=sl, take_profit=tp,
                order_type="STOP",
            )

        return None


DONCHIAN_PARAMS = {"channel_period", "risk_reward_ratio", "buffer_pips", "cooldown_bars"}
