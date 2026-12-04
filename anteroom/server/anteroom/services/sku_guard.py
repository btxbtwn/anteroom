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
_MARKETS = "ebay|etsy|poshmark|mercari|depop"
_SKU = r"(?:skus?|custom\s+label(?:\s+\(sku\))?)"
_BEFORE = rf"(?:(?:the|my|its|this|a)\s+)?(?:(?P<before>{_MARKETS})(?:['’]s)?\s+|general\s+|listing\s+|item\s+)?"
_INSIDE = rf"(?:\s+(?:on|for)\s+(?P<inside>{_MARKETS}))?"
_VALUE = rf"(?P<value>\S+)(?:\s+(?:on|for)\s+(?P<after>{_MARKETS}))?(?:\s+please)?"
_VERB = r"(?:(?:please|also|can\s+you|could\s+you)\s+)*(?:set|change|update|make|add|save|put|use)\s+"
# The few ways of giving a SKU. Each must be a whole sentence.
_ASSIGNMENTS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    rf"{_VERB}{_BEFORE}{_SKU}{_INSIDE}(?:\s+from\s+\S+)?(?:\s+(?:to|as)\s+|\s*[:=]\s*){_VALUE}",
    rf"{_BEFORE}{_SKU}{_INSIDE}(?:\s+(?:is|to|should\s+be)\s+|\s*[:=]\s*){_VALUE}",
    rf"{_VERB}(?P<value>\S+)\s+as\s+{_BEFORE}{_SKU}{_INSIDE}(?:\s+please)?(?P<after>)",
))
# The business assistant works on many listings, so the sentence may name one.
_ITEM = r"(?:(?!(?:no|not|never|nothing|nobody|except|without|sure|but|anything|everything|other|than|refused)\b)[\w'’-]+\s+){0,8}?"
_ITEM_ASSIGNMENTS = (*_ASSIGNMENTS, *(re.compile(pattern, re.IGNORECASE) for pattern in (
    rf"(?:please\s+)?(?:set|change|update)\s+(?:the|my)\s+{_ITEM}{_SKU}\s+(?:to|as)\s+{_VALUE}",
    rf"(?:please\s+)?(?:set|change|update)\s+(?:the\s+)?{_SKU}\s+(?:for|on|of)\s+{_ITEM}to\s+{_VALUE}",
)))
_PLACEHOLDER = re.compile(
    r"(?:tb[dac]|n/?a|none|null|nil|undefined|unknown|blank|empty|placeholder|todo|pending|whatever|wrong)"
    r"(?:[-_#:]*[\dx]*|[-_#:].*)|(?:x{2,}|0+)(?:[-_]?(?:x+|0+))*|\d+[-_]*(?:digits?|chars?|characters?|letters?|numbers?)\b.*|.*(?:sku|your|here|example|\.\.|…|\?).*|[^a-z0-9].*",
    re.IGNORECASE)


def is_sku_key(key: object) -> bool:
    if not isinstance(key, str):
        return False
    folded = re.sub(r"[^a-z]", "", key.casefold())
    return folded.endswith("sku") or folded in {"customlabel", "skunumber"}


def _blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _given_skus(message: str, assignments: tuple[re.Pattern[str], ...] = _ASSIGNMENTS) -> set[tuple[str, str]]:
    """Each (marketplace, SKU) the message gives; "" is the general SKU.

    Every sentence must give a SKU. Anything else in the message could be a
    refusal, a quote or an example, and no word list catches all of those.
    """
    if len(message) > 500 or "\n\n\n" in message:
        return set()
    given = []
    clauses = re.split(r"(?<=[?!])\s+|[\n;]+|\.(?:\s+|$)|,?\s+and\s+", message.strip())
    for clause in (clause.strip() for clause in clauses):
        if not clause or re.fullmatch(r"(?:please|thanks|thank you)[.!]*", clause, re.IGNORECASE):
            continue
        text = clause.rstrip("?!")
        if clause != text and clause.endswith("?") and not re.match(r"(?:please|can|could)\b", clause, re.IGNORECASE):
            return set()
        match = next(filter(None, (pattern.fullmatch(text) for pattern in assignments)), None)
        if match is None:
            return set()
        value = match["value"]
        quoted = len(value) > 2 and value[0] in "\"'“‘`" and value[-1] in "\"'”’`"
        value = value[1:-1] if quoted else value
        # One word with a digit; a word without one must be quoted capitals ('RED').
        if not (any(map(str.isdigit, value)) or (quoted and value.isupper())) or "," in value or _PLACEHOLDER.fullmatch(value):
            return set()
        groups = match.groupdict()
        given.append(((groups.get("before") or groups.get("inside") or groups.get("after") or "").casefold(), value))
    return set(given)


