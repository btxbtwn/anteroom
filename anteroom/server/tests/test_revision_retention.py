"""Exercise retention against the migrated schema on both database engines."""
from datetime import datetime, timedelta

from alembic import command
from sqlalchemy import Text, cast, event, func, select, text
from sqlalchemy.orm import Session

from anteroom.models.assistant import AssistantMessage, AssistantThread
from anteroom.models.automation import Automation, AutomationApproval, MarketplaceRelistLog, ScheduledPublishLog
from anteroom.models.background_task import BackgroundTask
from anteroom.models.conversation import Conversation
from anteroom.models.job import Job
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.listing_evidence import ListingCorrection
from anteroom.models.listing_quality import ListingQualityAttempt
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.services import schema_migrations
from anteroom.services.hosted_database import SellerDatabaseSession
from test_hosted_drafts import BOB
from test_seller_ownership import migration_config, migration_engine  # noqa: F401
from test_seller_sessions import USER_ID


def seed_older_copies(db: Session, revision: ListingRevision) -> list[ListingRevision]:
    """Add unlinked history behind an existing revision without changing its sale or price facts."""
    assert revision.created_at is not None
    copies = [
        ListingRevision(
            conversation_id=revision.conversation_id, user_id=revision.user_id, source="user_form",
            created_at=revision.created_at - timedelta(days=31, minutes=i),
            listing_json={**revision.listing_json, "description": f"Older description {i}"},
        )
        for i in range(24)
    ]
    db.add_all(copies)
    db.commit()
    return copies


def test_prunes_in_batches_without_reading_listing_bodies(migration_engine):  # noqa: F811
    from anteroom.repositories.revision_retention import prune_listing

    engine = migration_engine
    command.upgrade(migration_config(engine), "c7e4a9b2f108")
    schema_migrations.ensure_schema(engine)
    base = datetime(2026, 9, 1)
    with Session(engine) as db:
        db.add_all([Conversation(id="coat", user_id=USER_ID), Conversation(id="other", user_id=BOB),
                    Conversation(id="sibling", user_id=USER_ID),
                    AssistantThread(id="thread", user_id=USER_ID, title="Coat edits"),
                    Automation(id="automation", name="Draft approval", user_id=USER_ID,
                               schedule={}, filters=[], actions=[], marketplaces=["ebay"])])
        db.flush()
        for owner, item in ((USER_ID, "coat"), (BOB, "other")):
            db.add_all(
                ListingRevision(
                    id=f"{item}-{i:02}", conversation_id=item, user_id=owner, source="user_form",
                    created_at=base + timedelta(minutes=i),
                    listing_json={"title": f"Coat {i}", "description": "x" * 16384, "quantity": 2,
                                  "price": 20 if i < 10 else 30},
                )
                for i in range(70)
            )
        db.add_all([
            Listing(conversation_id="coat", user_id=USER_ID, current_revision_id="coat-69",
                    scheduled_revision_id="coat-02"),
            Listing(conversation_id="other", user_id=BOB, current_revision_id="other-69"),
            MarketplaceListing(conversation_id="coat", user_id=USER_ID, marketplace="ebay",
                               state="published", revision_id="coat-03", previous_revision_id="coat-04"),
            Job(conversation_id="coat", user_id=USER_ID, approved_revision_id="coat-05",
                listing_snapshot={}, status="completed"),
            ListingCorrection(conversation_id="coat", user_id=USER_ID, revision_id="coat-06",
                              category_path="Coats", brand="", changes={}),
            ListingRevision(id="sibling-rev", conversation_id="sibling", user_id=USER_ID,
                            parent_revision_id="coat-07", source="merge", listing_json={}),
            ListingQualityAttempt(id="attempt", conversation_id="coat", user_id=USER_ID,
                                  revision_id="coat-08", generated_revision_id="coat-11",
                                  specific_slots={"coat-17": {"0": "changed"}}),
            ScheduledPublishLog(conversation_id="coat", user_id=USER_ID, status="published",
                                revision_id="coat-12", marketplaces=["ebay"], scheduled_for=base),
            MarketplaceRelistLog(conversation_id="coat", user_id=USER_ID, marketplace="ebay",
                                 status="completed", price_revision_id="coat-13", original_revision_id="coat-14"),
            BackgroundTask(conversation_id="coat", user_id=USER_ID, kind="generate", status="completed",
                           payload={"revision_id": "coat-15"}),
            AutomationApproval(conversation_id="coat", user_id=USER_ID, automation_id="automation",
                               revision_id="coat-16", marketplaces=["ebay"]),
            AssistantMessage(thread_id="thread", user_id=USER_ID, role="assistant", text="Edit coat",
                             changes={"status": "proposed", "items": [{"revision_id": "coat-18"}]}),
        ])
        db.commit()

    def measure():
        with Session(engine) as db:
            return db.execute(
                select(func.count(ListingRevision.id), func.sum(func.length(cast(ListingRevision.listing_json, Text))))
                .where(ListingRevision.conversation_id == "coat")
            ).one()

    before = measure()
    statements = []

    def capture(_conn, _cursor, statement, *_args):
        statements.append(statement)

    def prune(item, owner=USER_ID):
        session = (SellerDatabaseSession(bind=engine, user_id=USER_ID)
                   if engine.dialect.name == "postgresql" else Session(engine))
        with session as db:
            deleted = prune_listing(db, owner, item)
            db.commit()
            return deleted

    event.listen(engine, "before_cursor_execute", capture)
    try:
        assert prune("other") == 0
        if engine.dialect.name == "postgresql":
            assert prune("other", owner=BOB) == 0
            with Session(engine) as locked:
                locked.execute(select(Conversation.id).where(Conversation.id == "coat").with_for_update())
                assert prune("coat") == 0
        with Session(engine) as db:
            job = db.scalar(select(Job).where(Job.approved_revision_id == "coat-05"))
            assert job is not None
            job.status = "dispatched"
            db.commit()
            assert prune("coat") == 0
            job.status = "completed"
            db.commit()
        assert prune("coat") == 25
        assert prune("coat") == 6
        assert prune("coat") == 0
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert all("listing_json" not in sql for sql in statements)
    with Session(engine) as db:
        ids = set(db.scalars(select(ListingRevision.id).where(ListingRevision.conversation_id == "coat")))
        assert ids == {
            *(f"coat-{i:02}" for i in (0, *range(2, 19))),
            *(f"coat-{i:02}" for i in range(49, 70)),
        }
        assert db.scalar(select(func.count(ListingRevision.id)).where(ListingRevision.user_id == BOB)) == 70
    after = measure()
    print(f"Seeded {engine.dialect.name}: {before[0]} → {after[0]} rows, {before[1]} → {after[1]} JSON bytes")

    if engine.dialect.name == "postgresql":
        from anteroom.services.hosted_revision_retention import _owners

        assert _owners(engine, "") == sorted((USER_ID, BOB))
        assert _owners(engine, min(USER_ID, BOB)) == [max(USER_ID, BOB)]
        with engine.connect() as conn:
            assert conn.scalar(text(
                "SELECT has_function_privilege('anteroom_api',"
                " 'anteroom_private.revision_retention_owners(text)', 'EXECUTE')"
            ))
            assert not conn.scalar(text(
                "SELECT has_function_privilege('anteroom_seller',"
                " 'anteroom_private.revision_retention_owners(text)', 'EXECUTE')"
            ))
