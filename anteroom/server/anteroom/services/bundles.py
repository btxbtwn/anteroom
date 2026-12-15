"""Bundle draft listings linked to several inventory items."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from anteroom.models.bundle import BundleComponent
from anteroom.models.conversation import Conversation, Photo, new_id as new_conversation_id
from anteroom.models.listing_copy import ListingCopyReceipt
from anteroom.models.marketplace_listing import LIVE_STATES, MarketplaceListing
from anteroom.repositories.queries import ConversationRepo, ListingRepo
from anteroom.services import listing_copy, photos, photo_store
from anteroom.services.api_job_lock import start_gate
from anteroom.services.vendoo_import import parse_notes


class BundleError(ValueError):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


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
        return round(float(raw) * 100)
    except (TypeError, ValueError):
        return None


def _component_quantity(listing: dict) -> int:
    value = listing.get("quantity")
    return value if isinstance(value, int) and value > 0 else 1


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


def bundle_view(db: Session, bundle_id: str) -> dict:
    rows = (
        db.query(BundleComponent, Conversation.title)
        .outerjoin(Conversation, Conversation.id == BundleComponent.component_conversation_id)
        .filter(BundleComponent.bundle_conversation_id == bundle_id)
        .order_by(BundleComponent.created_at.asc(), BundleComponent.id.asc())
        .all()
    )
    if not rows:
        raise BundleError("Bundle not found.", 404)
    return {
        "conversation_id": bundle_id,
        "components": [
            {"conversation_id": row.component_conversation_id, "title": title or "Untitled",
             "quantity": row.quantity, "cost_cents": row.cost_cents}
            for row, title in rows
        ],
        "cost_cents": (sum(row.cost_cents or 0 for row, _title in rows)
                       if any(row.cost_cents is not None for row, _title in rows) else None),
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
        conversations = []
        for conv_id in ids:
            conv = db.get(Conversation, conv_id)
            if conv is None:
                raise BundleError("One of the selected items no longer exists.", 404)
            if conv.status == "sold" or conv.settled_at is not None:
                raise BundleError(f"“{conv.title or 'Untitled'}” is sold or finished and cannot be bundled.")
            if component_bundle(db, conv_id) is not None:
                raise BundleError(f"“{conv.title or 'Untitled'}” is already part of another bundle.")
            revision = ListingRepo(db).get_current(conv_id)
            body_json = ListingRepo(db).get_revision(revision.current_revision_id).listing_json if revision else None
            if not isinstance(body_json, dict):
                raise BundleError(f"“{conv.title or 'Untitled'}” has no saved listing details yet.")
            conversations.append((conv, body_json))

        cost_known = False
        total_cost_cents = 0
        descriptions = []
        photos_to_copy: list[Photo] = []
        lines = []
        components = []
        for conv, listing in conversations:
            notes = parse_notes(conv.notes)
            quantity = _component_quantity(listing)
            unit_cost = _cost_cents(listing, notes)
            cost_cents = unit_cost * quantity if unit_cost is not None else None
            if cost_cents is not None:
                total_cost_cents += cost_cents
                cost_known = True
            details = [str(value).strip() for value in (
                listing.get("brand"), listing.get("size"), listing.get("condition"),
            ) if isinstance(value, str) and value.strip()]
            lines.append(f"- {conv.title or 'Untitled'}" + (f" ({', '.join(details)})" if details else ""))
            if isinstance(listing.get("description"), str) and listing["description"].strip():
                descriptions.append(f"### {conv.title or 'Untitled'}\n{listing['description'].strip()}")
            components.append({"conv": conv, "quantity": quantity, "cost_cents": cost_cents})
            photos_to_copy.extend(ConversationRepo(db).get_photos(conv.id))
        title = body.title
        description = "\n".join([
            f"Bundle of {len(conversations)} items.", "", "Includes:", *lines, "",
            *descriptions,
        ]).strip()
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
        except BaseException:
            db.rollback()
            for key in created_files:
                photo_store().delete(key)
            raise


def unbundle(db: Session, bundle_id: str, body: UnbundleRequest) -> dict:
    if body.confirm is not True:
        raise BundleError("Confirm releasing the bundle's components.", 400)
    with start_gate():
        rows = db.query(BundleComponent).filter(BundleComponent.bundle_conversation_id == bundle_id).all()
        if not rows:
            raise BundleError("Bundle not found.", 404)
        live = db.query(MarketplaceListing.id).filter(
            MarketplaceListing.conversation_id == bundle_id, MarketplaceListing.state.in_(LIVE_STATES),
        ).first()
        if live is not None:
            raise BundleError("Delist the bundle on every marketplace before unbundling it.", 409)
        released = [row.component_conversation_id for row in rows]
        for row in rows:
            db.delete(row)
        db.commit()
        return {"released": released}
