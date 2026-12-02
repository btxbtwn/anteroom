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
_SKU_WORD = re.compile(r"\b(?:skus?|custom\s+label)\b", re.IGNORECASE)


def is_sku_key(key: object) -> bool:
    return isinstance(key, str) and key.casefold().endswith("sku")


def _blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def seller_typed_sku(user_message: str):
    """Allow a SKU value only when the seller's own message contains it verbatim."""
    from anteroom.services.fill_log import is_missing_fields_request

    message = user_message or ""
    if not _SKU_WORD.search(message) or is_missing_fields_request(message):
        return lambda value: False

    def allowed(value: object) -> bool:
        if not isinstance(value, str) or not value.strip():
            return False
        # The value follows the word SKU in the same sentence: "Set the SKU to BIN4-001".
        literal = re.escape(value.strip())
        pattern = rf"{_SKU_WORD.pattern}(?:(?!\.\s)[^\n!?;])*?(?<![\w-]){literal}(?![\w-])"
        return re.search(pattern, message, re.IGNORECASE) is not None

    return allowed


def _never(value: object) -> bool:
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


def _saved_skus(saved: dict) -> dict:
    """Only the SKUs inside ``saved``'s nested blocks, for a block the candidate dropped."""
    kept = {}
    for key, value in saved.items():
        if is_sku_key(key):
            kept[key] = copy.deepcopy(value)
        elif isinstance(value, dict):
            inner = _saved_skus(value)
            if inner:
                kept[key] = inner
    return kept


def _settle(candidate: object, trusted: object, allowed) -> object:
    """``candidate`` with every SKU inside it put back to ``trusted``'s."""
    if isinstance(candidate, dict):
        saved = trusted if isinstance(trusted, dict) else {}
        out = {}
        for key, value in candidate.items():
            if is_sku_key(key):
                previous = saved.get(key, _MISSING)
                if previous is not _MISSING and value != previous and not allowed(value):
                    out[key] = copy.deepcopy(previous)
                elif previous is _MISSING and not _blank(value) and not allowed(value):
                    continue
                else:
                    out[key] = value
            elif isinstance(value, (dict, list)):
                out[key] = _settle(value, saved.get(key, _MISSING), allowed)
            else:
                out[key] = value
        # A SKU the candidate dropped, alone or with the block that held it.
        for key, previous in saved.items():
            if is_sku_key(key):
                if key not in out:
                    out[key] = copy.deepcopy(previous)
            elif isinstance(previous, dict) and not isinstance(out.get(key), dict):
                kept = _saved_skus(previous)
                if kept:
                    out[key] = kept
        return out
    if isinstance(candidate, list):
        saved_rows = trusted if isinstance(trusted, list) else []
        by_identity = {}
        for row in saved_rows:
            identity = _row_identity(row)
            if identity is not _MISSING:
                by_identity.setdefault(identity, row)
        settled = []
        for index, row in enumerate(candidate):
            identity = _row_identity(row)
            if identity is not _MISSING:
                match = by_identity.get(identity, _MISSING)
            else:
                match = saved_rows[index] if index < len(saved_rows) else _MISSING
            settled.append(_settle(row, match, allowed))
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
