"""Property-based tests for pricing_rules.py invariants."""
from __future__ import annotations

from decimal import Decimal

from hypothesis import given, settings
from hypothesis import strategies as st

from anteroom.services import pricing_rules as pr

_SETTINGS = settings(derandomize=True, database=None, max_examples=120, deadline=None)

_MARKET_ST = st.sampled_from(pr.MARKETPLACES)
_ANCHOR_ST = st.sampled_from(pr.ANCHORS)
_ROUNDING_ST = st.sampled_from(pr.ROUNDINGS)

_PRICE_ST = st.decimals(
    min_value=Decimal("0.01"),
    max_value=Decimal("25000.00"),
    allow_nan=False,
    allow_infinity=False,
    places=2,
)

_PERCENT_ST = st.floats(
    min_value=pr.MIN_PERCENT,
    max_value=pr.MAX_PERCENT,
    allow_nan=False,
    allow_infinity=False,
)

_FIXED_ST = st.floats(
    min_value=-pr.MAX_FIXED,
    max_value=pr.MAX_FIXED,
    allow_nan=False,
    allow_infinity=False,
)

_UNDER_ST = st.one_of(
    st.none(),
    st.fixed_dictionaries(
        {
            "below": st.floats(min_value=0.01, max_value=pr.MAX_FIXED, allow_nan=False, allow_infinity=False),
            "percent": _PERCENT_ST,
            "fixed": _FIXED_ST,
            "on": st.sampled_from(pr.UNDER_TARGETS),
        }
    ),
)

_CLEAN_RULE_INPUT_ST = st.fixed_dictionaries(
    {
        "percent": _PERCENT_ST,
        "fixed": _FIXED_ST,
        "rounding": _ROUNDING_ST,
        "under": _UNDER_ST,
    }
)

_ARBITRARY_JSON_ST = st.recursive(
    st.one_of(
        st.none(),
        st.booleans(),
        st.integers(min_value=-10_000, max_value=10_000),
        st.floats(allow_nan=True, allow_infinity=True),
        st.text(max_size=12),
    ),
    lambda children: st.one_of(
        st.lists(children, max_size=4),
        st.dictionaries(st.text(max_size=12), children, max_size=5),
    ),
    max_leaves=12,
)


@_SETTINGS
@given(raw=_ARBITRARY_JSON_ST)
def test_normalize_is_total_and_idempotent(raw):
    first = pr.normalize(raw)
    second = pr.normalize(first)
    assert second == first
    assert isinstance(first["enabled"], bool)
    assert first["anchor"] in pr.ANCHORS
    assert set(first["rules"]) == set(pr.MARKETPLACES)
    for market, rule in first["rules"].items():
        assert pr.MIN_PERCENT <= rule["percent"] <= pr.MAX_PERCENT
        assert -pr.MAX_FIXED <= rule["fixed"] <= pr.MAX_FIXED
        assert rule["rounding"] in pr.ROUNDINGS
        if market in pr.WHOLE_DOLLAR_ONLY:
            assert rule["rounding"] == "whole"


@_SETTINGS
@given(
    enabled=st.booleans(),
    anchor=_ANCHOR_ST,
    rules=st.dictionaries(_MARKET_ST, _CLEAN_RULE_INPUT_ST, max_size=len(pr.MARKETPLACES)),
)
def test_normalize_preserves_valid_rules_and_tier_marker_idempotently(enabled, anchor, rules):
    payload = {"enabled": enabled, "anchor": anchor, "rules": rules, pr.TIERS_KEY: 1}
    once = pr.normalize(payload)
    twice = pr.normalize({**once, pr.TIERS_KEY: 1})
    assert once == twice
    assert once["enabled"] is enabled
    assert once["anchor"] == anchor


@_SETTINGS
@given(amount=_PRICE_ST, rounding=_ROUNDING_ST, market=_MARKET_ST)
def test_round_price_invariants(amount, rounding, market):
    rounded = pr.round_price(amount, rounding, market)
    assert rounded.is_finite()
    assert rounded > 0
    quantized = amount.quantize(Decimal("0.01"))
    # Rounding never undercuts the fee-adjusted quantized amount.
    assert rounded >= quantized
    if market in pr.WHOLE_DOLLAR_ONLY or rounding == "whole":
        assert rounded == rounded.to_integral_value()
        assert rounded - quantized < Decimal("1.00")
    elif rounding == "99":
        cents = (rounded - rounded.to_integral_value(rounding="ROUND_FLOOR"))
        assert cents == Decimal("0.99")
        assert rounded - quantized < Decimal("1.00")
    else:
        assert rounded == quantized


@_SETTINGS
@given(anchor_price=_PRICE_ST, raw_rule=_CLEAN_RULE_INPUT_ST, market=_MARKET_ST)
def test_apply_rule_returns_positive_finite_bounded_price_or_none(anchor_price, raw_rule, market):
    rule = pr.clean_rule(raw_rule, market)
    priced = pr.apply_rule(anchor_price, rule, market)
    if priced is None:
        return
    assert priced.is_finite()
    assert priced > 0
    if market in pr.WHOLE_DOLLAR_ONLY or rule["rounding"] == "whole":
        assert priced == priced.to_integral_value()
    elif rule["rounding"] == "99":
        frac = priced - priced.to_integral_value(rounding="ROUND_FLOOR")
        assert frac == Decimal("0.99")
    # Upper bound: even at MAX_PERCENT (+500%), +MAX_FIXED (+1000), and rounding up < $1.
    max_possible = anchor_price * Decimal("6") + Decimal(str(pr.MAX_FIXED)) + Decimal("2")
    assert priced <= max_possible


@_SETTINGS
@given(anchor_price=_PRICE_ST, anchor=_ANCHOR_ST, market=_MARKET_ST)
def test_default_rules_always_yield_positive_valid_prices(anchor_price, anchor, market):
    rule = pr.default_rule(market, anchor)
    priced = pr.apply_rule(anchor_price, rule, market)
    if priced is not None:
        assert priced.is_finite()
        assert priced > 0
        if market in pr.WHOLE_DOLLAR_ONLY:
            assert priced == priced.to_integral_value()


@_SETTINGS
@given(
    anchor_price=st.decimals(min_value=Decimal("5.00"), max_value=Decimal("500.00"), places=2, allow_nan=False, allow_infinity=False),
    delta=st.decimals(min_value=Decimal("0.01"), max_value=Decimal("200.00"), places=2, allow_nan=False, allow_infinity=False),
    percent=st.floats(min_value=0.0, max_value=200.0, allow_nan=False, allow_infinity=False),
    fixed=st.floats(min_value=0.0, max_value=50.0, allow_nan=False, allow_infinity=False),
    rounding=_ROUNDING_ST,
    market=_MARKET_ST,
)
def test_apply_rule_is_monotone_in_anchor_price_for_flat_nonnegative_rules(
    anchor_price, delta, percent, fixed, rounding, market
):
    rule = pr.clean_rule({"percent": percent, "fixed": fixed, "rounding": rounding}, market)
    low = pr.apply_rule(anchor_price, rule, market)
    high = pr.apply_rule(anchor_price + delta, rule, market)
    assert low is not None and high is not None
    assert high >= low
