"""Bundle draft listings linked to several inventory items."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from anteroom.models.bundle import BundleComponent
from anteroom.models.conversation import Conversation, Photo, new_id as new_conversation_id
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.listing_copy import ListingCopyReceipt
from anteroom.models.marketplace_listing import LIVE_STATES, UNSETTLED_STATES, MarketplaceListing
from anteroom.models.marketplace_sale import PAID_STATUSES, MarketplaceSale
from anteroom.repositories.queries import ListingRepo
from anteroom.services import listing_copy, listing_persistence, photos
from anteroom.services.api_job_lock import start_gate
from anteroom.services.etsy_fields import etsy_eligible
from anteroom.services.photo_store import photo_store
from anteroom.services.vendoo_import import parse_notes

BUNDLE_MARKETPLACES = ("ebay", "etsy", "poshmark", "mercari", "depop")
POSHMARK_MAX_OZ = 80.0
MERCARI_MAX_OZ = 2400.0


class BundleError(ValueError):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


class BundlePreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    component_ids: list[str] = Field(min_length=2, max_length=20)


class BundleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    component_ids: list[str] = Field(min_length=2, max_length=20)
    title: str = Field(min_length=1, max_length=200)
    price: float = Field(gt=0, le=1_000_000)
    sku: str = Field(default="", max_length=120)
    quantity: int = Field(default=1, ge=1, le=1000)
    include_photos: bool = True

    @field_validator("title", "sku", mode="before")
    @classmethod
    def trimmed(cls, value):
        return value.strip() if isinstance(value, str) else value


class BundleComponentPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    conversation_id: str = Field(min_length=1, max_length=120)
    quantity: int = Field(ge=1, le=1000)
    cost_cents: int | None = Field(default=None, ge=0, le=100_000_000)


class BundleComponentsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    confirm: bool = False
    components: list[BundleComponentPatch] = Field(min_length=2, max_length=20)


class UnbundleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    confirm: bool = False


def _cost_cents(listing: dict, notes: dict) -> int | None:
    raw = listing.get("cost")
    if raw is None:
        raw = notes.get("cog")
    if raw is None:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return round(value * 100) if value >= 0 else None


def _component_quantity(listing: dict) -> int:
    value = listing.get("quantity")
    return value if type(value) is int and value > 0 else 1


def _listing_weight_oz(listing: dict) -> float | None:
    raw_oz = listing.get("weight_oz") or listing.get("weightOz")
    if isinstance(raw_oz, (int, float)) and raw_oz > 0:
        return float(raw_oz)
    lbs = listing.get("weight_lbs") or listing.get("weightLbs") or 0
    oz = listing.get("weight_ounces") or listing.get("weightOunces") or 0
    try:
        total = float(lbs) * 16.0 + float(oz)
    except (TypeError, ValueError):
        total = 0.0
    if total > 0:
        return total
    pkg = listing.get("package")
    if isinstance(pkg, dict):
        try:
            total = float(pkg.get("weight_lbs") or 0) * 16.0 + float(pkg.get("weight_oz") or 0)
        except (TypeError, ValueError):
            total = 0.0
        if total > 0:
            return total
    return None


def _normalized_department(listing: dict) -> str | None:
    raw = listing.get("department")
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip().lower()
    if "women" in text or "female" in text or "ladies" in text:
        return "women"
    if "men" in text or "male" in text:
        return "men"
    if "kid" in text or "child" in text or "youth" in text or "baby" in text or "toddler" in text:
        return "kids"
    if "home" in text or "decor" in text or "kitchen" in text:
        return "home"
    if "unisex" in text:
        return "unisex"
    return text


def _format_measurements(measurements: Any) -> str | None:
    if isinstance(measurements, str) and measurements.strip():
        return measurements.strip()
    if not isinstance(measurements, dict):
        return None
    parts = []
    for key, value in measurements.items():
        if value is None:
            continue
        text = str(value).strip()
        if not text:
            continue
        label = str(key).replace("_", " ").strip().title()
        parts.append(f"{label}: {text}")
    return ", ".join(parts) if parts else None


def evaluate_bundle_marketplace_support(
    component_listings: list[dict[str, Any]],
    bundle_listing: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Pure decision helper for which marketplaces can list this bundle combination."""
    if not component_listings:
        return {market: {"supported": True, "reason": None} for market in BUNDLE_MARKETPLACES}

    departments = {
        dept for dept in (_normalized_department(item) for item in component_listings)
        if dept is not None and dept != "unisex"
    }
    mixed_departments = len(departments) > 1
    weights = [_listing_weight_oz(item) for item in component_listings]
    total_oz = sum(w for w in weights if w is not None) if any(w is not None for w in weights) else None
    all_etsy_eligible = all(etsy_eligible(item) for item in component_listings) and (
        bundle_listing is None or etsy_eligible(bundle_listing)
    )

    support: dict[str, dict[str, Any]] = {}
    support["ebay"] = {"supported": True, "reason": None}
    support["etsy"] = (
        {"supported": True, "reason": None}
        if all_etsy_eligible
        else {
            "supported": False,
            "reason": "Etsy only allows handmade, vintage (20+ years), or craft supply bundles.",
        }
    )
    if mixed_departments:
        support["poshmark"] = {
            "supported": False,
            "reason": "Poshmark single listings require all bundled items to share one department.",
        }
        support["depop"] = {
            "supported": False,
            "reason": "Depop requires all bundled items to belong to one department.",
        }
    elif total_oz is not None and total_oz > POSHMARK_MAX_OZ:
        support["poshmark"] = {
            "supported": False,
            "reason": f"Poshmark limits single-listing bundles to 5 lb (combined weight is {total_oz / 16:.1f} lb).",
        }
        support["depop"] = {"supported": True, "reason": None}
    else:
        support["poshmark"] = {"supported": True, "reason": None}
        support["depop"] = {"supported": True, "reason": None}

    if total_oz is not None and total_oz > MERCARI_MAX_OZ:
        support["mercari"] = {
            "supported": False,
            "reason": "Mercari does not support single-listing bundles over 150 lb.",
        }
    else:
        support["mercari"] = {"supported": True, "reason": None}
    return support


