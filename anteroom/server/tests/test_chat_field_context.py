import json

import pytest
from sqlalchemy.orm import sessionmaker

from anteroom.services import listing_persistence
from anteroom.database import Base
from anteroom.models.catalog import CategorySchema
from anteroom.repositories.queries import ConversationRepo, JobRepo, ListingRepo
from anteroom.services.chat_field_context import chat_field_context
from worker_sessions import memory_engine, worker_sessions


@pytest.fixture
def context_db():
    engine = memory_engine()
    Base.metadata.create_all(engine)
    with worker_sessions(engine), sessionmaker(bind=engine)() as db:
        conv = ConversationRepo(db).create(notes=json.dumps({"vendooItemId": "draft-1"}))
        revision = listing_persistence.save_revision(db, conv.id, {
            "title": "Shirt", "category_path": "Clothing > Tops",
            "ebay_specifics": {"pattern": "Solid"},
        }, source="user_form")
        db.add(CategorySchema(
            general_path="Clothing > Tops", marketplace="ebay", category_path="Tops",
            fields=[{"label": "Material", "required": True, "options": ["Cotton", "Silk"]}],
        ))
        db.commit()
        job = JobRepo(db).create(conv.id, revision.id, revision.listing_json,
                                  status="completed")
        yield db, conv.id, job
    engine.dispose()


def rows(prompt):
    return json.loads(prompt.split("\n")[-1])


def test_chat_clear_without_status_is_remembered(context_db):
    from anteroom.services.chat_listing import apply_listing_payload

    db, conv_id, _ = context_db
    db.add(CategorySchema(
        general_path="Clothing > Tops", marketplace="general", category_path="Tops",
        fields=[{"label": "Secondary Color", "required": False}],
    ))
    db.commit()
    assert any(row["field"] == "Secondary Color" for row in rows(chat_field_context(db, conv_id)))
    apply_listing_payload(db, conv_id,
        '{"missing_fields":[{"marketplace":"general","field":"Secondary Color","value":""}]}')
    listing = ListingRepo(db).get_revisions(conv_id)[0].listing_json
    assert listing["reviewed_empty_fields"] == [{"marketplace": "general", "field": "Secondary Color"}]
    assert all(row["field"] != "Secondary Color" for row in rows(chat_field_context(db, conv_id)))
    apply_listing_payload(db, conv_id,
        '{"missing_fields":[{"marketplace":"general","field":"Secondary Color","value":"White"}]}')
    listing = ListingRepo(db).get_revisions(conv_id)[0].listing_json
    assert "reviewed_empty_fields" not in listing
    assert listing["secondaryColor"] == "White"


def test_chat_clear_is_recorded_when_saving_without_a_write_on_read(context_db):
    from anteroom.routes.listings import get_listing

    db, conv_id, _ = context_db
    parent = ListingRepo(db).get_revisions(conv_id)[0]
    ConversationRepo(db).add_message(conv_id, "assistant",
        'I left Secondary Color blank because there is no verified second color.\n'
        '{"missing_fields":[{"marketplace":"general","field":"Secondary Color","value":""}]}')
    listing_persistence.save_revision(db, conv_id, parent.listing_json, source="model_refinement",
                                  parent_revision_id=parent.id)
    assert ListingRepo(db).latest_revision(conv_id).listing_json["reviewed_empty_fields"] == [
        {"marketplace": "general", "field": "Secondary Color"},
    ]
    count = len(ListingRepo(db).get_revisions(conv_id))
    response = get_listing(conv_id, db)
    assert response.listing["reviewed_empty_fields"] == [
        {"marketplace": "general", "field": "Secondary Color"},
    ]
    get_listing(conv_id, db)
    assert len(ListingRepo(db).get_revisions(conv_id)) == count




def test_saved_chat_clear_recovery_does_not_override_a_later_seller_value(context_db):
    from anteroom.routes.listings import get_listing

    db, conv_id, _ = context_db
    parent = ListingRepo(db).get_revisions(conv_id)[0]
    ConversationRepo(db).add_message(conv_id, "assistant",
        '{"missing_fields":[{"marketplace":"general","field":"Secondary Color","value":""}]}')
    cleared = listing_persistence.save_revision(db, conv_id, parent.listing_json,
        source="model_refinement", parent_revision_id=parent.id)
    listing_persistence.save_revision(db, conv_id, {**parent.listing_json, "secondaryColor": "White"},
        source="user_form", parent_revision_id=cleared.id)
    response = get_listing(conv_id, db)
    assert response.listing["secondaryColor"] == "White"
    assert "reviewed_empty_fields" not in response.listing
