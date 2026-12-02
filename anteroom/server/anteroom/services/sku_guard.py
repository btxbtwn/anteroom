"""Keep every SKU on an AI-written listing equal to the one already saved.

A SKU is inventory data the seller types or an import brings in. A model can
never infer one, so generation, gap filling and the chat assistant may not add,
replace or clear one: the general ``sku``, a marketplace block's SKU
(``depop_specifics.sku``, ``poshmark_specifics.poshmarkSku``) or a row's SKU
inside a marketplace block (Poshmark size rows, eBay variations).

The one exception is a chat message in which the seller types the SKU itself:
the model may copy that exact text into a SKU field. Naming "SKU" without the
value never authorizes one.

Direct edits (the editor, Item Details, bulk edit, MCP ``edit_listing``) do not
come through here, so a seller can still set or clear any SKU.
"""

from __future__ import annotations

import copy
import json
import re

_MISSING = object()
_MARKET = r"(?P<{0}>ebay|etsy|poshmark|mercari|depop)"
_SKU = r"\b(?i:skus?|custom\s+label)\b"
_NEGATED = re.compile(r"\b(?:do\s+not|don['’]?t|never|not)\b", re.IGNORECASE)


def is_sku_key(key: object) -> bool:
    return isinstance(key, str) and key.casefold().endswith("sku")


def _blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def seller_typed_sku(user_message: str):
    """Whether the seller's own message assigns this exact SKU to this place.

    "Set the SKU to A1" allows ``A1`` as the general SKU only; "Set the Depop
    SKU to A1" allows it on Depop only. Anything looser is the model's guess.
    """
    from anteroom.services.fill_log import is_missing_fields_request

    message = "" if is_missing_fields_request(user_message or "") else user_message or ""

    def allowed(value: object, market: str = "") -> bool:
        if not isinstance(value, str) or not value.strip():
            return False
        literal = r"[\"'“‘`]?" + re.escape(value.strip()) + r"(?![\w-]|[./#]\w)[\"'”’`]?"
        # A bare "SKU A1" needs a digit, or any next word would read as a SKU.
        joiner = r"(?:(?i:to|is|as|should\s+be)\s+|[:=]\s*)"
        if any(char.isdigit() for char in value):
            joiner += "?"
        before = rf"(?:\b(?i:{_MARKET.format('before')})(?:['’]s)?\s+)?"
        after = rf"(?:\s+(?i:on|for)\s+(?i:{_MARKET.format('after')})\b)?"
        inside = rf"(?:\s+(?i:on|for)\s+(?i:{_MARKET.format('inside')})\b)?"
        patterns = (
            rf"{before}{_SKU}{inside}\s*(?:(?i:from)\s+\S+\s+)?{joiner}{literal}{after}",
            rf"(?<![\w./#-]){literal}\s+(?i:as|for)\s+(?:(?i:the|its|my)\s+)?{before}{_SKU}{inside}{after}",
        )
        for pattern in patterns:
            for match in re.finditer(pattern, message):
                sentence = re.split(r"[\n!?;]|\.\s", message[:match.start()])[-1]
                named = match["before"] or match["inside"] or match["after"] or ""
                if named.casefold() == market and not _NEGATED.search(sentence):
                    return True
        return False

    return allowed


def _never(value: object, market: str = "") -> bool:
    return False


def _row_identity(row: object) -> object:
    """What a marketplace row is, not where it sits, so reordering rows cannot
    move SKUs between them: an eBay variation's values, a Poshmark size, an
    Etsy product's property values, or an id."""
    if not isinstance(row, dict):
        return _MISSING
    if "values" in row:
        return "values", json.dumps(row["values"], sort_keys=True, default=str)
    if "sizeId" in row:
        return "size", str(row.get("sizeSetId") or ""), str(row["sizeId"])
    if "property_values" in row:
        return "properties", json.dumps(row["property_values"], sort_keys=True, default=str)
    if "id" in row:
        return "id", str(row["id"])
    return _MISSING


def _holds_sku(saved: object) -> bool:
    if isinstance(saved, dict):
        return any((is_sku_key(key) and not _blank(value)) or _holds_sku(value) for key, value in saved.items())
    return isinstance(saved, list) and any(_holds_sku(row) for row in saved)


def _block_skus(saved: dict) -> dict:
    """What a dropped block keeps: its SKUs, and any nested block or rows holding one."""
    return {key: copy.deepcopy(value) for key, value in saved.items() if is_sku_key(key) or _holds_sku(value)}


def _settle(candidate: object, trusted: object, allowed, market: str = "", *, row: bool = False) -> object:
    """``candidate`` with every SKU inside it put back to ``trusted``'s."""
    if isinstance(candidate, dict):
        saved = trusted if isinstance(trusted, dict) else {}
        out = {}
        for key, value in candidate.items():
            if is_sku_key(key):
                if allowed(value, market):
                    out[key] = value
                elif key in saved:
                    out[key] = copy.deepcopy(saved[key])
                elif row and _blank(value):
                    # A form's row carries a blank SKU; a blank elsewhere would
                    # hide the general SKU on that marketplace.
                    out[key] = value
            elif isinstance(value, (dict, list)):
                inner = key.removesuffix("_specifics") if not market and str(key).endswith("_specifics") else market
                out[key] = _settle(value, saved.get(key, _MISSING), allowed, inner)
            else:
                out[key] = value
        for key, previous in saved.items():
            if is_sku_key(key):
                out.setdefault(key, copy.deepcopy(previous))
            elif not out.get(key) and _holds_sku(previous):
                out[key] = _block_skus(previous) if not market and isinstance(previous, dict) else copy.deepcopy(previous)
            elif isinstance(previous, dict) and not isinstance(out.get(key), dict):
                kept = _block_skus(previous)
                if kept:
                    out[key] = kept
        return out
    if isinstance(candidate, list):
        saved_rows = trusted if isinstance(trusted, list) else []
        by_identity = {}
        for saved_row in saved_rows:
            identity = _row_identity(saved_row)
            if identity is not _MISSING:
                by_identity.setdefault(identity, saved_row)
        settled = []
        for index, item in enumerate(candidate):
            identity = _row_identity(item)
            if identity is not _MISSING:
                match = by_identity.get(identity, _MISSING)
            else:
                match = saved_rows[index] if index < len(saved_rows) else _MISSING
            settled.append(_settle(item, match, allowed, market, row=True))
        return settled
    return candidate


def keep_trusted_skus(candidate: dict, trusted: dict | None, *, allowed=_never) -> dict:
    """Return ``candidate`` with every SKU equal to ``trusted`` (the saved listing).

    ``allowed`` names the values the seller typed (see :func:`seller_typed_sku`);
    a candidate SKU equal to one of them may stand. Private keys such as
    ``_native_field_evidence`` are bookkeeping keyed by path, not listing
    fields, and pass through unchanged.
    """
    def public(listing: dict) -> dict:
        return {key: value for key, value in listing.items() if not str(key).startswith("_")}

    settled = _settle(public(candidate), public(trusted if isinstance(trusted, dict) else {}), allowed)
    assert isinstance(settled, dict)
    return {**settled, **{key: value for key, value in candidate.items() if str(key).startswith("_")}}
