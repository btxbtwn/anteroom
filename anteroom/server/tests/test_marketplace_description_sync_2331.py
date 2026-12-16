"""#2331: marketplace descriptions follow General unless the seller locked an edit."""

from __future__ import annotations

import copy
import json
from contextlib import contextmanager

from sqlalchemy.orm import sessionmaker

from anteroom.repositories.queries import ConversationRepo, ListingRepo
from anteroom.services import (
    automations,
    direct_preflight,
    listing_editor,
    listing_generate,
    listing_persistence,
    seller_overrides,
)

MARKETS = ("ebay", "poshmark", "mercari", "depop", "etsy")
STALE = "RedHead L Utility Work Shirt Black.\n\nFlaws: None.\n\nMeasurements: See photos"
GENERAL = (
    "RedHead L Utility Work Shirt Black.\n\n"
    "Flaws:\n- small stain on hem\nSee photos for details.\n\n"
    'Measurements: Pit to pit: 22"; Length: 30"'
)


@contextmanager
def _db(engine):
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


def _native_forms() -> dict:
    fields = {
        market: [
            {"path": f"{market}_specifics.title", "label": "Title", "input_type": "text"},
            {"path": f"{market}_specifics.description", "label": "Description", "input_type": "textarea"},
        ]
        for market in MARKETS
    }
    return {
        market: {
            "marketplace": market,
            "native": True,
            "known": True,
            "category_id": "cat",
            "page_labels": True,
            "fields": fields[market],
        }
        for market in MARKETS
    }


def _listing(description: str = STALE, *, locks: list[str] | None = None) -> dict:
    listing = {
        "title": "RedHead L Utility Work Shirt Black",
        "description": description,
        "brand": "RedHead",
        "condition": "Pre-Owned - Good",
        "size": "L",
        "price": 20,
        "direct_category_ids": {market: "cat" for market in MARKETS},
        "_native_forms": _native_forms(),
        **{
            f"{market}_specifics": {
                "title": "RedHead L Utility Work Shirt Black",
                "description": description,
            }
            for market in MARKETS
        },
    }
    if locks:
        listing["seller_fields"] = sorted(locks)
    return listing


def test_general_description_edit_reaches_every_marketplace_and_keeps_locked_copy(migrated_engine):
    with _db(migrated_engine) as db:
        conv = ConversationRepo(db).create(title="RedHead L")
        previous = _listing(description="Old general description", locks=["ebay_specifics.description"])
        previous["ebay_specifics"]["description"] = "Seller's own eBay copy"
        for market in MARKETS:
            if market != "ebay":
                previous[f"{market}_specifics"]["description"] = STALE
        listing_persistence.save_revision(db, conv.id, previous, "user_form", verbatim=True)
        submitted = copy.deepcopy(previous)
        submitted["description"] = GENERAL

        saved = listing_editor.prepared_listing(previous, submitted)

        for market in MARKETS:
            value = seller_overrides.marketplace_text(saved, market, "description")
            if market == "ebay":
                assert value == "Seller's own eBay copy", market
                assert seller_overrides.field_locked(saved, market, "description")
            else:
                assert value == GENERAL, market
                assert not seller_overrides.field_locked(saved, market, "description")
                assert "description" not in (saved.get(f"{market}_specifics") or {}), market


def test_unrelated_save_cleans_unlocked_stale_description_copies():
    previous = _listing(description=GENERAL, locks=["ebay_specifics.description"])
    previous["ebay_specifics"]["description"] = "Seller's own eBay copy"
    for market in MARKETS:
        if market != "ebay":
            previous[f"{market}_specifics"]["description"] = STALE
    submitted = copy.deepcopy(previous)
    submitted["price"] = 25

    seller_overrides.prepare_user_listing(previous, submitted)

    for market in MARKETS:
        value = seller_overrides.marketplace_text(submitted, market, "description")
        if market == "ebay":
            assert value == "Seller's own eBay copy"
        else:
            assert value == GENERAL, market
            assert "description" not in (submitted.get(f"{market}_specifics") or {}), market


