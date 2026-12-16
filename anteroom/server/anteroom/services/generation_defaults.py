"""Deterministic marketplace settings on a generated listing.

The model writes listing copy and item facts, but some marketplace controls are
seller policy rather than item attributes: Mercari's shipping payer, Smart
Pricing and label text, and Poshmark's Smart Sell floor. Left to the model they
vary between items in one batch, and Mercari's free-shipping option can charge
the seller unexpectedly. Generation applies the seller's defaults after the
native blocks are restored and before the draft is saved.
"""
from __future__ import annotations

from typing import Any

MERCARI_PAYER = "mercari_specifics.shippingPayerId"
MERCARI_SMART_PRICING = "mercari_specifics.smartPricing"
POSHMARK_SMART_SELL = "poshmark_specifics.smartSell"


def _form_known(listing: dict, market: str) -> bool:
    """False when the captured form for this marketplace is empty or unavailable."""
    from anteroom.services import native_contract

    contracts = listing.get(native_contract.KEY)
    if not isinstance(contracts, dict) or market not in contracts:
        return True
    contract = contracts[market]
    if not isinstance(contract, dict):
        return False
    return not (contract.get("unavailable") or not contract.get("fields"))


def _locked_under(listing: dict, path: str) -> bool:
    from anteroom.services.seller_overrides import locked_paths

    prefix = path.rstrip(".")
    return any(locked == prefix or locked.startswith(prefix + ".") or prefix.startswith(locked + ".")
               for locked in locked_paths(listing))


def _preset_payer(shipping_preset: dict | None) -> int | None:
    if not isinstance(shipping_preset, dict):
        return None
    markets = shipping_preset.get("marketplaces")
    mercari = markets.get("mercari") if isinstance(markets, dict) else None
    if not isinstance(mercari, dict):
        return None
    from anteroom.services.mercari_shipping_label import shipping_payer_id

    return shipping_payer_id(mercari.get("shippingPayerId"))


def mercari_shipping_payer(listing: dict, shipping_preset: dict | None = None) -> int | None:
    """The payer a generated Mercari draft sends: buyer pays (1) unless the seller opted into seller pays (2)."""
    block = listing.get("mercari_specifics")
    if not isinstance(block, dict):
        return None
    from anteroom.services.seller_overrides import is_locked

    from anteroom.services.mercari_shipping_label import shipping_payer_id

    if is_locked(listing, MERCARI_PAYER):
        return shipping_payer_id(block.get("shippingPayerId")) or 1
    preset = _preset_payer(shipping_preset)
    if preset is not None:
        return preset
    if str(block.get("shippingMethod") or "").strip().upper() == "SOYO":
        return 2
    return 1


def smart_sell_for_price(price: Any, *, shipping_discount_cents: int = 0) -> dict[str, Any]:
    """Poshmark Smart Sell from the list-this pricing formula at ``price``.

    Lowest Price is the formula's Minimum (price - $4) in whole dollars. It
    stays off when that minimum does not cover Poshmark's fee and the seller's
    chosen shipping discount, as the skill rule and Poshmark preflight require.
    """
    from anteroom.services.chrome_listing import poshmark_lowest_smart_floor
    from anteroom.services.vendoo_marketplace_fields import offer_floors

    floors = offer_floors(price)
    if floors is None or int(floors[1]) < poshmark_lowest_smart_floor(shipping_discount_cents):
        return {"enabled": False}
    return {"enabled": True, "minimumPrice": int(floors[1])}


def apply_mercari_defaults(
    listing: dict, *, shipping_preset: dict | None = None, preserve_shipping_payer: bool = False,
) -> bool:
    block = listing.get("mercari_specifics")
    if not isinstance(block, dict) or not _form_known(listing, "mercari"):
        return False
    changed = False
    from anteroom.services.mercari_shipping_label import reconcile_shipping_label, shipping_payer_id

    if preserve_shipping_payer:
        current = block.get("shippingPayerId")
        payer = shipping_payer_id(current)
        if payer is not None and not (type(current) is int and current == payer):
            block["shippingPayerId"] = payer
            changed = True
    else:
        payer = mercari_shipping_payer(listing, shipping_preset)
        current = block.get("shippingPayerId")
        if payer is not None and not (type(current) is int and current == payer):
            block["shippingPayerId"] = int(payer)
            changed = True
    if not _locked_under(listing, MERCARI_SMART_PRICING):
        desired: dict[str, Any] = {"enabled": False}
        if block.get("smartPricing") != desired:
            block["smartPricing"] = desired
            changed = True
    if reconcile_shipping_label(listing, create=False, force=True):
        changed = True
    return changed


def apply_generation_defaults(
    listing: dict, *, shipping_preset: dict | None = None, preserve_shipping_payer: bool = False,
) -> bool:
    """Apply seller-owned marketplace defaults to a generated listing. Returns whether it changed."""
    if not isinstance(listing, dict):
        return False
    changed = apply_mercari_defaults(
        listing, shipping_preset=shipping_preset, preserve_shipping_payer=preserve_shipping_payer,
    )
    poshmark = listing.get("poshmark_specifics")
    if (isinstance(poshmark, dict) and _form_known(listing, "poshmark")
            and not _locked_under(listing, POSHMARK_SMART_SELL)):
        from anteroom.services.chrome_listing import poshmark_shipping_discount_cents
        from anteroom.services.seller_overrides import price_for

        desired = smart_sell_for_price(
            price_for(listing, "poshmark"),
            shipping_discount_cents=poshmark_shipping_discount_cents(listing),
        )
        if poshmark.get("smartSell") != desired:
            poshmark["smartSell"] = desired
            changed = True
    return changed
