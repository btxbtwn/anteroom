"""Review and save selected local listing fields. No marketplace actions.

Category changes name a leaf the seller picked: the shared category and Depop's
from Anteroom's synced category trees, eBay's from eBay's own category search
(the same pickers the listing editor uses). A category Anteroom cannot verify
is refused before anything is reviewed.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from contextlib import nullcontext
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from anteroom.models.background_task import BackgroundTask
from anteroom.models.catalog import CategoryTreeNode
from anteroom.models.conversation import Conversation
from anteroom.models.job import ACTIVE_JOB_STATUSES, Job
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.listing_values import marketplace_dropdown_forms
from anteroom.models.schema import VALID_CONDITIONS
from anteroom.repositories.queries import ListingRepo
from anteroom.services.api_job_lock import start_gate
from anteroom.services.listing_editor import prepared_listing, save_listing_edit
from anteroom.services.price_drop import apply_price_to_listing
from anteroom.services.price_markdown import BUSY, CHANGED, listing_busy

MAX_ITEMS = 300
MAX_TAGS = 30
ListMode = Literal["keep", "add", "remove", "replace"]
MARKETPLACES = ("ebay", "etsy", "poshmark", "mercari", "depop")
_FIELD_PATH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.\-'&/()+#]*$")
_FORBIDDEN_SEGMENTS = frozenset({
    "seller_fields", "_seller_fields", "_native_forms", "price_followers", "_price_followers",
    "__proto__", "constructor", "prototype", "categoryid", "categorypath", "promotion",
})
_PACKAGE_DIMENSIONS = re.compile(r"^\d+(?:\.\d+)?\s*x\s*\d+(?:\.\d+)?\s*x\s*\d+(?:\.\d+)?$", re.I)


def _fold(text: object) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").casefold())


def _fold_path(path: str) -> str:
    return ".".join(_fold(part) for part in str(path or "").split("."))


def _validate_field_path(path: str) -> None:
    if not isinstance(path, str) or not path or len(path) > 200 or not _FIELD_PATH.fullmatch(path):
        raise ValueError("Choose a marketplace field from the listing editor.")
    segments = path.split(".")
    if segments[0] not in {f"{market}_specifics" for market in MARKETPLACES}:
        raise ValueError("Choose a marketplace field from the listing editor.")
    for segment in segments:
        if not segment or len(segment) > 120 or segment.casefold() in _FORBIDDEN_SEGMENTS:
            raise ValueError("Choose a marketplace field from the listing editor.")
    if len(segments) < 2:
        raise ValueError("Choose a marketplace field from the listing editor.")


def _validate_field_value(path: str, value) -> None:
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"Enter a valid value for {path}.")
        return
    if isinstance(value, str):
        if len(value) > 4000:
            raise ValueError(f"{path} may have at most 4000 characters.")
        return
    if isinstance(value, list):
        if len(value) > 100:
            raise ValueError(f"{path} may have at most 100 values.")
        for item in value:
            if isinstance(item, bool) or not isinstance(item, (str, int, float)):
                raise ValueError(f"Enter a value for {path} as text or a comma-separated list.")
            if isinstance(item, float) and not math.isfinite(item):
                raise ValueError(f"Enter a valid value for {path}.")
            if len(str(item)) > 200:
                raise ValueError(f"A value for {path} may have at most 200 characters.")
        return
    raise ValueError(f"Enter a value for {path} as text or a comma-separated list.")


def _validate_price_field(path: str, value) -> None:
    from anteroom.services.seller_overrides import is_price_path
    from anteroom.services.seller_overrides import price_number

    if not is_price_path(path):
        return
    if isinstance(value, bool) or value is None or value in ("", []):
        raise ValueError(f"{path} must be a price greater than zero.")
    if isinstance(value, list):
        raise ValueError(f"{path} must be a price greater than zero.")
    number = price_number(value)
    if number is None or number <= 0:
        raise ValueError(f"{path} must be a price greater than zero.")


class PriceChange(BaseModel):
    """A fixed price, or a signed percentage or dollar change applied to each item's own price."""
    model_config = ConfigDict(extra="forbid", strict=True)
    mode: Literal["set", "percent", "amount"]
    value: int

    @model_validator(mode="after")
    def valid_change(self):
        if self.mode == "set":
            if not 1 <= self.value <= 1_000_000:
                raise ValueError("Enter a whole price from 1 to 1000000.")
        elif self.mode == "percent":
            if self.value == 0 or not -99 <= self.value <= 1000:
                raise ValueError("Enter a percentage from -99 to 1000. Use a negative number to lower prices.")
        elif self.value == 0 or not -1_000_000 <= self.value <= 1_000_000:
            raise ValueError("Enter a dollar change up to 1000000, other than zero.")
        return self


def _colors() -> list[str]:
    return list(marketplace_dropdown_forms().get("vendoo", {}).get("primaryColor") or [])