def test_generation_syncs_unlocked_marketplace_descriptions_with_flaws_and_measurements(migrated_engine):
    with _db(migrated_engine) as db:
        conv = ConversationRepo(db).create(title="RedHead L")
        ConversationRepo(db).write_notes(conv.id, json.dumps({
            "knownFlaws": "small stain on hem",
            "descriptionMeasurements": 'Pit to pit: 22"; Length: 30"',
        }))
        seed = {
            **{key: copy.deepcopy(_listing()[key]) for key in ("direct_category_ids", "_native_forms")},
            "etsy_specifics": {"description": "Seller's own Etsy copy"},
            "seller_fields": ["etsy_specifics.description"],
        }
        listing_persistence.save_revision(db, conv.id, seed, "native_schema", verbatim=True)
        generated = {
            "title": "RedHead L Utility Work Shirt Black",
            "description": STALE,
            "brand": "RedHead",
            "condition": "Pre-Owned - Good",
            "size": "L",
            "price": 20,
            "direct_category_ids": {market: "cat" for market in MARKETS},
            **{
                f"{market}_specifics": {
                    "title": "RedHead L Utility Work Shirt Black",
                    "description": STALE,
                }
                for market in MARKETS
            },
        }

        saved = listing_generate.persist_generated_listing(
            db, conv.id, "", parsed=generated, announce=False,
        )

        assert saved is not None
        assert "small stain on hem" in saved["description"]
        assert 'Pit to pit: 22"; Length: 30"' in saved["description"]
        for market in MARKETS:
            value = seller_overrides.marketplace_text(saved, market, "description")
            if market == "etsy":
                assert value == "Seller's own Etsy copy"
                assert seller_overrides.field_locked(saved, market, "description")
            else:
                assert value == saved["description"], market
                assert "Measurements: See photos" not in value, market
                assert not seller_overrides.field_locked(saved, market, "description")


def test_automation_general_description_edit_updates_unlocked_marketplace_copies(migrated_engine):
    with _db(migrated_engine) as db:
        conv = ConversationRepo(db).create(title="RedHead L")
        previous = _listing(description=STALE, locks=["mercari_specifics.description"])
        previous["mercari_specifics"]["description"] = "Seller's own Mercari copy"
        listing_persistence.save_revision(db, conv.id, previous, "user_form", verbatim=True)

        result = automations.apply_local(
            db, conv.id, [{"type": "update_fields", "fields": {"description": GENERAL}}], dry_run=False,
        )

        assert result["ok"] and result["changed"]
        latest = ListingRepo(db).get_revisions(conv.id)[0].listing_json
        for market in MARKETS:
            value = seller_overrides.marketplace_text(latest, market, "description")
            if market == "mercari":
                assert value == "Seller's own Mercari copy"
            else:
                assert value == GENERAL, market


def test_chat_patch_editing_general_description_updates_unlocked_marketplace_copies(migrated_engine):
    from anteroom.services import chat_listing

    with _db(migrated_engine) as db:
        conv = ConversationRepo(db).create(title="RedHead L")
        previous = _listing(locks=["poshmark_specifics.description"])
        previous["poshmark_specifics"]["description"] = "Seller's own Poshmark copy"
        listing_persistence.save_revision(db, conv.id, previous, "user_form")
        reply = "```json\n" + json.dumps([
            {"op": "replace", "path": "/description", "value": GENERAL},
        ]) + "\n```"

        _, saved = chat_listing.apply_listing_payload(db, conv.id, reply)

        assert saved is True
        latest = ListingRepo(db).get_revisions(conv.id)[0].listing_json
        for market in MARKETS:
            value = seller_overrides.marketplace_text(latest, market, "description")
            if market == "poshmark":
                assert value == "Seller's own Poshmark copy", market
                assert seller_overrides.field_locked(latest, market, "description")
            else:
                assert value == GENERAL, market
                assert not seller_overrides.field_locked(latest, market, "description")


def test_direct_update_snapshot_uses_general_for_unlocked_stale_copies_and_keeps_locked(migrated_engine):
    with _db(migrated_engine) as db:
        conv = ConversationRepo(db).create(title="RedHead L")
        listing = _listing(description=GENERAL, locks=["poshmark_specifics.description"])
        listing["poshmark_specifics"]["description"] = "Seller's own Poshmark copy"
        listing_persistence.save_revision(db, conv.id, listing, "user_form")

        for market in ("ebay", "poshmark", "mercari", "depop", "etsy"):
            snapshot = direct_preflight.prepare(db, conv, listing, market)
            if market == "poshmark":
                assert snapshot["description"] == "Seller's own Poshmark copy"
                assert snapshot["poshmark_specifics"]["description"] == "Seller's own Poshmark copy"
            else:
                assert snapshot["description"] == GENERAL
                block = snapshot.get(f"{market}_specifics") or {}
                if "description" in block:
                    assert block["description"] == GENERAL


def test_copy_general_action_makes_marketplace_description_follow_again():
    previous = _listing(description=STALE, locks=["ebay_specifics.description"])
    previous["description"] = GENERAL
    previous["ebay_specifics"]["description"] = "Seller's own eBay copy"
    submitted = copy.deepcopy(previous)
    submitted["ebay_specifics"]["description"] = GENERAL

    copied = listing_editor.prepared_listing(previous, submitted)
    assert seller_overrides.marketplace_text(copied, "ebay", "description") == GENERAL

    later = copy.deepcopy(copied)
    later["description"] = "General description after another edit"
    following = listing_editor.prepared_listing(copied, later)
    assert seller_overrides.marketplace_text(following, "ebay", "description") == (
        "General description after another edit"
    )