def seller_typed_sku(user_message: str):
    """Whether the seller's own message gives this exact SKU to this place.

    "Set the SKU to A1" allows ``A1`` as the general SKU only; "Set the Depop
    SKU to A1" allows it on Depop only. Anything looser is the model's guess.
    """
    from anteroom.services.fill_log import is_missing_fields_request

    given = set() if is_missing_fields_request(user_message or "") else _given_skus(user_message or "")
    # Two different values for one place leave it unclear which the seller means.
    places = [market for market, _value in given]

    def allowed(value: object, market: str = "") -> bool:
        return isinstance(value, str) and places.count(market) == 1 and (market, value.strip()) in given

    return allowed


def typed_verbatim(value: str, message: str) -> bool:
    """Whether the seller gives this exact SKU, for a change they then review and apply."""
    return any(value == given for _market, given in _given_skus(message, _ITEM_ASSIGNMENTS))


def _never(value: object, market: str = "") -> bool:
    return False


def _row_identity(row: object) -> object:
    """What a marketplace row is, not where it sits, so reordering rows cannot
    move SKUs between them: an eBay variation's values, a Poshmark size, an
    Etsy product's property values, or an id."""
    if not isinstance(row, dict):
        return "other", json.dumps(row, sort_keys=True, default=str)
    if "values" in row:
        return "values", json.dumps(row["values"], sort_keys=True, default=str)
    if "sizeId" in row:
        return "size", str(row.get("sizeSetId") or ""), str(row["sizeId"])
    if "property_values" in row:
        return "properties", json.dumps(row["property_values"], sort_keys=True, default=str)
    if "id" in row:
        return "id", str(row["id"])
    plain = {key: value for key, value in row.items() if not is_sku_key(key) and key not in {"quantity", "price"}}
    return "other", json.dumps(plain, sort_keys=True, default=str)


def _holds_sku(saved: object) -> bool:
    if isinstance(saved, dict):
        return any((is_sku_key(key) and not _blank(value)) or _holds_sku(value) for key, value in saved.items())
    return isinstance(saved, list) and any(_holds_sku(row) for row in saved)


def _holds_sku_rows(value: object) -> bool:
    if isinstance(value, dict):
        return any(_holds_sku_rows(child) for child in value.values())
    return isinstance(value, list) and _holds_sku(value)


def _block_skus(saved: dict, *, market: str = "", kept: list[str] | None = None) -> dict:
    """What a dropped block keeps: its SKUs, and any nested block or rows holding one."""
    restored = {key: copy.deepcopy(value) for key, value in saved.items() if is_sku_key(key) or _holds_sku(value)}
    if market and kept is not None:
        for key, value in restored.items():
            if not is_sku_key(key) and _holds_sku_rows(value):
                _note_kept(kept, market, key)
    return restored


_MARKET_NAMES = {"ebay": "eBay", "etsy": "Etsy", "poshmark": "Poshmark", "mercari": "Mercari", "depop": "Depop"}


def _note_kept(kept: list[str] | None, market: str, key: object) -> None:
    if kept is not None:
        kept.append(f"{_MARKET_NAMES.get(market, market)} {str(key).replace('_', ' ')}".strip())


class _RowsChanged(Exception):
    """Rows holding saved SKUs were deleted or renamed, so it is unclear whose SKU is whose."""