class Values(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: str = Field(default="", min_length=1, max_length=200)
    description: str = Field(default="", max_length=10000)
    brand: str = Field(default="", max_length=120)
    size: str = Field(default="", min_length=1, max_length=40)
    sku: str = Field(default="", max_length=120)
    price: int = Field(default=1, ge=1, le=1000000)
    cost: float | None = Field(default=None, ge=0, le=1000000, allow_inf_nan=False)
    quantity: int = Field(default=1, ge=1, le=1000000)
    condition: str = Field(default="", min_length=1, max_length=60)
    primaryColor: str = Field(default="", min_length=1, max_length=40)  # noqa: N815 - listing key
    secondaryColor: str = Field(default="", max_length=40)  # noqa: N815 - listing key; blank clears it
    department: str = Field(default="", max_length=120)
    weight_lb: int | None = Field(default=None, ge=0, le=10000)
    weight_oz: int | None = Field(default=None, ge=0, le=10000)
    package_dimensions_in: str = Field(default="", max_length=60)
    zipCode: str = Field(default="", max_length=40)  # listing key; blank clears it

    @field_validator("title", "description", "brand", "size", "sku", "condition", "primaryColor", "secondaryColor",
                     "department", "package_dimensions_in", "zipCode", mode="before")
    @classmethod
    def trim(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("condition")
    @classmethod
    def known_condition(cls, value):
        if value not in VALID_CONDITIONS:
            raise ValueError("Choose a condition from the list.")
        return value

    @field_validator("primaryColor", "secondaryColor")
    @classmethod
    def known_color(cls, value, info):
        if value and value not in _colors():
            raise ValueError("Choose a color from the list.")
        return value

    @field_validator("package_dimensions_in")
    @classmethod
    def dimensions(cls, value):
        if value and not _PACKAGE_DIMENSIONS.fullmatch(value):
            raise ValueError("Enter package dimensions in inches like 13x10x3.")
        return value


class EbayCategory(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern=r"^[1-9]\d{0,11}$")
    path: str = Field(min_length=1, max_length=400)


class Categories(BaseModel):
    """Leaves the seller picked. Each one set replaces that category on every item."""
    model_config = ConfigDict(extra="forbid", strict=True)
    general: str | None = Field(default=None, min_length=1, max_length=200)
    ebay: EbayCategory | None = None
    depop: str | None = Field(default=None, pattern=r"^(kidswear|menswear|womenswear|everything-else)_.+$", max_length=200)
    poshmark: str | None = Field(default=None, min_length=1, max_length=200)
    mercari: str | None = Field(default=None, min_length=1, max_length=200)
    etsy: str | None = Field(default=None, min_length=1, max_length=200)


class Edits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    values: Values = Field(default_factory=Values)
    labels_mode: ListMode = "keep"
    labels: list[str] = Field(default_factory=list, max_length=30)
    tags_mode: ListMode = "keep"
    tags: list[str] = Field(default_factory=list, max_length=MAX_TAGS)
    category: Categories | None = None
    shipping_preset: str | None = Field(default=None, min_length=1, max_length=64)
    """A saved shipping preset's id: its package size, weight and marketplace shipping choices."""
    pricing_rules: bool = False
    """Put every marketplace price back on the seller's pricing rules."""
    price_change: PriceChange | None = None
    """Set, or raise or lower, each item's own price. A negative change lowers it."""
    fields: dict[str, object] = Field(default_factory=dict)
    """Marketplace-specific fields, keyed by their editor path (``ebay_specifics.color``)."""

    @field_validator("labels", "tags")
    @classmethod
    def clean_list(cls, values, info):
        cleaned = list(dict.fromkeys(value.strip() for value in values if value.strip()))
        if any(len(value) > 120 for value in cleaned):
            raise ValueError(f"{info.field_name.capitalize()} may have at most 120 characters.")
        return cleaned

    @field_validator("fields", mode="before")
    @classmethod
    def mapping(cls, value):
        if not isinstance(value, dict):
            raise ValueError("Marketplace fields must be an object of field paths and values.")
        return value

    @field_validator("fields")
    @classmethod
    def valid_fields(cls, values):
        cleaned: dict[str, object] = {}
        for path, value in values.items():
            _validate_field_path(path)
            _validate_field_value(path, value)
            _validate_price_field(path, value)
            cleaned[path] = value
        return cleaned

    @model_validator(mode="after")
    def nonempty(self):
        categories = self.category.model_dump(exclude_none=True) if self.category else {}
        if (not self.values.model_fields_set and self.labels_mode == "keep" and self.tags_mode == "keep" and not categories
                and not self.shipping_preset and not self.pricing_rules
                and self.price_change is None and not self.fields):
            raise ValueError("Choose at least one field, label, tag, category, shipping or pricing action.")
        if "price" in self.values.model_fields_set and self.price_change is not None:
            raise ValueError("Choose either a price or a price change, not both.")
        if self.labels_mode in ("add", "remove") and not self.labels:
            raise ValueError("Enter labels to add or remove.")
        if self.tags_mode in ("add", "remove") and not self.tags:
            raise ValueError("Enter tags to add or remove.")
        return self


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conversation_ids: list[str] = Field(min_length=1, max_length=MAX_ITEMS)
    edits: Edits


class ReviewedRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conversation_id: str
    expected_revision_id: str
    expected_basis: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_result: str = Field(pattern=r"^[a-f0-9]{64}$")


class ApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    edits: Edits
    rows: list[ReviewedRow] = Field(min_length=1, max_length=MAX_ITEMS)


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def basis(conv: Conversation, revision_id: str) -> str:
    return digest([revision_id, conv.notes, conv.status, conv.settled_at])


def verified_leaf(db: Session, marketplace: str, category_id: str, name: str) -> dict:
    node = db.get(CategoryTreeNode, (marketplace, category_id))
    if node is None or not node.is_leaf or node.has_children:
        raise HTTPException(400, f"Choose a {name} category from the list. Anteroom could not find that one as a final category.")
    return {"id": node.category_id, "path": node.path}


def resolve_categories(db: Session, edits: Edits) -> dict:
    """The verified leaves to write. Refuses a category the seller could not have picked."""
    chosen = edits.category
    if chosen is None:
        return {}
    resolved: dict = {}
    if chosen.general:
        resolved["general"] = verified_leaf(db, "general", chosen.general, "shared")
    for marketplace, name in (("ebay", "eBay"), ("etsy", "Etsy"), ("poshmark", "Poshmark"),
                              ("mercari", "Mercari"), ("depop", "Depop")):
        if marketplace == "ebay":
            continue
        category_id = getattr(chosen, marketplace)
        if category_id:
            resolved[marketplace] = verified_leaf(db, marketplace, category_id, name)
    if chosen.ebay:
        resolved["ebay"] = {"id": chosen.ebay.id, "path": chosen.ebay.path.strip()}
    return resolved


def _bucket(listing: dict, name: str) -> dict:
    return dict(listing[name]) if isinstance(listing.get(name), dict) else {}


def _apply_categories(updated: dict, categories: dict) -> None:
    general = categories.get("general")
    if general:
        updated["category_path"] = general["path"]
        updated["category_id"] = general["id"]
        # A resolved object or mapping for the old leaf would win over the new path.
        objects = _bucket(updated, "marketplace_category_objects")
        if objects.pop("general", None) is not None:
            updated["marketplace_category_objects"] = objects
        for name, value in (("marketplace_categories", general["path"]), ("marketplace_category_ids", general["id"])):
            bucket = _bucket(updated, name)
            if "general" in bucket:
                bucket["general"] = value
                updated[name] = bucket
    ebay = categories.get("ebay")
    if ebay:
        updated["direct_category_ids"] = {**_bucket(updated, "direct_category_ids"), "ebay": ebay["id"], "ebay_path": ebay["path"]}
    existing_direct = _bucket(updated, "direct_category_ids")
    direct = dict(existing_direct)
    changed_direct = False
    changed_markets: set[str] = set()
    for marketplace in ("etsy", "poshmark", "mercari", "depop"):
        chosen = categories.get(marketplace)
        if not chosen:
            continue
        before_id = str(existing_direct.get(marketplace) or "").strip()
        chosen_id = str(chosen["id"] or "").strip()
        if before_id != chosen_id:
            changed_markets.add(marketplace)
        direct[marketplace] = chosen["id"]
        if marketplace == "etsy":
            direct["etsy_path"] = chosen["path"]
        changed_direct = True
    if changed_direct:
        updated["direct_category_ids"] = direct
    # The fields a previous category's form offered can no longer apply.
    clear_paths = {
        "poshmark": ("subcategory", "sizeSetId", "nativeSizeId", "inventoryRows"),
        "mercari": ("nativeSizeId",),
        "etsy": ("category_specifics",),
    }
    for marketplace, keys in clear_paths.items():
        if marketplace not in changed_markets:
            continue
        block = updated.get(f"{marketplace}_specifics")
        if isinstance(block, dict):
            for key in keys:
                if key not in block:
                    continue
                if key == "inventoryRows":
                    block[key] = []
                else:
                    block.pop(key, None)
            updated[f"{marketplace}_specifics"] = block


def _split_choices(value) -> list[str]:
    if value is None or value == "":
        return []
    items = value if isinstance(value, list) else [value]
    out: list[str] = []
    for item in items:
        parts = str(item).split(",") if isinstance(item, str) else [str(item)]
        for part in parts:
            text = part.strip()
            if text and text not in out:
                out.append(text)
    return out


_MULTI_LEAVES = {
    "depop": frozenset({"style", "occasion", "material", "type", "fit", "bodyFit", "attributeBottomStyle"}),
    "ebay": frozenset({"features", "accents"}),
    "etsy": frozenset({"materials", "tags"}),
}


def _parse_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        folded = value.strip().casefold()
        if folded in {"true", "yes", "1"}:
            return True
        if folded in {"false", "no", "0"}:
            return False
    return value


def _resolve_key(container: dict, segment: str) -> str:
    want = _fold(segment)
    matches = [key for key in container if isinstance(key, str) and _fold(key) == want]
    if not matches:
        return segment
    chosen = matches[0]
    for alias in matches[1:]:
        container.pop(alias, None)
    return chosen


def _field_target(listing: dict, path: str) -> tuple[dict, str]:
    """The dict and final key a path names, matching saved key spelling case-insensitively."""
    parts = path.split(".")
    bucket = parts[0]
    current = listing.get(bucket)
    if not isinstance(current, dict):
        current = {}
        listing[bucket] = current
    for segment in parts[1:-1]:
        key = _resolve_key(current, segment)
        child = current.get(key)
        if not isinstance(child, dict):
            child = {}
            current[key] = child
        current = child
    return current, _resolve_key(current, parts[-1])


def _normalized_field_value(marketplace: str, leaf: str, value):
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    folded_leaf = _fold(leaf)
    if value is None or value == [] or (isinstance(value, str) and not value):
        return None
    if folded_leaf in {_fold(item) for item in _MULTI_LEAVES.get(marketplace, ())}:
        return _split_choices(value)
    if isinstance(value, list):
        cleaned = [str(item).strip() for item in value if str(item).strip()]
        return cleaned or None
    return value


def _set_marketplace_field(listing: dict, path: str, raw) -> None:
    bucket_name = path.split(".", 1)[0]
    marketplace = bucket_name[: -len("_specifics")] if bucket_name.endswith("_specifics") else bucket_name
    parts = path.split(".")
    leaf = parts[-1]
    # Normalize multi-value and clear rules against the exact leaf key or its alias.
    value = _normalized_field_value(marketplace, leaf, raw)
    from anteroom.services.seller_overrides import is_price_path, price_number

    if is_price_path(path) and value is not None and not isinstance(value, list):
        value = price_number(value)
    if path.casefold() == "mercari_specifics.nobrand":
        value = _parse_bool(raw)
        if value in ("", None):
            value = None
    if value is None:
        bucket = listing.get(bucket_name)
        if not isinstance(bucket, dict):
            return
        chain: list[tuple[dict, str]] = []
        current = bucket
        for segment in parts[1:-1]:
            key = _resolve_key(current, segment)
            if key not in current or not isinstance(current[key], dict):
                return
            chain.append((current, key))
            current = current[key]
        key = _resolve_key(current, leaf)
        if key not in current:
            return
        if marketplace == "depop" and _fold(leaf) in {_fold(item) for item in _MULTI_LEAVES["depop"]}:
            current[key] = []
        else:
            current.pop(key, None)
        for parent, parent_key in reversed(chain):
            if not parent[parent_key]:
                parent.pop(parent_key, None)
        if not bucket:
            listing.pop(bucket_name, None)
        return
    target, key = _field_target(listing, path)
    if path.casefold() == "mercari_specifics.brand" and isinstance(value, str) and value.strip():
        if _fold(value) not in {"nobrand", "no brand", "doesnotapply"}:
            specifics = listing.get("mercari_specifics")
            if isinstance(specifics, dict):
                specifics["noBrand"] = False
    target[key] = value


def _apply_fields(updated: dict, fields: dict[str, object]) -> None:
    for path, value in fields.items():
        _set_marketplace_field(updated, path, value)


def _changed_price(listing: dict, change: PriceChange) -> int | None:
    from anteroom.services.seller_overrides import money

    current = money(listing.get("price"))
    if current is None:
        return None
    if change.mode == "set":
        target = change.value
    else:
        if change.mode == "percent":
            raw = current * Decimal(100 + change.value) / Decimal(100)
        else:
            raw = current + Decimal(change.value)
        rounding = ROUND_FLOOR if change.value < 0 else ROUND_CEILING
        target = max(1, int(raw.to_integral_value(rounding=rounding)))
    if target > 1_000_000:
        raise ValueError("The new price would be more than 1000000.")
    return max(1, target)


def _merged(listing: dict, key: str, mode: str, values: list[str], limit: int) -> list[str]:
    saved = listing.get(key)
    current = [str(value) for value in saved] if isinstance(saved, list) else []
    if mode == "add":
        merged = list(dict.fromkeys([*current, *values]))
    elif mode == "remove":
        merged = [value for value in current if value not in values]
    else:
        merged = values
    if len(merged) > limit:
        raise ValueError(f"The resulting listing has more than {limit} {key}.")
    return merged


def resolve_extras(edits: Edits) -> dict:
    """The saved preset and active rules the edit names, refused when they are gone."""
    from anteroom.services import pricing_rules, shipping_presets

    extras: dict = {}
    if edits.shipping_preset:
        preset = shipping_presets.find_preset(edits.shipping_preset)
        if preset is None:
            raise HTTPException(400, "That shipping preset could not be found. Choose another one.")
        extras["preset"] = preset
    if edits.pricing_rules:
        rules = pricing_rules.active_rules()
        if rules is None:
            raise HTTPException(400, "Turn on pricing rules in Settings → Listings first.")
        extras["rules"] = rules
    return extras


def _copy_listing_shallow_forms(listing: dict) -> dict:
    """Deep-copy a listing dict while sharing the read-only ``_native_forms`` tree."""
    return {
        key: (value if key == "_native_forms" else copy.deepcopy(value))
        for key, value in listing.items()
    }


def edit_values(listing: dict, edits: Edits, categories: dict | None = None, extras: dict | None = None) -> dict:
    from anteroom.services import pricing_rules, shipping_presets

    updated = _copy_listing_shallow_forms(listing)
    for field, value in edits.values.model_dump(exclude_unset=True).items():
        if field == "price":
            updated = apply_price_to_listing(updated, value)
        else:
            updated[field] = value
    if edits.price_change is not None:
        target = _changed_price(listing, edits.price_change)
        if target is None:
            raise ValueError("This listing has no price to change. Set a price first.")
        from anteroom.services.seller_overrides import money

        current = money(listing.get("price"))
        unchanged = current is not None and current == int(current) and int(current) == target
        if not unchanged:
            updated = apply_price_to_listing(updated, target)
    extras = extras if extras is not None else resolve_extras(edits)
    if extras.get("preset"):
        updated, _paths = shipping_presets.applied_listing(updated, extras["preset"])
    if extras.get("rules"):
        updated, _markets = pricing_rules.apply_rules_to_listing(updated, extras["rules"])
    _apply_categories(updated, categories or {})
    if edits.fields:
        _apply_fields(updated, edits.fields)
    if edits.labels_mode != "keep":
        updated["labels"] = _merged(listing, "labels", edits.labels_mode, edits.labels, 30)
    if edits.tags_mode != "keep":
        updated["tags"] = _merged(listing, "tags", edits.tags_mode, edits.tags, MAX_TAGS)
    return updated


def edited(
    listing: dict, edits: Edits, categories: dict | None = None, extras: dict | None = None,
    *, db: Session | None = None,
) -> dict:
    from anteroom.services.agent_categories import map_general_category
    from anteroom.services.poshmark_form import follow_general_quantity

    updated = edit_values(listing, edits, categories, extras)
    if updated == listing:
        return updated
    if not isinstance(listing.get("_native_forms"), dict):
        # A hosted or older draft may have no captured native forms. Keep its
        # saved marketplace blocks from being reconciled just because a bulk
        # edit changed an unrelated General field.
        markets = {
            name: {}
            for name in ("ebay", "etsy", "poshmark", "mercari", "depop")
            if isinstance(listing.get(f"{name}_specifics"), dict)
        }
        if markets:
            previous = {**listing, "_native_forms": markets}
            submitted = {
                **updated,
                "_native_forms": {
                    name: copy.deepcopy(updated.get(f"{name}_specifics") or {}) for name in markets
                },
            }
            result = prepared_listing(previous, submitted)
            result.pop("_native_forms", None)
        else:
            result = prepared_listing(listing, updated)
    else:
        result = prepared_listing(listing, updated)
    if db is not None:
        map_general_category(db, listing, result)
    return follow_general_quantity(listing, result)


def _read(db: Session, conv_id: str):
    conv = db.get(Conversation, conv_id, populate_existing=True)
    if conv is None:
        raise ValueError("It is no longer in Anteroom")
    from anteroom.services.native_marketplaces import running_marketplace

    if listing_busy(conv_id, db) or running_marketplace(db, conv_id):
        raise ValueError(BUSY)
    listing = ListingRepo(db).get_current(conv_id)
    revision = ListingRepo(db).get_revision(listing.current_revision_id) if listing else None
    if revision is None or not isinstance(revision.listing_json, dict):
        raise ValueError("It has no saved listing fields yet")
    return conv, revision


def _changes(before: dict, after: dict) -> list[dict]:
    from anteroom.services.seller_overrides import PRICE_FOLLOWERS

    return [{"field": field, "old": before.get(field), "new": after.get(field)}
            for field in sorted(before.keys() | after.keys()) if field != PRICE_FOLLOWERS and before.get(field) != after.get(field)]


_MARKET_NAMES = {"ebay": "eBay", "etsy": "Etsy", "poshmark": "Poshmark", "mercari": "Mercari", "depop": "Depop"}
_CORE_SPECIFIC_FIELDS = frozenset(_fold(name) for name in (
    "brand", "condition", "conditionDescription", "size", "sizeType", "department", "price", "title",
    "description", "quantity", "quantityAvailable", "shippingLabel", "shippingMethod", "shippingPayerId",
    "deliveryMethod", "payer", "category", "categoryPath", "categoryId", "originalPrice", "shippingPrice",
    "shipsFrom", "whoMade", "who_made", "whatIsIt", "what_is", "whenMade", "when_made", "listingFormat",
    "listingDuration", "subtitle", "bestOffer", "schedule", "measurements", "attributes", "productType",
    "parcelSize", "boost", "worldwideShipping", "shipFrom", "source", "age", "style", "material",
    "occasion", "color", "primaryColor", "secondaryColor", "noBrand", "multiItem", "sizeSystem",
    "sizeSetId", "nativeSizeId", "inventoryRows", "sizeGrouping", "secondaryCategoryId",
    "secondaryCategoryPath", "primaryStoreCategory", "secondaryStoreCategory", "customAspectName",
    "customAspectValue", "lotSize", "privateListing", "irregularPackage", "charityId", "donationPercent",
    "listingType", "renewalOption", "category_specifics",
))


def _humanize_field(key: str) -> str:
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(key or ""))
    text = text.replace("_", " ").strip()
    return text[:1].upper() + text[1:] if text else "this field"


def _option_allowed(value: str, allowed: list[str]) -> bool:
    from anteroom.models.listing_values import canonical_option

    text = str(value or "").strip()
    if not text:
        return True
    folded = _fold(text)
    if any(_fold(option) == folded for option in allowed):
        return True
    return canonical_option(text, allowed) is not None


def _live_schema_rows(db: Session, market: str, category_id: str) -> list[dict[str, Any]]:
    if not category_id or market not in {"ebay", "etsy"}:
        return []
    try:
        from anteroom.services.category_fields import load_rows
        if market == "etsy":
            from anteroom.services.marketplace_schemas import ETSY_PROPERTIES

            return load_rows(ETSY_PROPERTIES, category_id, db=db) or []
        from anteroom.services.marketplace_schemas import EBAY_ASPECTS, ebay_schema_cache_key

        return load_rows(ebay_schema_cache_key(EBAY_ASPECTS), category_id, db=db) or []
    except Exception:  # no cached live schema means no extra restriction
        return []


def _spec_options(spec: Any) -> list[str]:
    from anteroom.services.form_schema import labels_for_spec

    labels = labels_for_spec(spec, None)
    if not labels:
        labels = list((spec.options or {}).values())
    return [str(label) for label in labels if str(label).strip()]


def _field_sort_key(rows: dict[str, Any]) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for spec in rows.values():
        found[_fold(spec.key)] = spec
        found.setdefault(_fold(spec.display), spec)
    return found


def _field_issues(db: Session, before: dict, after: dict, edits: Edits) -> list[dict[str, str]]:
    """Per-item reasons a reviewed edit does not apply, keyed to the field the seller chose."""
    from anteroom.services.category_fields import listing_category_ids, load_fields
    from anteroom.services.direct_categories import direct_category_id
    from anteroom.services.form_schema import field_applies
    from anteroom.services.seller_overrides import get_path
    from anteroom.services.validation import validate_listing

    issues: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(field: str, message: str) -> None:
        key = (field, message)
        if key not in seen:
            seen.add(key)
            issues.append({"field": field, "message": message})

    changed_paths: list[str] = [*edits.values.model_fields_set]
    if edits.price_change is not None:
        changed_paths.append("price")
    changed_paths.extend(edits.fields.keys())

    from anteroom.models.listing_values import marketplace_dropdown_forms

    static_forms = marketplace_dropdown_forms()

    def changed_value_clear(path: str, field: str) -> bool:
        if field in edits.fields:
            raw = edits.fields[field]
            value = get_path(after, path)
            return raw is None or raw == "" or raw == [] or value in (None, "", [])
        dumped = edits.values.model_dump(exclude_unset=True)
        if path in dumped:
            value = dumped[path]
            return value is None or value == ""
        return False

    for path in edits.fields:
        parts = path.split(".")
        market = parts[0][: -len("_specifics")]
        leaf_path = parts[1:]
        if market == "etsy" and len(leaf_path) >= 2 and _fold(leaf_path[0]) == "categoryspecifics":
            property_key = leaf_path[1]
            try:
                category_id = str(direct_category_id(after, "etsy") or listing_category_ids(after).get("etsy")
                                  or direct_category_id(before, "etsy") or "")
            except Exception:  # unresolved category keeps the saved property editable
                category_id = ""
            live_rows = _live_schema_rows(db, "etsy", category_id)
            if live_rows:
                prop = next((row for row in live_rows
                             if isinstance(row, dict)
                             and _fold(property_key) in {_fold(row.get("name")), _fold(row.get("id"))}), None)
                if prop is None:
                    add(path, f"This item's Etsy category does not have a {_humanize_field(property_key)} property.")
                    continue
                label = str(prop.get("name") or property_key)
                if not field_applies(label, after):
                    add(path, f"{_humanize_field(label)} is not offered for this item's department or condition.")
                    continue
                nested = after.get("etsy_specifics", {}).get("category_specifics") if isinstance(after.get("etsy_specifics"), dict) else None
                value = None
                if isinstance(nested, dict):
                    found_key = next((key for key in nested if _fold(key) == _fold(property_key)), None)
                    if found_key is not None:
                        value = nested.get(found_key)
                if value is not None and value != "":
                    values = value if isinstance(value, list) else [value]
                    allowed = [str(choice.get(name) or "").strip() for choice in prop.get("values") or []
                               if isinstance(choice, dict) for name in ("label", "id") if str(choice.get(name) or "").strip()]
                    if allowed and any(not _option_allowed(str(item), allowed) for item in values if str(item).strip()):
                        add(path, f"Choose an Etsy {_humanize_field(label)} value from the list.")
            continue
        if len(leaf_path) != 1:
            continue
        key = leaf_path[0]
        key_fold = _fold(key)
        try:
            category_id = str(listing_category_ids(after).get(market)
                              or direct_category_id(after, market) or listing_category_ids(before).get(market)
                              or direct_category_id(before, market) or "")
        except Exception:  # unresolved category keeps the saved field editable
            category_id = ""
        specs: dict[str, Any] = {}
        if category_id:
            try:
                specs = load_fields(market, category_id, db=db) or {}
            except Exception:  # no cached schema: allow the field
                specs = {}
        live_rows = _live_schema_rows(db, market, category_id)
        static = static_forms.get(market, {})
        by_fold = _field_sort_key(specs)
        spec = by_fold.get(key_fold)
        live_row = next(
            (row for row in live_rows
             if isinstance(row, dict) and key_fold in {_fold(row.get("id")), _fold(row.get("name"))}),
            None,
        )
        static_key = next((name for name in static if _fold(name) == key_fold), None)
        saved_block = before.get(f"{market}_specifics")
        saved = isinstance(saved_block, dict) and any(_fold(name) == key_fold for name in saved_block)
        has_schema = bool(specs or live_rows)
        if has_schema and not (spec or live_row or static_key or saved or key_fold in _CORE_SPECIFIC_FIELDS):
            add(path, f"This item's {_MARKET_NAMES[market]} category does not have a {_humanize_field(key)} field.")
            continue
        label = str(
            getattr(spec, "display", None)
            or (live_row or {}).get("name")
            or key
        )
        if (spec or live_row) and not field_applies(label, after):
            add(path, f"{_humanize_field(label)} is not offered for this item's department or condition.")
            continue
        current_value = get_path(after, path)
        if current_value is None:
            # The saved key may differ in spelling from the editor path.
            block = after.get(f"{market}_specifics")
            if isinstance(block, dict):
                for name, value in block.items():
                    if _fold(name) == key_fold:
                        current_value = value
                        break
        if current_value is None or current_value == "":
            continue
        values = current_value if isinstance(current_value, list) else [current_value]
        allowed: list[str] = []
        if spec is not None:
            allowed = _spec_options(spec)
            if spec.scales:
                allowed = list(dict.fromkeys([*allowed, *[
                    str(option) for scale in spec.scales.values()
                    for option in (scale.get("options") or {}).values()
                ]]))
        elif live_row is not None:
            allowed = []
            for choice in live_row.get("values") or []:
                if isinstance(choice, dict):
                    for field_name in ("label", "id"):
                        text = str(choice.get(field_name) or "").strip()
                        if text:
                            allowed.append(text)
        if allowed and any(not _option_allowed(str(item), allowed) for item in values if str(item).strip()):
            add(path, f"Choose a {_MARKET_NAMES[market]} {_humanize_field(label)} value from the list.")

    if changed_paths:
        try:
            # _native_forms is read-only inside validate_listing; avoid deep-copying 16-200 KB form blobs per item.
            validation_copy = {
                k: (v if k == "_native_forms" else copy.deepcopy(v))
                for k, v in after.items()
            }
            validation = validate_listing(validation_copy, 0, require_photos=False)
        except Exception:  # field checks already ran; validation is extra detail
            validation = None
        if validation is not None:
            changed_folds = [(_fold_path(path), path) for path in changed_paths]
            for error in validation.errors:
                field = str(error.get("field") or "")
                message = str(error.get("message") or "").strip()
                if not field or not message:
                    continue
                folded = _fold_path(field)
                related = [
                    original for candidate, original in changed_folds
                    if folded == candidate or folded.startswith(candidate + ".") or candidate.startswith(folded + ".")
                ]
                if not related or all(changed_value_clear(original, original) for original in related):
                    continue
                add(field, message)
    return issues


def preview(db: Session, body: PreviewRequest) -> dict:
    """Preview bulk edits across up to 300 items with batch-preloaded DB state."""
    from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
    from anteroom.services import activity
    from anteroom.services.background_tasks import ACTIVE as ACTIVE_TASK_STATUSES
    from anteroom.services.native_marketplaces import _running as _marketplace_running
    from anteroom.services.price_markdown import listing_busy as _default_listing_busy
    from anteroom.services.streaming import active_generation

    use_custom_busy = listing_busy is not _default_listing_busy

    categories = resolve_categories(db, body.edits)
    extras = resolve_extras(body.edits)
    unique_ids = list(dict.fromkeys(body.conversation_ids))
    if not unique_ids:
        return {"rows": []}

    convs = {
        conv.id: conv
        for conv in db.query(Conversation).filter(Conversation.id.in_(unique_ids)).populate_existing().all()
    }
    present_ids = list(convs)
    active_tasks: set[str] = set()
    active_jobs: set[str] = set()
    records_by_conv: dict[str, dict] = {}
    revisions_by_conv: dict[str, ListingRevision] = {}
    if present_ids:
        active_tasks = {
            cid for cid in db.scalars(
                select(BackgroundTask.conversation_id)
                .where(BackgroundTask.conversation_id.in_(present_ids), BackgroundTask.status.in_(ACTIVE_TASK_STATUSES))
                .distinct()
            )
            if cid is not None
        }
        active_jobs = {
            cid for cid in db.scalars(
                select(Job.conversation_id)
                .where(Job.conversation_id.in_(present_ids), Job.status.in_(ACTIVE_JOB_STATUSES))
                .distinct()
            )
            if cid is not None
        }
        records_by_conv = MarketplaceListingRepo(db).for_conversations(present_ids)
        for conv_id, rev in db.execute(
            select(Listing.conversation_id, ListingRevision)
            .join(ListingRevision, ListingRevision.id == Listing.current_revision_id)
            .where(Listing.conversation_id.in_(present_ids))
        ):
            revisions_by_conv[conv_id] = rev

    rows = []
    for conv_id in unique_ids:
        row = {"conversation_id": conv_id, "title": "Unavailable listing", "changes": [], "issues": [], "skip_reason": None}
        try:
            conv = convs.get(conv_id)
            if conv is None:
                raise ValueError("It is no longer in Anteroom")
            is_busy = (
                bool(listing_busy(conv_id, db))
                if use_custom_busy
                else (
                    conv_id in active_tasks
                    or conv_id in active_jobs
                    or active_generation(conv_id)
                    or activity.running(conv_id)
                    or any(_marketplace_running(db, rec) for rec in records_by_conv.get(conv_id, {}).values())
                )
            )
            if is_busy:
                raise ValueError(BUSY)
            revision = revisions_by_conv.get(conv_id)
            if revision is None or not isinstance(revision.listing_json, dict):
                raise ValueError("It has no saved listing fields yet")
            row["title"] = conv.title or "Untitled"
            updated = edited(revision.listing_json, body.edits, categories, extras, db=db)
            row.update(expected_revision_id=revision.id, expected_basis=basis(conv, revision.id), expected_result=digest(updated),
                       changes=_changes(revision.listing_json, updated))
            issues = _field_issues(db, revision.listing_json, updated, body.edits)
            row["issues"] = issues
            if issues:
                row["skip_reason"] = " ".join(dict.fromkeys(issue["message"] for issue in issues))
            elif not row["changes"]:
                row["skip_reason"] = "Already has these values"
        except (ValueError, HTTPException) as exc:
            row["skip_reason"] = str(exc.detail) if isinstance(exc, HTTPException) else str(exc)
        rows.append(row)
    return {"rows": rows}


def apply(db: Session, body: ApplyRequest) -> dict:
    from anteroom.services.service_context import current
    from anteroom.services.background_tasks import require_idle

    hosted = current() is not None
    categories = resolve_categories(db, body.edits)
    extras = resolve_extras(body.edits)
    applied, skipped, seen = [], [], set()
    for reviewed in body.rows:
        conv_id = reviewed.conversation_id
        if conv_id in seen:
            continue
        seen.add(conv_id)
        try:
            # Hosted edits serialize on the owned row, rather than holding the
            # desktop browser's process-wide send gate across other accounts.
            with (nullcontext() if hosted else start_gate()):
                db.expire_all()
                if hosted:
                    require_idle(db, conv_id)
                conv, revision = _read(db, conv_id)
                if revision.id != reviewed.expected_revision_id or basis(conv, revision.id) != reviewed.expected_basis:
                    raise ValueError(CHANGED)
                updated = edited(revision.listing_json, body.edits, categories, extras, db=db)
                if digest(updated) != reviewed.expected_result:
                    raise ValueError("The proposed changes differ from the review. Review them again")
                issues = _field_issues(db, revision.listing_json, updated, body.edits)
                if issues:
                    raise ValueError(" ".join(dict.fromkeys(issue["message"] for issue in issues)))
                if updated == revision.listing_json:
                    raise ValueError("Already has these values")
                result = save_listing_edit(
                    conv_id, updated, db,
                    source="bulk_edit", expected_revision_id=revision.id, verbatim=True,
                )
            applied.append({"conversation_id": conv_id, "revision_id": result["revision_id"], "valid": result["validation"]["valid"]})
        except (ValueError, HTTPException) as exc:
            db.rollback()
            skipped.append({"conversation_id": conv_id, "reason": str(exc.detail) if isinstance(exc, HTTPException) else str(exc)})
    return {"applied": applied, "skipped": skipped}
