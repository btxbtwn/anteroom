"""Expected offer-preview refusals for reporting and 24-hour holds, never send authority.

Recognizing one never authorizes a send and never changes the listing's recorded
status. Recognized refusals stay visible in the seller's ListingPromotion
activity journal and log at INFO instead of emailing operator ERROR alerts.
The held refusals below also let an automation's regular scan wait a day before
reading the same listing again. Observed on the seller's account (2026-11-15 to
11-17): each of these answered every 15-minute round for days.

- Depop: the product read by slug answered HTTP 404 "Product not found"
  after the account read succeeded. Why the saved link no longer resolves is
  not known, so the listing is not marked as removed.
- Mercari: offerToLikerable, which is sent only the item ID, answered
  "Oops! Your offer can't be less than $1.00." Anteroom sends no price there,
  so this does not show that the listing's price is under any amount.
- Poshmark (2026-11-28 to 11-29, #2368): the post read answered
  `PostRemovedError`, Poshmark's own statement that the listing is removed,
  about every 20 minutes for 12 listings. It does not say who removed it or
  why, so the listing is never marked sold or delisted from this read. That
  read is the only one in the check that Chrome words as "the read", so the
  reply names its step without a `preview_step`.
"""
from __future__ import annotations

from datetime import timedelta

HOLD = timedelta(hours=24)

DEPOP_NOT_FOUND = "Depop could not find a listing at this item's saved Depop link."
MERCARI_REFUSED = "Mercari would not allow an offer to likers on this listing."
POSHMARK_REMOVED = "Poshmark reports this listing was removed."

# (marketplace, preview step, Chrome's error, the marketplace's own words) -> the seller-facing note.
_RECOGNIZED: dict[tuple[str, object, object, object], str] = {
    ("depop", "depop-product", "Depop refused the request (HTTP 404).", "Product not found"): DEPOP_NOT_FOUND,
    ("mercari", "mercari-eligibility", "Mercari refused the request.", "Oops! Your offer can't be less than $1.00."): MERCARI_REFUSED,
    ("poshmark", None, "Poshmark refused the read.", "PostRemovedError"): POSHMARK_REMOVED,
}
NOTES = tuple(_RECOGNIZED.values())

# Exact read-only preview guards raised by the extension/cloud runner when the
# live listing already sold, was taken off sale, or cannot receive offers.
_EXPECTED_UNAVAILABLE: frozenset[tuple[str, str, str]] = frozenset({
    ("poshmark", "offer", "This Poshmark listing has sold or is not available."),
    ("poshmark", "share", "This Poshmark listing has sold or is not available."),
    ("poshmark", "offer", "This Poshmark listing is not live."),
    ("poshmark", "share", "This Poshmark listing is not live."),
    ("depop", "offer", "This Depop listing has sold or is not on sale."),
    ("mercari", "offer", "This Mercari listing has sold or is not on sale."),
    ("mercari", "offer", "Mercari says this listing cannot get an offer to likers right now."),
})


def _direct_safe_preview_refusal(marketplace: str, operation: str, action: object, result: object) -> bool:
    return (
        operation == "marketplace.promotion_check"
        and isinstance(result, dict)
        and result.get("ok") is False
        and result.get("error_code") == "rejected"
        and result.get("safe_to_retry") is True
        and result.get("state") is None
        and not result.get("errors")
        and result.get("statusCode") is None
        and result.get("marketplace", marketplace) == marketplace
        and result.get("operation", operation) == operation
        and result.get("action", action) == action
    )


def recognized(marketplace: str, operation: str, action: object, result: object) -> str | None:
    """The note for a direct, safely refused offer preview that matches one of the observed replies exactly."""
    if action != "offer" or not _direct_safe_preview_refusal(marketplace, operation, action, result):
        return None
    assert isinstance(result, dict)
    return _RECOGNIZED.get((marketplace, result.get("preview_step"), result.get("error"), result.get("marketplace_message")))


def expected_unavailable(marketplace: str, operation: str, action: object, result: object) -> bool:
    """Whether a direct preview refusal is an expected sold/off-sale/ineligible listing guard."""
    if not isinstance(action, str) or not _direct_safe_preview_refusal(marketplace, operation, action, result):
        return False
    assert isinstance(result, dict)
    if result.get("marketplace_message"):
        return False
    error = result.get("error")
    return isinstance(error, str) and (marketplace, action, error) in _EXPECTED_UNAVAILABLE


def expected_preview(marketplace: str, operation: str, action: object, result: object) -> bool:
    """Whether a direct preview refusal is an expected non-bug listing state (INFO, not ERROR)."""
    return (
        recognized(marketplace, operation, action, result) is not None
        or expected_unavailable(marketplace, operation, action, result)
    )


def held_note(note: object, marketplace_message: object) -> bool:
    """Whether a skipped check's journal note is one of these refusals, as the round records it."""
    if not isinstance(note, str):
        return False
    return any(note == text or (isinstance(marketplace_message, str) and note == f"{text.rstrip('.')}: {marketplace_message}")
               for text in NOTES)
