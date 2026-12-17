"""Where the seller keeps stock, and the ship-from each item's location decides.

A location is a name and a ZIP. An item's location is where it physically is,
whoever sells it. Once an item has one, every List and Update ships from that
ZIP: the saved ships-from ZIP is not used for it. A seller with two or more
locations must say where an item is before it can be listed, so the default is
never substituted for a location nobody chose.
"""
from __future__ import annotations

import re

from sqlalchemy import func
from sqlalchemy.orm import Session

from anteroom.models.conversation import Conversation
from anteroom.models.stock_location import StockLocation

REQUIRED_FIELD = "stock_location"


MOVED = "The item's stock location changed after scheduling; review where it ships from and reschedule before publishing."


def _unschedule(db: Session, conversation_ids) -> None:
    """A scheduled publish was approved for one ship-from. A different one needs the seller's review."""
    from anteroom.services.draft_scheduling import unschedule_on_edit

    for conversation_id in conversation_ids:
        unschedule_on_edit(db, conversation_id, reason=MOVED)


def _stocked_at(db: Session, location_id: str) -> list[str]:
    return [row[0] for row in db.query(Conversation.id).filter(Conversation.stock_location_id == location_id).all()]


class StockLocationError(ValueError):
    """A name or ZIP the seller has to correct."""


def _clean(name: object, postal_code: object) -> tuple[str, str]:
    text = " ".join(str(name or "").split())
    if not text or len(text) > 80:
        raise StockLocationError("Give the location a name of up to 80 characters.")
    postal = str(postal_code or "").strip()
    if not re.fullmatch(r"\d{5}", postal):
        raise StockLocationError("A ZIP code is five digits.")
    return text, postal


def _taken(db: Session, name: str, except_id: str | None = None) -> bool:
    query = db.query(StockLocation.id).filter(func.lower(StockLocation.name) == name.lower())
    if except_id:
        query = query.filter(StockLocation.id != except_id)
    return query.first() is not None


def list_locations(db: Session) -> list[StockLocation]:
    return db.query(StockLocation).order_by(func.lower(StockLocation.name)).all()


def get_location(db: Session, location_id: str) -> StockLocation | None:
    return db.get(StockLocation, location_id)


def create_location(db: Session, name: object, postal_code: object) -> StockLocation:
    text, postal = _clean(name, postal_code)
    if _taken(db, text):
        raise StockLocationError(f"You already have a location named {text}.")
    location = StockLocation(name=text, postal_code=postal)
    db.add(location)
    db.commit()
    db.refresh(location)
    return location


def update_location(db: Session, location: StockLocation, name: object, postal_code: object) -> StockLocation:
    text, postal = _clean(name, postal_code)
    if _taken(db, text, location.id):
        raise StockLocationError(f"You already have a location named {text}.")
    if postal != location.postal_code:
        _unschedule(db, _stocked_at(db, location.id))
    location.name, location.postal_code = text, postal
    db.commit()
    db.refresh(location)
    return location


def delete_location(db: Session, location: StockLocation) -> None:
    """Forget the location. Its items stay, with no location until the seller picks one."""
    stocked = _stocked_at(db, location.id)
    _unschedule(db, stocked)
    from anteroom.services import item_events

    for conversation_id in stocked:
        item_events.record_event(
            db,
            conversation_id,
            "stock_location_changed",
            payload={"previous_stock_location_id": location.id, "new_stock_location_id": None},
        )
    db.query(Conversation).filter(Conversation.stock_location_id == location.id).update(
        {Conversation.stock_location_id: None})
    db.delete(location)
    db.commit()


def assign_location(db: Session, conv: Conversation, location_id: str | None) -> None:
    if location_id and get_location(db, location_id) is None:
        raise LookupError(location_id)
    previous = conv.stock_location_id
    new_location = location_id or None
    if new_location != previous:
        _unschedule(db, [conv.id])
        from anteroom.services import item_events

        item_events.record_event(
            db,
            conv.id,
            "stock_location_changed",
            payload={"previous_stock_location_id": previous, "new_stock_location_id": new_location},
        )
    conv.stock_location_id = new_location


def item_counts(db: Session) -> dict[str, int]:
    rows = db.query(Conversation.stock_location_id, func.count(Conversation.id)).filter(
        Conversation.stock_location_id.isnot(None)).group_by(Conversation.stock_location_id).all()
    return {str(location_id): int(count) for location_id, count in rows}


def apply(db: Session, conv, snapshot: dict) -> dict:
    """Put the item's stock location on the snapshot a List or Update sends.

    With a location, its ZIP replaces every ship-from the snapshot carried.
    Without one, a seller who keeps stock in more than one place is asked where
    the item is; a seller with one place or none lists as before.
    """
    location_id = getattr(conv, "stock_location_id", None)
    location = get_location(db, location_id) if location_id else None
    required = location is None and db.query(func.count(StockLocation.id)).scalar() >= 2
    return apply_location(snapshot, location, required=required)


def apply_location(snapshot: dict, location: StockLocation | None, *, required: bool) -> dict:
    if location is None:
        if required:
            snapshot["stock_location_required"] = True
        return snapshot
    postal = location.postal_code
    snapshot["stock_location"] = {"id": location.id, "name": location.name, "postal_code": postal}
    snapshot["zipCode"] = postal
    mercari = snapshot.get("mercari_specifics")
    mercari = dict(mercari) if isinstance(mercari, dict) else {}
    mercari["shipsFrom"] = postal
    snapshot["mercari_specifics"] = mercari
    ebay = snapshot.get("ebay_specifics")
    if isinstance(ebay, dict) and isinstance(ebay.get("shipping"), dict):
        snapshot["ebay_specifics"] = {**ebay, "shipping": {**ebay["shipping"], "location": postal}}
    return snapshot


def stock_location(snapshot: dict | None) -> dict | None:
    """The location ``apply`` put on a snapshot, when the item has one."""
    found = (snapshot or {}).get("stock_location")
    if isinstance(found, dict) and re.fullmatch(r"\d{5}", str(found.get("postal_code") or "")):
        return found
    return None
