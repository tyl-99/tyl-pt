"""
Strategy adapter for the backtest engine.

The live strategy classes return a dict with keys
{"decision", "entry_price", "stop_loss", "take_profit", ...}.
We wrap them so they expose `on_bar(df) -> Optional[Signal]` for the engine.

News-sentiment filter is forced off here (already default in live, made explicit).
"""

from __future__ import annotations

from typing import Optional

import pandas as pd

from backtest.engine.execution import Signal

from .eurusd import EURUSDSTRATEGY
from .gbpusd import GBPUSDStrategy
from .eurgbp import EURGBPStrategy
from ._fast_zones import monkeypatch_fast_zones

monkeypatch_fast_zones(EURUSDSTRATEGY, GBPUSDStrategy, EURGBPStrategy)


OANDA_TO_SLASH = {
    "EUR_USD": "EUR/USD",
    "GBP_USD": "GBP/USD",
    "EUR_GBP": "EUR/GBP",
}

STRATEGY_CLASSES = {
    "EUR_USD": EURUSDSTRATEGY,
    "GBP_USD": GBPUSDStrategy,
    "EUR_GBP": EURGBPStrategy,
}


class StrategyAdapter:
    """Thin wrapper translating live-strategy output to the engine's Signal type.

    Extra kwargs are forwarded to the live strategy constructor — use this to
    override RSI thresholds, R:R, SL buffer, etc. for tuning runs.
    """

    def __init__(self, oanda_pair: str, **strategy_kwargs):
        if oanda_pair not in STRATEGY_CLASSES:
            raise ValueError(f"No strategy for pair: {oanda_pair}")
        self.oanda_pair = oanda_pair
        self.slash_pair = OANDA_TO_SLASH[oanda_pair]
        cls = STRATEGY_CLASSES[oanda_pair]
        # Force news sentiment off in backtest (no historical news available).
        strategy_kwargs.pop("enable_news_sentiment_filter", None)
        self.live = cls(
            target_pair=self.slash_pair,
            enable_news_sentiment_filter=False,
            **strategy_kwargs,
        )

    def on_bar(self, history: pd.DataFrame) -> Optional[Signal]:
        result = self.live.analyze_trade_signal(history, self.slash_pair)
        if not result or result.get("decision") not in ("BUY", "SELL"):
            return None
        return Signal(
            pair=self.oanda_pair,
            side=result["decision"],
            entry_price=float(result["entry_price"]),
            stop_loss=float(result["stop_loss"]),
            take_profit=float(result["take_profit"]),
            order_type="LIMIT",
        )

    @property
    def blocking_reasons(self):
        return getattr(self.live, "blocking_reasons_counts", {})


from .bollinger import BollingerBandStrategy, BB_PARAMS
from .donchian import DonchianStrategy, DONCHIAN_PARAMS
from .rsi import RSIStrategy, RSI_PARAMS
from .ma_cross import MACrossStrategy, MA_PARAMS
from .fibonacci import FibonacciStrategy, FIB_PARAMS


SD_PARAMS = {
    "zone_lookback", "base_max_candles", "move_min_ratio", "zone_width_max_pips",
    "risk_reward_ratio", "sl_buffer_pips",
    "ema_periods",
    "rsi_period", "rsi_oversold", "rsi_overbought",
    "enable_volume_filter", "min_volume_factor",
    "enable_session_hours_filter",
}

STRATEGY_REGISTRY = {
    "supply_demand": (StrategyAdapter, SD_PARAMS),
    "bollinger_bands": (BollingerBandStrategy, BB_PARAMS),
    "donchian": (DonchianStrategy, DONCHIAN_PARAMS),
    "rsi": (RSIStrategy, RSI_PARAMS),
    "ma_cross": (MACrossStrategy, MA_PARAMS),
    "fibonacci": (FibonacciStrategy, FIB_PARAMS),
}


def make_strategy(oanda_pair: str, strategy_type: str = "supply_demand", **kwargs):
    """Dispatch to the right strategy class, filtering kwargs to what the class understands.

    Unknown kwargs are silently dropped (they may belong to a different strategy type
    in the same YAML config).
    """
    if strategy_type not in STRATEGY_REGISTRY:
        raise ValueError(
            f"Unknown strategy_type: {strategy_type!r}. "
            f"Available: {list(STRATEGY_REGISTRY)}"
        )
    cls, allowed = STRATEGY_REGISTRY[strategy_type]
    filtered = {k: v for k, v in kwargs.items() if k in allowed}
    return cls(oanda_pair, **filtered)


TUNABLE_PARAMS = sorted(SD_PARAMS | BB_PARAMS | DONCHIAN_PARAMS | RSI_PARAMS | MA_PARAMS | FIB_PARAMS)