def allocate_bundle_sale(
    total_proceeds_cents: int,
    components: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Allocate a bundle sale's proceeds and costs across components without rounding drift.

    When at least one component has a positive cost share, proceeds are allocated
    proportionally to cost share; otherwise proceeds are split equally. Any cent
    remainder is distributed one cent at a time to the largest fractional remainders
    (ties broken by component order) so sum(allocated_proceeds_cents) == total_proceeds_cents.
    """
    if not components:
        return []
    count = len(components)
    weights = [max(0, int(item.get("cost_cents") or 0)) for item in components]
    total_weight = sum(weights)
    if total_weight <= 0:
        weights = [1] * count
        total_weight = count

    sign = -1 if total_proceeds_cents < 0 else 1
    abs_total = abs(total_proceeds_cents)
    floors: list[int] = []
    remainders: list[tuple[int, int]] = []
    for index, weight in enumerate(weights):
        numerator = abs_total * weight
        floors.append(numerator // total_weight)
        remainders.append((numerator % total_weight, -index))

    leftover = abs_total - sum(floors)
    if leftover > 0:
        order = sorted(range(count), key=lambda idx: remainders[idx], reverse=True)
        for idx in order[:leftover]:
            floors[idx] += 1

    allocated = []
    for item, share in zip(components, floors, strict=True):
        allocated.append({
            "conversation_id": item["conversation_id"],
            "quantity": int(item.get("quantity") or 1),
            "cost_cents": item.get("cost_cents"),
            "allocated_proceeds_cents": sign * share,
        })
    return allocated


def _copy_photos(components: list[Photo], target_id: str, created: list[str]) -> list[dict]:
    if len(components) > 20:
        raise BundleError("A bundle can have at most 20 photos. Remove some photos from the items or create the bundle without photos.", 422)
    copied = []
    for image in components:
        try:
            meta = photos.process_bytes(photo_store().read(image.stored_filename), Path(image.stored_filename).name,
                                        image.mime_type, collection_id=target_id)
        except (OSError, ValueError) as exc:
            raise BundleError("A saved photo is unavailable. Restore it or create the bundle without photos.", 422) from exc
        created.append(meta["stored_filename"])
        meta["original_filename"] = image.original_filename
        copied.append(meta)
    return copied


def _current_listing_json(db: Session, conv_id: str) -> dict[str, Any] | None:
    listing = ListingRepo(db).get_current(conv_id)
    if not listing or not listing.current_revision_id:
        return None
    rev = ListingRepo(db).get_revision(listing.current_revision_id)
    return rev.listing_json if rev and isinstance(rev.listing_json, dict) else None


def is_bundle(db: Session, conv_id: str) -> bool:
    return db.query(BundleComponent.id).filter(
        BundleComponent.bundle_conversation_id == conv_id
    ).first() is not None


def is_bundle_live(db: Session, bundle_id: str) -> bool:
    if db.query(MarketplaceListing.id).filter(
        MarketplaceListing.conversation_id == bundle_id,
        MarketplaceListing.state.in_((*LIVE_STATES, *UNSETTLED_STATES)),
    ).first() is not None:
        return True
    from anteroom.services import marketplace_delist

    known = marketplace_delist.listings(db, bundle_id)
    return any(
        entry.get("listing_id") and entry.get("state") != "deleted" and not entry.get("sold_here")
        for entry in known.values()
    )


def _is_scheduled_publishing(db: Session, conv_id: str) -> bool:
    return db.query(Listing.conversation_id).filter(
        Listing.conversation_id == conv_id,
        Listing.scheduled_status == "publishing",
    ).first() is not None


def _build_bundle_description(conversations: list[tuple[Conversation, dict[str, Any]]]) -> str:
    lines: list[str] = []
    descriptions: list[str] = []
    for conv, listing in conversations:
        details = [str(value).strip() for value in (
            listing.get("brand"), listing.get("size"), listing.get("condition"),
        ) if isinstance(value, str) and value.strip()]
        lines.append(f"- {conv.title or 'Untitled'}" + (f" ({', '.join(details)})" if details else ""))
        section_parts = []
        if isinstance(listing.get("description"), str) and listing["description"].strip():
            section_parts.append(listing["description"].strip())
        formatted_meas = _format_measurements(listing.get("measurements"))
        if formatted_meas:
            section_parts.append(f"Measurements: {formatted_meas}")
        if section_parts:
            descriptions.append(f"### {conv.title or 'Untitled'}\n" + "\n".join(section_parts))
    return "\n".join([
        f"Bundle of {len(conversations)} items.", "", "Includes:", *lines, "",
        *descriptions,
    ]).strip()


def is_bundle_sold(db: Session, bundle_id: str) -> bool:
    return db.query(MarketplaceSale.id).filter(
        MarketplaceSale.conversation_id == bundle_id,
        MarketplaceSale.order_status.in_(PAID_STATUSES),
    ).first() is not None


def marketplace_support_for_bundle(
    db: Session,
    bundle_id: str,
    *,
    component_ids: list[str] | None = None,
) -> dict[str, dict[str, Any]]:
    if component_ids is None:
        rows = db.query(BundleComponent.component_conversation_id).filter(
            BundleComponent.bundle_conversation_id == bundle_id
        ).all()
        comp_ids = [row[0] for row in rows]
    else:
        comp_ids = list(component_ids)
    if not comp_ids:
        return {market: {"supported": True, "reason": None} for market in BUNDLE_MARKETPLACES}
    revs = ListingRepo(db).current_revisions_for([*comp_ids, bundle_id])
    comp_listings: list[dict[str, Any]] = []
    for comp_id in comp_ids:
        entry = revs.get(comp_id)
        if entry is not None and entry[1] is not None and isinstance(entry[1].listing_json, dict):
            comp_listings.append(entry[1].listing_json)
    bundle_entry = revs.get(bundle_id)
    bundle_listing = (
        bundle_entry[1].listing_json
        if bundle_entry is not None and bundle_entry[1] is not None and isinstance(bundle_entry[1].listing_json, dict)
        else None
    )
    return evaluate_bundle_marketplace_support(comp_listings, bundle_listing)


def bundle_view(db: Session, bundle_id: str) -> dict:
    rows = (
        db.query(BundleComponent, Conversation.title, Conversation.status)
        .outerjoin(Conversation, Conversation.id == BundleComponent.component_conversation_id)
        .filter(BundleComponent.bundle_conversation_id == bundle_id)
        .order_by(BundleComponent.created_at.asc(), BundleComponent.id.asc())
        .all()
    )
    if not rows:
        raise BundleError("Bundle not found.", 404)
    comp_ids = [row.component_conversation_id for row, _title, _status in rows]
    return {
        "conversation_id": bundle_id,
        "components": [
            {
                "conversation_id": row.component_conversation_id,
                "title": title or "Untitled",
                "status": status or "draft",
                "quantity": row.quantity,
                "cost_cents": row.cost_cents,
            }
            for row, title, status in rows
        ],
        "cost_cents": (
            sum(row.cost_cents or 0 for row, _title, _status in rows)
            if any(row.cost_cents is not None for row, _title, _status in rows) else None
        ),
        "is_live": is_bundle_live(db, bundle_id),
        "is_sold": is_bundle_sold(db, bundle_id),
        "marketplace_support": marketplace_support_for_bundle(db, bundle_id, component_ids=comp_ids),
    }


def component_bundle(db: Session, component_id: str) -> str | None:
    row = db.query(BundleComponent.bundle_conversation_id).filter(
        BundleComponent.component_conversation_id == component_id
    ).first()
    return row[0] if row else None


def bundle_block(db: Session, component_id: str) -> str | None:
    if component_bundle(db, component_id) is None:
        return None
    return "This item is part of a bundle. Unbundle it before listing or selling it separately."


def bundle_marketplace_block(db: Session, conv_id: str, marketplace: str) -> str | None:
    """Block listing/updating either a bundled component or an unsupported marketplace on a bundle."""
    if blocked := bundle_block(db, conv_id):
        return blocked
    if is_bundle(db, conv_id):
        support = marketplace_support_for_bundle(db, conv_id).get(marketplace)
        if support and not support["supported"]:
            return support["reason"] or f"{marketplace.title()} does not support this bundle combination."
    return None


def bundle_delete_block(db: Session, conv_id: str) -> str | None:
    """Block deleting a component while bundled, or deleting a live/sold bundle."""
    if component_bundle(db, conv_id) is not None:
        return "This item is part of a bundle. Unbundle it before deleting it."
    if is_bundle(db, conv_id):
        if is_bundle_live(db, conv_id):
            return "Delist this bundle on every marketplace before deleting it."
        if is_bundle_sold(db, conv_id):
            return "This bundle has a recorded sale and cannot be deleted."
    return None


def bundle_summaries(db: Session, conv_ids: set[str]) -> dict[str, dict[str, Any]]:
    """Bulk bundle metadata for inventory rows and conversation headers."""
    if not conv_ids:
        return {}
    result: dict[str, dict[str, Any]] = {}
    # Items that are components of a bundle
    comp_rows = db.execute(
        select(
            BundleComponent.component_conversation_id,
            BundleComponent.bundle_conversation_id,
            Conversation.title,
        )
        .outerjoin(Conversation, Conversation.id == BundleComponent.bundle_conversation_id)
        .where(BundleComponent.component_conversation_id.in_(conv_ids))
    ).all()
    for comp_id, bundle_id, bundle_title in comp_rows:
        result[comp_id] = {
            "bundle_id": bundle_id,
            "bundle_title": bundle_title or "Untitled bundle",
            "is_bundle": False,
            "bundle_component_count": 0,
        }
    # Items that are themselves bundles
    bundle_rows = db.execute(
        select(BundleComponent.bundle_conversation_id)
        .where(BundleComponent.bundle_conversation_id.in_(conv_ids))
    ).all()
    counts: dict[str, int] = {}
    for (bundle_id,) in bundle_rows:
        counts[bundle_id] = counts.get(bundle_id, 0) + 1
    for bundle_id, count in counts.items():
        result[bundle_id] = {
            "bundle_id": None,
            "bundle_title": None,
            "is_bundle": True,
            "bundle_component_count": count,
        }
    return result


@dataclass(frozen=True)
class _EligibilityData:
    convs: dict[str, Conversation]
    in_another_bundle: set[str]
    is_a_bundle: set[str]
    live_ids: set[str]
    scheduled_ids: set[str]
    listing_json_by_id: dict[str, dict[str, Any]]


def _live_ids(db: Session, convs: list[Conversation]) -> set[str]:
    """Conversation IDs that have a live or unsettled marketplace listing (native or imported)."""
    if not convs:
        return set()
    conv_ids = [conv.id for conv in convs]
    live: set[str] = set(
        db.scalars(
            select(MarketplaceListing.conversation_id)
            .where(
                MarketplaceListing.conversation_id.in_(conv_ids),
                MarketplaceListing.state.in_((*LIVE_STATES, *UNSETTLED_STATES)),
            )
            .distinct()
        ).all()
    )
    remaining = [conv for conv in convs if conv.id not in live]
    if remaining:
        from anteroom.services import marketplace_delist

        for conv_id, known in marketplace_delist.listings_for(db, remaining).items():
            if any(
                entry.get("listing_id") and entry.get("state") != "deleted" and not entry.get("sold_here")
                for entry in known.values()
            ):
                live.add(conv_id)
    return live


def _preload_eligibility(db: Session, conv_ids: list[str]) -> _EligibilityData:
    if not conv_ids:
        return _EligibilityData({}, set(), set(), set(), set(), {})
    convs = list(db.scalars(select(Conversation).where(Conversation.id.in_(conv_ids))).all())
    conv_by_id = {conv.id: conv for conv in convs}
    if not convs:
        return _EligibilityData({}, set(), set(), set(), set(), {})
    loaded_ids = list(conv_by_id)

    in_another_bundle: set[str] = set()
    is_a_bundle: set[str] = set()
    for bundle_cid, comp_cid in db.execute(
        select(
            BundleComponent.bundle_conversation_id,
            BundleComponent.component_conversation_id,
        ).where(
            or_(
                BundleComponent.component_conversation_id.in_(loaded_ids),
                BundleComponent.bundle_conversation_id.in_(loaded_ids),
            )
        )
    ).all():
        if comp_cid in conv_by_id:
            in_another_bundle.add(comp_cid)
        if bundle_cid in conv_by_id:
            is_a_bundle.add(bundle_cid)

    scheduled_ids: set[str] = set()
    listing_json_by_id: dict[str, dict[str, Any]] = {}
    for conv_id, sched_status, body_json in db.execute(
        select(Listing.conversation_id, Listing.scheduled_status, ListingRevision.listing_json)
        .outerjoin(ListingRevision, ListingRevision.id == Listing.current_revision_id)
        .where(Listing.conversation_id.in_(loaded_ids))
    ).all():
        if sched_status in ("scheduled", "publishing"):
            scheduled_ids.add(conv_id)
        if isinstance(body_json, dict):
            listing_json_by_id[conv_id] = body_json

    return _EligibilityData(
        convs=conv_by_id,
        in_another_bundle=in_another_bundle,
        is_a_bundle=is_a_bundle,
        live_ids=_live_ids(db, convs),
        scheduled_ids=scheduled_ids,
        listing_json_by_id=listing_json_by_id,
    )


def _eligibility_error_from_preloaded(
    preloaded: _EligibilityData, conv_id: str,
) -> tuple[str | None, dict[str, Any] | None]:
    conv = preloaded.convs.get(conv_id)
    if conv is None:
        return "This item no longer exists.", None
    title = conv.title or "Untitled"
    if conv.status == "sold" or conv.settled_at is not None:
        return f"“{title}” is sold or finished and cannot be bundled.", None
    if conv_id in preloaded.in_another_bundle:
        return f"“{title}” is already part of another bundle.", None
    if conv_id in preloaded.is_a_bundle:
        return f"“{title}” is already a bundle and cannot be nested inside another bundle.", None
    if conv_id in preloaded.live_ids:
        return f"Delist “{title}” on every marketplace before adding it to a bundle.", None
    if conv_id in preloaded.scheduled_ids:
        return f"Unschedule “{title}” before adding it to a bundle.", None
    body_json = preloaded.listing_json_by_id.get(conv_id)
    if not isinstance(body_json, dict):
        return f"“{title}” has no saved listing details yet.", None
    return None, body_json


def _component_cost(conv: Conversation, listing: dict) -> tuple[int, int | None]:
    quantity = _component_quantity(listing)
    unit_cost = _cost_cents(listing, parse_notes(conv.notes))
    return quantity, unit_cost * quantity if unit_cost is not None else None


def preview_bundle(db: Session, body: BundlePreviewRequest) -> dict[str, Any]:
    ids = list(dict.fromkeys(body.component_ids))
    if len(ids) < 2:
        raise BundleError("Choose at least two different items for one bundle.")
    preloaded = _preload_eligibility(db, ids)
    loaded_ids = list(preloaded.convs)
    photo_counts: dict[str, int] = {}
    if loaded_ids:
        photo_counts = {
            cid: int(count)
            for cid, count in db.execute(
                select(Photo.conversation_id, func.count(Photo.id))
                .where(Photo.conversation_id.in_(loaded_ids), Photo.marketplace.is_(None))
                .group_by(Photo.conversation_id)
            ).all()
        }
    rows = []
    eligible_listings: list[dict[str, Any]] = []
    total_price = 0.0
    total_cost_cents = 0
    cost_known = False
    total_photos = 0
    titles: list[str] = []
    for conv_id in ids:
        conv = preloaded.convs.get(conv_id)
        skip_reason, body_json = _eligibility_error_from_preloaded(preloaded, conv_id)
        photo_count = photo_counts.get(conv_id, 0) if conv is not None else 0
        if skip_reason or body_json is None or conv is None:
            rows.append({
                "conversation_id": conv_id,
                "title": (conv.title if conv else None) or "Untitled",
                "quantity": 1,
                "price": None,
                "cost_cents": None,
                "photo_count": photo_count,
                "skip_reason": skip_reason or "Item cannot be bundled.",
            })
            continue
        quantity, cost_cents = _component_cost(conv, body_json)
        if cost_cents is not None:
            total_cost_cents += cost_cents
            cost_known = True
        price = body_json.get("price")
        if isinstance(price, (int, float)) and price > 0:
            total_price += float(price)
        total_photos += photo_count
        titles.append(conv.title or "Untitled")
        eligible_listings.append(body_json)
        rows.append({
            "conversation_id": conv_id,
            "title": conv.title or "Untitled",
            "quantity": quantity,
            "price": float(price) if isinstance(price, (int, float)) and price > 0 else None,
            "cost_cents": cost_cents,
            "photo_count": photo_count,
            "skip_reason": None,
        })
    suggested_title = (
        f"Bundle: {titles[0]} + {titles[1]}" + (f" (+{len(titles) - 2} more)" if len(titles) > 2 else "")
        if len(titles) >= 2 else "Item bundle"
    )[:200]
    return {
        "rows": rows,
        "eligible_count": len(eligible_listings),
        "suggested_title": suggested_title,
        "suggested_price": round(total_price, 2) if total_price > 0 else None,
        "total_cost_cents": total_cost_cents if cost_known else None,
        "total_photo_count": total_photos,
        "marketplace_support": evaluate_bundle_marketplace_support(eligible_listings),
    }


def create_bundle(db: Session, body: BundleCreate) -> dict:
    ids = list(dict.fromkeys(body.component_ids))
    if len(ids) != len(body.component_ids) or len(ids) < 2:
        raise BundleError("Choose at least two different items for one bundle.")
    fingerprint = hashlib.sha256(json.dumps(body.model_dump(exclude={"request_id"}), sort_keys=True).encode()).hexdigest()
    source_key = ",".join(sorted(ids))
    with start_gate():
        receipt = db.query(ListingCopyReceipt).filter_by(request_id=body.request_id).populate_existing().one_or_none()
        if receipt is not None:
            if receipt.source_kind != "bundle" or receipt.fingerprint != fingerprint:
                raise BundleError("This request already created a different bundle. Check its result or start a new review.", 422)
            if not receipt.conversation_id or db.get(Conversation, receipt.conversation_id) is None:
                raise BundleError("This bundle was already created and then removed. Start a new bundle if needed.", 410)
            return {"conversation_id": receipt.conversation_id, "bundle": bundle_view(db, receipt.conversation_id)}
        preloaded = _preload_eligibility(db, ids)
        conversations = []
        for conv_id in ids:
            conv = preloaded.convs.get(conv_id)
            if conv is None:
                raise BundleError("One of the selected items no longer exists.", 404)
            err, body_json = _eligibility_error_from_preloaded(preloaded, conv_id)
            if err or body_json is None:
                status = 409 if conv_id in preloaded.live_ids else 422
                raise BundleError(err or "Item cannot be bundled.", status)
            conversations.append((conv, body_json))

        cost_known = False
        total_cost_cents = 0
        components = []
        for conv, listing in conversations:
            quantity, cost_cents = _component_cost(conv, listing)
            if cost_cents is not None:
                total_cost_cents += cost_cents
                cost_known = True
            components.append({"conv": conv, "quantity": quantity, "cost_cents": cost_cents})
        photos_to_copy: list[Photo] = []
        if body.include_photos:
            photos_by_conv: dict[str, list[Photo]] = {}
            for photo in db.scalars(
                select(Photo)
                .where(Photo.conversation_id.in_(ids), Photo.marketplace.is_(None))
                .order_by(Photo.display_order)
            ).all():
                photos_by_conv.setdefault(photo.conversation_id, []).append(photo)
            for conv, _listing in conversations:
                photos_to_copy.extend(photos_by_conv.get(conv.id, ()))
        title = body.title
        description = _build_bundle_description(conversations)
        listing_json: dict[str, Any] = {
            "title": title, "description": description, "price": float(body.price),
            "quantity": body.quantity,
        }
        if body.sku:
            listing_json["sku"] = body.sku
        if cost_known:
            listing_json["cost"] = round(total_cost_cents / 100, 2)

        created_files: list[str] = []
        target_id = new_conversation_id()
        try:
            images = _copy_photos(photos_to_copy, target_id, created_files) if body.include_photos else []
            new_id = listing_copy.add_draft(db, title, {"titlePinned": True}, listing_json, images, "bundle", identity=target_id)
            for entry in components:
                db.add(BundleComponent(
                    bundle_conversation_id=new_id, component_conversation_id=entry["conv"].id,
                    quantity=entry["quantity"], cost_cents=entry["cost_cents"],
                ))
            db.add(ListingCopyReceipt(
                request_id=body.request_id, fingerprint=fingerprint, source_kind="bundle",
                source_id=source_key, conversation_id=new_id,
            ))
            db.commit()
            return {"conversation_id": new_id, "bundle": bundle_view(db, new_id)}
        except IntegrityError as exc:
            db.rollback()
            for key in created_files:
                photo_store().delete(key)
            raise BundleError("One of the selected items is already part of another bundle.", 409) from exc
        except BaseException:
            db.rollback()
            for key in created_files:
                photo_store().delete(key)
            raise


def update_bundle_components(db: Session, bundle_id: str, body: BundleComponentsUpdate) -> dict:
    if body.confirm is not True:
        raise BundleError("Confirm the reviewed bundle component changes.", 400)
    ids = [item.conversation_id for item in body.components]
    if len(set(ids)) != len(ids):
        raise BundleError("Each component can only appear once in a bundle.", 422)
    with start_gate():
        existing = db.query(BundleComponent).filter(BundleComponent.bundle_conversation_id == bundle_id).all()
        if not existing:
            raise BundleError("Bundle not found.", 404)
        if _is_scheduled_publishing(db, bundle_id):
            raise BundleError("This bundle is currently publishing and cannot be edited yet.", 409)
        if is_bundle_live(db, bundle_id):
            raise BundleError("Delist the bundle on every marketplace before editing its components.", 409)
        if is_bundle_sold(db, bundle_id):
            raise BundleError("This bundle has a recorded sale and its components cannot be edited.", 409)
        from anteroom.services import draft_scheduling

        draft_scheduling.unschedule_on_edit(
            db, bundle_id, reason="Bundle components changed; review the bundle draft and photos before rescheduling.",
        )
        by_comp = {row.component_conversation_id: row for row in existing}
        previous_ids = set(by_comp)
        keep_ids = set(ids)
        membership_changed = previous_ids != keep_ids
        for comp_id, row in list(by_comp.items()):
            if comp_id not in keep_ids:
                db.delete(row)
        added_ids = [patch.conversation_id for patch in body.components if patch.conversation_id not in by_comp]
        preloaded_added = _preload_eligibility(db, added_ids) if added_ids else None
        for patch in body.components:
            if patch.conversation_id in by_comp:
                row = by_comp[patch.conversation_id]
                row.quantity = patch.quantity
                row.cost_cents = patch.cost_cents
            else:
                assert preloaded_added is not None
                if patch.conversation_id not in preloaded_added.convs:
                    raise BundleError("One of the selected items no longer exists.", 404)
                err, _json = _eligibility_error_from_preloaded(preloaded_added, patch.conversation_id)
                if err:
                    raise BundleError(err, 422)
                db.add(BundleComponent(
                    bundle_conversation_id=bundle_id,
                    component_conversation_id=patch.conversation_id,
                    quantity=patch.quantity,
                    cost_cents=patch.cost_cents,
                ))
        db.flush()
        # Keep bundle draft cost and advertised contents aligned with component changes.
        current_json = _current_listing_json(db, bundle_id)
        if current_json is not None:
            updated_rows = db.query(BundleComponent).filter(
                BundleComponent.bundle_conversation_id == bundle_id
            ).order_by(BundleComponent.created_at.asc(), BundleComponent.id.asc()).all()
            patched_json = dict(current_json)
            changed_draft = False
            if any(row.cost_cents is not None for row in updated_rows):
                total_cost = round(sum(row.cost_cents or 0 for row in updated_rows) / 100, 2)
                if patched_json.get("cost") != total_cost:
                    patched_json["cost"] = total_cost
                    changed_draft = True
            elif "cost" in patched_json:
                del patched_json["cost"]
                changed_draft = True
            if membership_changed:
                member_ids = [row.component_conversation_id for row in updated_rows]
                revs = ListingRepo(db).current_revisions_for(member_ids) if member_ids else {}
                member_convs: list[tuple[Conversation, dict[str, Any]]] = []
                for row in updated_rows:
                    entry = revs.get(row.component_conversation_id)
                    if entry is not None:
                        comp_conv, comp_rev = entry
                        if comp_rev is not None and isinstance(comp_rev.listing_json, dict):
                            member_convs.append((comp_conv, comp_rev.listing_json))
                patched_json["description"] = _build_bundle_description(member_convs)
                changed_draft = True
            if changed_draft:
                listing_persistence.save_revision(
                    db, bundle_id, patched_json, "bundle_edit", commit=False,
                )
        if membership_changed:
            listing_row = db.query(Listing).filter(Listing.conversation_id == bundle_id).first()
            if listing_row is not None:
                listing_row.ready_to_list = False
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise BundleError("One of the selected items is already part of another bundle.", 409) from exc
        return bundle_view(db, bundle_id)


def unbundle(db: Session, bundle_id: str, body: UnbundleRequest) -> dict:
    if body.confirm is not True:
        raise BundleError("Confirm releasing the bundle's components.", 400)
    with start_gate():
        rows = db.query(BundleComponent).filter(BundleComponent.bundle_conversation_id == bundle_id).all()
        if not rows:
            raise BundleError("Bundle not found.", 404)
        if _is_scheduled_publishing(db, bundle_id):
            raise BundleError("This bundle is currently publishing and cannot be unbundled yet.", 409)
        if is_bundle_live(db, bundle_id):
            raise BundleError("Delist the bundle on every marketplace before unbundling it.", 409)
        if is_bundle_sold(db, bundle_id):
            raise BundleError("This bundle has a recorded sale and cannot be unbundled.", 409)
        from anteroom.services import draft_scheduling

        draft_scheduling.unschedule_on_edit(
            db, bundle_id, reason="Bundle was unbundled; schedule cleared.",
        )
        released = [row.component_conversation_id for row in rows]
        for row in rows:
            db.delete(row)
        db.commit()
        return {"released": released}


def reconcile_bundle_sale(db: Session, bundle_id: str, sale: MarketplaceSale) -> list[dict[str, Any]]:
    """Record per-component proceeds/cost allocation on a bundle sale and sync component settlement.

    Never creates duplicate MarketplaceSale rows on components, so revenue and COGS
    are counted once on the bundle sale without double-counting.
    """
    rows = (
        db.query(BundleComponent)
        .filter(BundleComponent.bundle_conversation_id == bundle_id)
        .order_by(BundleComponent.created_at.asc(), BundleComponent.id.asc())
        .all()
    )
    if not rows:
        return []
    financials = dict(sale.financials or {}) if isinstance(sale.financials, dict) else {}
    raw_revenue = financials.get("item_revenue")
    try:
        total_proceeds_cents = round(float(raw_revenue) * 100) if raw_revenue is not None else 0
    except (TypeError, ValueError):
        total_proceeds_cents = 0

    units_sold = sale.quantity if type(sale.quantity) is int and sale.quantity > 0 else 1
    comp_entries = [
        {
            "conversation_id": row.component_conversation_id,
            "quantity": row.quantity * units_sold,
            "cost_cents": (row.cost_cents * units_sold) if row.cost_cents is not None else None,
        }
        for row in rows
    ]
    allocations = allocate_bundle_sale(total_proceeds_cents, comp_entries)
    financials["bundle_allocations"] = allocations
    sale.financials = financials

    from anteroom.repositories.queries import sync_settlement
    from anteroom.services.item_status import status_for

    for row in rows:
        comp = db.get(Conversation, row.component_conversation_id)
        if comp is None:
            continue
        status = status_for(db, comp.id, parse_notes(comp.notes))
        if status.status == "sold":
            comp.status = "sold"
            sync_settlement(comp, "sold")
    return allocations


def sync_bundle_components_after_sale_delete(db: Session, bundle_id: str) -> None:
    """Re-evaluate component status and automatic settlement after a bundle sale is removed."""
    from anteroom.repositories.queries import LISTING_STATUSES, sync_settlement
    from anteroom.services.item_status import status_for

    rows = db.query(BundleComponent).filter(BundleComponent.bundle_conversation_id == bundle_id).all()
    for row in rows:
        comp = db.get(Conversation, row.component_conversation_id)
        if comp is None or comp.status not in LISTING_STATUSES:
            continue
        next_status = status_for(db, comp.id, parse_notes(comp.notes)).status
        if comp.status == "sold" and next_status != "sold" and not comp.settled_by_seller:
            comp.settled_at = None
        comp.status = next_status
        sync_settlement(comp, next_status, backfill=True)