def _settle(candidate: object, trusted: object, allowed, market: str = "", *, row: bool = False, whole: bool = False,
            kept: list[str] | None = None) -> object:
    """``candidate`` with every SKU inside it put back to ``trusted``'s.

    ``whole`` marks the listing and each marketplace block. When rows with saved
    SKUs were deleted or renamed, the saved field at that level stays as it was,
    so eBay's variation choices and rows stay in step, and its name goes into
    ``kept``.
    """
    if isinstance(candidate, dict):
        saved = trusted if isinstance(trusted, dict) else {}
        out = {}
        for key, value in candidate.items():
            if is_sku_key(key):
                if whole and allowed(value, market):
                    out[key] = value
                elif key in saved:
                    out[key] = copy.deepcopy(saved[key])
                elif row and _blank(value):
                    # A form's row carries a blank SKU; a blank elsewhere would
                    # hide the general SKU on that marketplace.
                    out[key] = value
            elif isinstance(value, (dict, list)):
                block = not market and str(key).endswith("_specifics")
                inner = key.removesuffix("_specifics") if block else market
                try:
                    out[key] = _settle(value, saved.get(key, _MISSING), allowed, inner, whole=block, kept=kept)
                except _RowsChanged:
                    if not whole:
                        raise
                    out[key] = copy.deepcopy(saved[key])
                    _note_kept(kept, market, key)
            else:
                out[key] = value
        for key, previous in saved.items():
            restored_market = (key.removesuffix("_specifics")
                               if whole and not market and str(key).endswith("_specifics") else "")
            if is_sku_key(key):
                out.setdefault(key, copy.deepcopy(previous))
            elif isinstance(previous, list) and not isinstance(out.get(key), list) and _holds_sku(previous):
                if not whole:
                    raise _RowsChanged
                out[key] = copy.deepcopy(previous)
                _note_kept(kept, market, key)
            elif not out.get(key) and _holds_sku(previous):
                if not market and isinstance(previous, dict):
                    out[key] = _block_skus(previous, market=restored_market, kept=kept)
                else:
                    out[key] = copy.deepcopy(previous)
                    if kept is not None and _holds_sku_rows(previous):
                        _note_kept(kept, market, key)
            elif isinstance(previous, dict) and not isinstance(out.get(key), dict):
                skus = _block_skus(previous, market=restored_market, kept=kept)
                if skus:
                    out[key] = skus
        return out
    if isinstance(candidate, list):
        saved_rows = trusted if isinstance(trusted, list) else []
        matches = []
        left = list(saved_rows)
        for item in candidate:
            # Rows that look alike pair up in order; an extra copy gets no SKU.
            identity = _row_identity(item)
            found = next((i for i, saved_row in enumerate(left) if _row_identity(saved_row) == identity), None)
            matches.append(_MISSING if found is None else left.pop(found))
        if len(candidate) == len(saved_rows) == 1 and left and isinstance(candidate[0], dict):
            matches = [left.pop()]  # The only row, changed: its SKU has nowhere else to go.
        if _holds_sku(left):
            raise _RowsChanged
        settled = [_settle(item, match, allowed, market, row=True, kept=kept) for item, match in zip(candidate, matches, strict=True)]
        return settled
    return candidate


def keep_trusted_skus(candidate: dict, trusted: dict | None, *, allowed=_never,
                      kept: list[str] | None = None) -> dict:
    """Return ``candidate`` with every SKU equal to ``trusted`` (the saved listing).

    ``allowed`` names the values the seller typed (see :func:`seller_typed_sku`);
    a candidate SKU equal to one of them may stand. Private keys such as
    ``_native_field_evidence`` are bookkeeping keyed by path, not listing
    fields, and pass through unchanged. When rows holding saved SKUs were
    deleted or renamed, the field holding them stays as saved and its name
    (``"eBay variations"``) is added to ``kept``.
    """
    def public(listing: dict) -> dict:
        return {key: value for key, value in listing.items() if not str(key).startswith("_")}

    settled = _settle(public(candidate), public(trusted if isinstance(trusted, dict) else {}), allowed, whole=True, kept=kept)
    assert isinstance(settled, dict)
    return {**settled, **{key: value for key, value in candidate.items() if str(key).startswith("_")}}
