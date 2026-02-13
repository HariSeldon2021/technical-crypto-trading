"""Shared slippage helpers for strategy callbacks and reporting."""

from __future__ import annotations

from dataclasses import dataclass
from math import sqrt

BPS_DENOMINATOR = 10_000.0


@dataclass(frozen=True)
class SlippageModel:
    """Configurable volume-aware slippage model."""

    base_bps: float = 4.0
    impact_k: float = 18.0
    max_slippage_bps: float = 120.0
    low_liquidity_ratio: float = 0.01
    low_liquidity_penalty_bps: float = 25.0


def compute_slippage_bps(
    order_notional: float,
    bar_notional_volume: float,
    model: SlippageModel,
) -> float:
    """Return adverse slippage in bps using volume participation."""
    if order_notional <= 0:
        return model.base_bps

    if bar_notional_volume <= 0:
        return model.max_slippage_bps

    participation = max(order_notional / bar_notional_volume, 0.0)
    bps = model.base_bps + (model.impact_k * sqrt(participation))

    if participation >= model.low_liquidity_ratio:
        bps += model.low_liquidity_penalty_bps

    return min(bps, model.max_slippage_bps)


def apply_adverse_slippage(
    proposed_rate: float,
    slippage_bps: float,
    side: str,
    is_entry: bool,
) -> float:
    """Apply adverse slippage to a proposed rate for long/short entry/exit."""
    if proposed_rate <= 0:
        return proposed_rate

    slip = slippage_bps / BPS_DENOMINATOR

    if is_entry:
        if side == "short":
            return proposed_rate * (1 - slip)
        return proposed_rate * (1 + slip)

    if side == "short":
        return proposed_rate * (1 + slip)
    return proposed_rate * (1 - slip)
