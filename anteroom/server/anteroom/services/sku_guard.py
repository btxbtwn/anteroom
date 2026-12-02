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
_VALUE = rf"(?P<value>.+?)(?:\s+(?:on|for)\s+(?P<after>{_MARKETS}))?(?:\s+please)?"
_VERB = r"(?:(?:please|also|can\s+you|could\s+you)\s+)*(?:set|change|update|make|add|save|put|use)\s+"
# The few ways of giving a SKU. Each must be the whole clause, so a question, a
# refusal or a remark about a SKU never matches.
_ASSIGNMENTS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    rf"{_VERB}{_BEFORE}{_SKU}{_INSIDE}(?:\s+from\s+\S+)?(?:\s+(?:to|as)\s+|\s*[:=]\s*){_VALUE}",
    rf"{_BEFORE}{_SKU}{_INSIDE}(?:\s+(?:is|to|should\s+be)\s+|\s*[:=]\s*){_VALUE}",
    rf"{_VERB}(?P<value>.+?)\s+(?:as|for)\s+{_BEFORE}{_SKU}{_INSIDE}(?:\s+please)?(?P<after>)",
))


def is_sku_key(key: object) -> bool:
    if not isinstance(key, str):
        return False
    folded = re.sub(r"[^a-z]", "", key.casefold())
    return folded.endswith("sku") or folded in {"customlabel", "skunumber"}


def _blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _given_skus(message: str) -> set[tuple[str, str]]:
    """Each (marketplace, SKU) the message gives; "" is the general SKU."""
    given = set()
    for clause in re.findall(r"(?:(?!\.(?:\s|$)|\s+and\s)[^\n;!?])+[?]?", message):
        if len(clause) > 200:
            continue
        clause = re.sub(r"^and\s+", "", clause.strip().lstrip(".").strip(), flags=re.IGNORECASE)
        asks = clause.endswith("?")
        for pattern in _ASSIGNMENTS:
            match = pattern.fullmatch(clause.rstrip("?").strip())
            if not match or (asks and not re.match(r"(?:please|can|could)\b", clause, re.IGNORECASE)):
                continue
            value = match["value"].strip().rstrip(",")
            quoted = len(value) > 2 and value[0] in "\"'“‘`" and value[-1] in "\"'”’`"
            # Unquoted, only one code-like word is a SKU: not "wrong", "5 digits" or "not A1".
            if quoted or (not re.search(r"[\s,]", value) and (value.isupper() or any(map(str.isdigit, value)))):
                market = match["before"] or match["inside"] or match["after"] or ""
                given.add((market.casefold(), value[1:-1] if quoted else value))
            break
    return given


def seller_typed_sku(user_message: str):
    """Whether the seller's own message gives this exact SKU to this place.

    "Set the SKU to A1" allows ``A1`` as the general SKU only; "Set the Depop
    SKU to A1" allows it on Depop only. Anything looser is the model's guess.
    """
    from anteroom.services.fill_log import is_missing_fields_request

    given = set() if is_missing_fields_request(user_message or "") else _given_skus(user_message or "")

    def allowed(value: object, market: str = "") -> bool:
        return isinstance(value, str) and (market, value.strip()) in given

    return allowed


def typed_verbatim(value: str, message: str) -> bool:
    """Whether a sentence about SKUs holds this whole value, for a change the seller reviews and applies."""
    token = re.compile(rf"(?<![\w./#+:-]){re.escape(value)}(?![\w/#+:-]|\.\w)")
    return bool(value) and any(
        re.search(_SKU, sentence, re.IGNORECASE) and token.search(sentence)
        and not re.search(r"\b(?:not|no|never|stop|don['’]?t)\b", sentence, re.IGNORECASE)
        for sentence in re.split(r"[\n;!?]|\.(?:\s|$)", message))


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
                by_identity.setdefault(identity, []).append(saved_row)
        kept_rows = {_row_identity(item) for item in candidate}
        settled = []
        for index, item in enumerate(candidate):
            # Rows that look alike pair up in order; an extra copy gets no SKU.
            same = by_identity.get(_row_identity(item))
            match = same.pop(0) if same else _MISSING
            if match is _MISSING and index < len(saved_rows):
                # A renamed row keeps its SKU, unless the row saved here only moved.
                in_place = _row_identity(saved_rows[index])
                if in_place is _MISSING or (
                        _row_identity(item) not in by_identity and len(candidate) == len(saved_rows) and in_place not in kept_rows):
                    match = saved_rows[index]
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
