"""Trend-following strategy with volume-aware slippage and position sizing."""

from __future__ import annotations

from datetime import datetime
from typing import ClassVar

import numpy as np
import talib.abstract as ta
from freqtrade.persistence import Trade
from freqtrade.strategy import IStrategy, merge_informative_pair
from pandas import DataFrame

from technical_crypto_trading.slippage import (
    SlippageModel,
    apply_adverse_slippage,
    compute_slippage_bps,
)


class TrendVolumeStrategy(IStrategy):
    """Simple EMA trend strategy for spot and futures."""

    INTERFACE_VERSION = 3

    can_short: bool = False
    timeframe = "5m"
    startup_candle_count = 240

    minimal_roi: ClassVar[dict[str, float]] = {
        "0": 0.04,
        "240": 0.015,
        "720": 0.0,
    }
    stoploss = -0.08

    process_only_new_candles = True
    use_exit_signal = True
    exit_profit_only = False
    ignore_roi_if_entry_signal = False

    order_types: ClassVar[dict[str, str | bool]] = {
        "entry": "limit",
        "exit": "limit",
        "stoploss": "market",
        "stoploss_on_exchange": False,
    }

    order_time_in_force: ClassVar[dict[str, str]] = {
        "entry": "GTC",
        "exit": "GTC",
    }

    protections: ClassVar[list[dict[str, int | float | bool | str]]] = [
        {
            "method": "CooldownPeriod",
            "stop_duration_candles": 4,
        },
        {
            "method": "StoplossGuard",
            "lookback_period_candles": 288,
            "trade_limit": 6,
            "stop_duration_candles": 48,
            "required_profit": -0.02,
            "only_per_pair": False,
        },
        {
            "method": "MaxDrawdown",
            "lookback_period_candles": 288,
            "trade_limit": 12,
            "stop_duration_candles": 96,
            "max_allowed_drawdown": 0.12,
        },
    ]

    slippage_model = SlippageModel(
        base_bps=4.0,
        impact_k=18.0,
        max_slippage_bps=120.0,
        low_liquidity_ratio=0.015,
        low_liquidity_penalty_bps=25.0,
    )

    max_volume_participation = 0.03
    risk_per_trade = 0.01
    default_leverage = 2.0

    def informative_pairs(self):
        return [(pair, "1h") for pair in self.dp.current_whitelist()]

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["ema_fast"] = ta.EMA(dataframe, timeperiod=20)
        dataframe["ema_slow"] = ta.EMA(dataframe, timeperiod=55)
        dataframe["rsi"] = ta.RSI(dataframe, timeperiod=14)
        dataframe["atr"] = ta.ATR(dataframe, timeperiod=14)
        dataframe["notional_volume"] = dataframe["close"] * dataframe["volume"]

        informative = self.dp.get_pair_dataframe(pair=metadata["pair"], timeframe="1h")
        if informative.empty:
            return dataframe

        informative["ema_fast"] = ta.EMA(informative, timeperiod=20)
        informative["ema_slow"] = ta.EMA(informative, timeperiod=55)
        informative["rsi"] = ta.RSI(informative, timeperiod=14)

        dataframe = merge_informative_pair(
            dataframe,
            informative,
            self.timeframe,
            "1h",
            ffill=True,
        )

        dataframe["trend_up_1h"] = dataframe["ema_fast_1h"] > dataframe["ema_slow_1h"]
        dataframe["trend_down_1h"] = dataframe["ema_fast_1h"] < dataframe["ema_slow_1h"]
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe.loc[
            (
                (dataframe["volume"] > 0)
                & (dataframe["ema_fast"] > dataframe["ema_slow"])
                & (dataframe["close"] > dataframe["ema_fast"])
                & (dataframe["trend_up_1h"])
                & (dataframe["rsi"] > 50)
            ),
            ["enter_long", "enter_tag"],
        ] = (1, "trend_follow_long")

        is_futures = self.config.get("trading_mode") == "futures"
        if is_futures and self.can_short:
            dataframe.loc[
                (
                    (dataframe["volume"] > 0)
                    & (dataframe["ema_fast"] < dataframe["ema_slow"])
                    & (dataframe["close"] < dataframe["ema_fast"])
                    & (dataframe["trend_down_1h"])
                    & (dataframe["rsi"] < 50)
                ),
                ["enter_short", "enter_tag"],
            ] = (1, "trend_follow_short")

        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe.loc[
            (
                (dataframe["volume"] > 0)
                & ((dataframe["close"] < dataframe["ema_fast"]) | (dataframe["rsi"] > 74))
            ),
            ["exit_long", "exit_tag"],
        ] = (1, "trend_exit_long")

        if self.config.get("trading_mode") == "futures" and self.can_short:
            dataframe.loc[
                (
                    (dataframe["volume"] > 0)
                    & ((dataframe["close"] > dataframe["ema_fast"]) | (dataframe["rsi"] < 26))
                ),
                ["exit_short", "exit_tag"],
            ] = (1, "trend_exit_short")

        return dataframe

    def _latest_notional_volume(self, pair: str) -> float:
        analyzed, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
        if analyzed.empty:
            return 0.0

        candle = analyzed.iloc[-1]
        close = float(candle.get("close", 0.0))
        volume = float(candle.get("volume", 0.0))
        return max(close * volume, 0.0)

    def _entry_notional_guess(self, proposed_stake: float) -> float:
        if proposed_stake > 0:
            return proposed_stake

        if self.wallets:
            return max(self.wallets.get_total_stake_amount() * 0.05, 0.0)

        return 0.0

    def _configured_stake_amount(self) -> float:
        stake_cfg = self.config.get("stake_amount")
        if isinstance(stake_cfg, (int, float)):
            return float(stake_cfg)
        return 0.0

    def custom_stake_amount(
        self,
        pair: str,
        current_time: datetime,
        current_rate: float,
        proposed_stake: float,
        min_stake: float | None,
        max_stake: float,
        leverage: float,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> float:
        del current_time, current_rate, entry_tag, side, kwargs

        notional_volume = self._latest_notional_volume(pair)
        if notional_volume <= 0:
            return 0.0

        liquidity_cap = notional_volume * self.max_volume_participation

        wallet_cap = self.wallets.get_total_stake_amount() if self.wallets else max_stake

        stop_distance = abs(self.stoploss)
        risk_cap = (
            (wallet_cap * self.risk_per_trade) / stop_distance if stop_distance > 0 else max_stake
        )

        candidate = min(proposed_stake, max_stake, liquidity_cap, risk_cap)

        if min_stake and candidate < min_stake:
            return 0.0

        return max(candidate, 0.0)

    def custom_entry_price(
        self,
        pair: str,
        trade: Trade | None,
        current_time: datetime,
        proposed_rate: float,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> float:
        del trade, current_time, entry_tag, kwargs

        bar_notional_volume = self._latest_notional_volume(pair)
        order_notional = self._entry_notional_guess(proposed_stake=self._configured_stake_amount())

        if bar_notional_volume <= 0:
            return proposed_rate

        participation = order_notional / bar_notional_volume if bar_notional_volume > 0 else np.inf

        slippage_bps = compute_slippage_bps(
            order_notional,
            bar_notional_volume,
            self.slippage_model,
        )

        if participation > self.max_volume_participation:
            slippage_bps = min(slippage_bps * 2.0, self.slippage_model.max_slippage_bps)

        return apply_adverse_slippage(proposed_rate, slippage_bps, side=side, is_entry=True)

    def custom_exit_price(
        self,
        pair: str,
        trade: Trade,
        current_time: datetime,
        proposed_rate: float,
        current_profit: float,
        exit_tag: str | None,
        **kwargs,
    ) -> float:
        del current_time, current_profit, exit_tag, kwargs

        bar_notional_volume = self._latest_notional_volume(pair)
        order_notional = float(trade.stake_amount)

        slippage_bps = compute_slippage_bps(
            order_notional,
            bar_notional_volume,
            self.slippage_model,
        )
        side = "short" if trade.is_short else "long"
        return apply_adverse_slippage(proposed_rate, slippage_bps, side=side, is_entry=False)

    def leverage(
        self,
        pair: str,
        current_time: datetime,
        current_rate: float,
        proposed_leverage: float,
        max_leverage: float,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> float:
        del pair, current_time, current_rate, proposed_leverage, entry_tag, side, kwargs
        return min(self.default_leverage, max_leverage)


class TrendVolumeFuturesStrategy(TrendVolumeStrategy):
    """Futures-enabled variant with short entries enabled."""

    can_short: bool = True
