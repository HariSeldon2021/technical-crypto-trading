from technical_crypto_trading.slippage import (
    SlippageModel,
    apply_adverse_slippage,
    compute_slippage_bps,
)


def test_slippage_grows_with_participation() -> None:
    model = SlippageModel(base_bps=2, impact_k=10, max_slippage_bps=100)
    low = compute_slippage_bps(order_notional=100, bar_notional_volume=1_000_000, model=model)
    high = compute_slippage_bps(order_notional=50_000, bar_notional_volume=1_000_000, model=model)
    assert high > low


def test_slippage_caps_when_no_volume() -> None:
    model = SlippageModel(max_slippage_bps=90)
    bps = compute_slippage_bps(order_notional=1_000, bar_notional_volume=0, model=model)
    assert bps == 90


def test_apply_adverse_slippage_directions() -> None:
    rate = 100.0
    assert apply_adverse_slippage(rate, 10.0, side="long", is_entry=True) > rate
    assert apply_adverse_slippage(rate, 10.0, side="long", is_entry=False) < rate
    assert apply_adverse_slippage(rate, 10.0, side="short", is_entry=True) < rate
    assert apply_adverse_slippage(rate, 10.0, side="short", is_entry=False) > rate