def test_copy_general_action_leaves_marketplace_description_unlocked(migrated_engine):
    with _db(migrated_engine) as db:
        conv = ConversationRepo(db).create(title="RedHead L")
        previous = _listing(description="General copy A", locks=["poshmark_specifics.description"])
        previous["poshmark_specifics"]["description"] = "Poshmark's own copy B"
        revision = listing_persistence.save_revision(db, conv.id, previous, "user_form", verbatim=True)
        submitted = copy.deepcopy(previous)
        submitted["description"] = "General copy A"
        submitted["poshmark_specifics"]["description"] = "General copy A"

        copied = listing_editor.save_listing_edit(
            conv.id, submitted, db, expected_revision_id=revision.id,
        )["listing"]

        assert not seller_overrides.field_locked(copied, "poshmark", "description")
        assert seller_overrides.marketplace_text(copied, "poshmark", "description") == "General copy A"
        assert "description" not in (copied.get("poshmark_specifics") or {})

        result = automations.apply_local(
            db, conv.id,
            [{"type": "update_fields", "fields": {"description": "General copy C"}}],
            dry_run=False,
        )
        assert result["ok"] and result["changed"]
        latest = ListingRepo(db).get_revisions(conv.id)[0].listing_json
        assert seller_overrides.marketplace_text(latest, "poshmark", "description") == "General copy C"
        assert not seller_overrides.field_locked(latest, "poshmark", "description")


def test_copy_general_action_follows_regeneration(migrated_engine):
    with _db(migrated_engine) as db:
        conv = ConversationRepo(db).create(title="RedHead L")
        previous = _listing(description="General copy A", locks=["poshmark_specifics.description"])
        previous["poshmark_specifics"]["description"] = "Poshmark's own copy B"
        revision = listing_persistence.save_revision(db, conv.id, previous, "user_form", verbatim=True)
        submitted = copy.deepcopy(previous)
        submitted["description"] = "General copy A"
        submitted["poshmark_specifics"]["description"] = "General copy A"
        copied = listing_editor.save_listing_edit(
            conv.id, submitted, db, expected_revision_id=revision.id,
        )["listing"]
        assert not seller_overrides.field_locked(copied, "poshmark", "description")
        generated = {
            "title": "RedHead L Utility Work Shirt Black",
            "description": "General copy C",
            "brand": "RedHead",
            "condition": "Pre-Owned - Good",
            "size": "L",
            "price": 20,
            "direct_category_ids": {market: "cat" for market in MARKETS},
            "poshmark_specifics": {"description": "General copy A"},
        }

        saved = listing_generate.persist_generated_listing(
            db, conv.id, "", parsed=generated, announce=False,
        )

        assert saved is not None
        assert saved["description"].startswith("General copy C")
        assert seller_overrides.marketplace_text(saved, "poshmark", "description") == saved["description"]
        assert not seller_overrides.field_locked(saved, "poshmark", "description")


def test_automation_releases_locked_description_matching_old_general(migrated_engine):
    with _db(migrated_engine) as db:
        conv = ConversationRepo(db).create(title="RedHead L")
        previous = _listing(description="General copy A", locks=["poshmark_specifics.description"])
        previous["poshmark_specifics"]["description"] = "General copy A"
        listing_persistence.save_revision(db, conv.id, previous, "user_form", verbatim=True)

        result = automations.apply_local(
            db, conv.id,
            [{"type": "update_fields", "fields": {"description": "General copy C"}}],
            dry_run=False,
        )

        assert result["ok"] and result["changed"]
        latest = ListingRepo(db).get_revisions(conv.id)[0].listing_json
        assert seller_overrides.marketplace_text(latest, "poshmark", "description") == "General copy C"
        assert not seller_overrides.field_locked(latest, "poshmark", "description")


def test_generation_releases_locked_description_matching_old_general(migrated_engine):
    with _db(migrated_engine) as db:
        conv = ConversationRepo(db).create(title="RedHead L")
        previous = _listing(description="General copy A", locks=["poshmark_specifics.description"])
        previous["poshmark_specifics"]["description"] = "General copy A"
        listing_persistence.save_revision(db, conv.id, previous, "user_form", verbatim=True)
        generated = {
            "title": "RedHead L Utility Work Shirt Black",
            "description": "General copy C",
            "brand": "RedHead",
            "condition": "Pre-Owned - Good",
            "size": "L",
            "price": 20,
            "direct_category_ids": {market: "cat" for market in MARKETS},
            "poshmark_specifics": {"description": "General copy A"},
        }

        saved = listing_generate.persist_generated_listing(
            db, conv.id, "", parsed=generated, announce=False,
        )

        assert saved is not None
        assert saved["description"].startswith("General copy C")
        assert seller_overrides.marketplace_text(saved, "poshmark", "description") == saved["description"]
        assert not seller_overrides.field_locked(saved, "poshmark", "description")
