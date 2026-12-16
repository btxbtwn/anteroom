"""Whether Mercari's prepaid Shipping label is answered: one rule for every check.

List sends, in order: the listing's own label id, the label the prepared form
already resolved (``form.specifics.shipping.carrierId``, set once Chrome has
read this package's labels), or the seller's saved carrier
(``form.mercari_shipping_label``). The saved carrier is a preference, not a
label Mercari has offered for this package: Mercari offers each carrier under a
different id per weight tier, and only for the tiers that carry the package.
Readiness accepts the preference until package-specific options are available.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

PATH = "mercari_specifics.shippingClassId"
# The label List picks when the listing names none and the saved carrier is not
# offered (``mercariShippingListing`` in the extension; ``mercari_form.form``).
AUTOMATIC = "USPS Ground Advantage"


@dataclass(frozen=True)
class LabelAnswer:
    """Where the label List would send comes from, and its id or carrier name."""

    source: Literal["listing", "form", "default", "none"]
    value: str


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def label_id(value) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    text = str(value).strip()
    # Mercari's 0 means "ship on your own", never a prepaid label.
    return "" if text == "0" else text


_PAYER_CHOICES = {
    "1": 1,
    "2": 2,
    "no": 1,
    "buyer": 1,
    "buyer pays": 1,
    "yes": 2,
    "yes (recommended)": 2,
    "i'll pay": 2,
    "i pay": 2,
    "seller pays": 2,
    "you pay": 2,
}


def shipping_payer_id(value: Any) -> int | None:
    """Mercari's shipping payer as an int: buyer pays (1) or seller pays (2).

    Model output, form labels and stored settings may spell the same choice as
    an int, a numeric string or the option label. Anything else is no choice.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value in (1, 2) else None
    if isinstance(value, float):
        return int(value) if value in (1.0, 2.0) else None
    text = " ".join(str(value or "").split()).casefold()
    if text in _PAYER_CHOICES:
        return _PAYER_CHOICES[text]
    try:
        number = float(text)
    except ValueError:
        return None
    return int(number) if number in (1.0, 2.0) else None


def _weight_number(value: Any) -> float:
    if isinstance(value, bool):
        return 0.0
    try:
        number = float(str(value if value is not None else "").strip() or 0)
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) and number > 0 else 0.0


def listing_weight_ounces(snapshot: dict) -> int:
    """The packaged weight in whole ounces, in the order the Mercari form reads it."""
    specifics = _dict(snapshot.get("mercari_specifics"))
    package = _dict(specifics.get("package"))

    def present(value: Any) -> bool:
        return str(value if value is not None else "").strip() != ""

    if present(package.get("pounds")) or present(package.get("ounces")):
        total = _weight_number(package.get("pounds")) * 16 + _weight_number(package.get("ounces"))
    else:
        total = _weight_number(snapshot.get("weight_lb")) * 16 + _weight_number(snapshot.get("weight_oz"))
    return math.ceil(total) if total > 0 else 0


def expected_shipping_label(snapshot: dict) -> str | None:
    """The Mercari shipping label text this listing should carry, or None when omitted.

    A listing with a native ``shippingClassId`` gets its label from that class
    id, so no separate text is kept. Otherwise the text follows the packaged
    weight (the form's own weight fields first, then General's).
    """
    from anteroom.models.mercari_shipping import ground_advantage

    specifics = _dict(snapshot.get("mercari_specifics"))
    if label_id(specifics.get("shippingClassId")):
        return None
    return ground_advantage(listing_weight_ounces(snapshot))[1]


def reconcile_shipping_label(listing: dict, *, create: bool = False, force: bool = False) -> bool:
    """Keep Mercari's legacy shipping label text consistent with the class id and weight.

    Returns whether the listing changed. ``create`` lets the snapshot default
    create an empty Mercari block, as settings defaults have always done.
    ``force`` replaces an existing label even when the package weight is not
    answered yet, so generated drafts are identical across model outputs.
    """
    if not isinstance(listing, dict):
        return False
    if not isinstance(listing.get("mercari_specifics"), dict):
        if not create:
            return False
        listing["mercari_specifics"] = {}
    specifics = listing["mercari_specifics"]
    from anteroom.services.seller_overrides import is_locked

    if is_locked(listing, "mercari_specifics.shippingLabel"):
        return False
    expected = expected_shipping_label(listing)
    if expected is None:
        return specifics.pop("shippingLabel", None) is not None
    current = specifics.get("shippingLabel")
    current_text = str(current if current is not None else "").strip()
    if current_text == expected:
        if current != expected:
            specifics["shippingLabel"] = expected
            return True
        return False
    if not force and current_text and listing_weight_ounces(listing) <= 0:
        return False
    specifics["shippingLabel"] = expected
    return True


def needs_label(snapshot: dict) -> bool:
    """Prepaid label shipping asks for a label; shipping on your own does not."""
    specifics = _dict(snapshot.get("mercari_specifics"))
    return str(specifics.get("shippingMethod") or "MERCARI").upper() != "SOYO"


def label_answer(snapshot: dict) -> LabelAnswer:
    specifics = _dict(snapshot.get("mercari_specifics"))
    own = label_id(specifics.get(PATH.rsplit(".", 1)[-1]))
    if own:
        return LabelAnswer("listing", own)
    form = _dict(snapshot.get("form"))
    resolved = label_id(_dict(_dict(form.get("specifics")).get("shipping")).get("carrierId"))
    if resolved:
        return LabelAnswer("form", resolved)
    # Trimmed, as the extension matches it against Mercari's carrier names.
    saved = str(_dict(form.get("mercari_shipping_label")).get("label") or "").strip()
    if saved:
        return LabelAnswer("default", saved)
    return LabelAnswer("none", "")


def automatic_instead_message(label: str) -> str:
    return (f"Shipping label: Your saved label, {label}, isn't offered for this package. "
            f"List uses {AUTOMATIC} unless you choose another label.")


def unavailable_default_message(label: str) -> str:
    return f"Shipping label: Your saved label, {label}, isn't offered for this package. Choose one of Mercari's labels."


def offered_id(row: dict, label: str) -> str:
    """The id this form offers the saved carrier under, or "" when it does not offer it."""
    choices = row.get("option_values")
    if isinstance(choices, dict):
        return str(choices.get(label) or "").strip()
    return ""
