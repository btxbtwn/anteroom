"""The hosted change feed other devices follow through Supabase Realtime."""
from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from test_seller_ownership import migration_config, migration_engine  # noqa: F401
from anteroom.models.conversation import Conversation, Message
from anteroom.models.seller_change import TOPIC_BY_TABLE, SellerChange
from anteroom.models.user_preference import UserPreference
from anteroom.services import schema_migrations
from anteroom.services.hosted_database import SellerDatabaseSession
# Loaded at app start: its first import inside a commit's after_commit hook
# would register Session listeners while SQLAlchemy is iterating them.
import anteroom.services.native_marketplaces  # noqa: F401, E402

ALICE = str(uuid.uuid4())
BOB = str(uuid.uuid4())


def test_every_seller_table_names_its_topic():
    from anteroom.database import Base, load_models

    load_models()
    seller_tables = {table.name for table in Base.metadata.tables.values() if "user_id" in table.c}
    assert seller_tables == set(TOPIC_BY_TABLE)


@pytest.fixture
def feed_engine(migration_engine):  # noqa: F811 — imported pytest fixture
    if migration_engine.dialect.name != "postgresql":
        pytest.skip("The change feed is written by hosted PostgreSQL sessions")
    # Supabase's client role exists before Anteroom's migrations run.
    with migration_engine.begin() as connection:
        for role in ("authenticated", "anon"):
            connection.execute(text(f"DO $$ BEGIN CREATE ROLE {role} NOLOGIN; "
                                    "EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL; END $$"))
    schema_migrations.ensure_schema(migration_engine)
    return migration_engine


def feed(engine):
    with Session(engine) as db:
        return {(row.user_id, row.topic) for row in db.scalars(select(SellerChange))}


def test_a_sellers_write_announces_only_its_topics_for_that_seller(feed_engine):
    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        db.add(Conversation(id="coat", title="Coat"))
        db.commit()
    assert feed(feed_engine) == {(ALICE, "listings")}

    with SellerDatabaseSession(bind=feed_engine, user_id=BOB) as db:
        db.add(UserPreference(key="settings", value={"theme": "dark"}))
        db.add(Conversation(id="bob-coat", title="Coat"))
        db.flush()
        db.add(Message(id="bob-message", conversation_id="bob-coat", role="user", text="hi"))
        db.commit()
    assert feed(feed_engine) == {(ALICE, "listings"), (BOB, "listings"), (BOB, "settings")}


def test_changes_announce_at_commit_and_not_after_rollback(feed_engine):
    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        db.add(Conversation(id="coat", title="Coat"))
        db.commit()
        first = db.scalar(select(SellerChange.changed_at))
        db.get(Conversation, "coat").title = "Wool coat"
        db.flush()
        db.rollback()
        db.get(Conversation, "coat")  # a read alone announces nothing
        db.commit()
        assert db.scalar(select(SellerChange.changed_at)) == first
        # Statements outside the unit of work announce too.
        db.execute(update(Conversation).where(Conversation.id == "coat").values(title="Edited"))
        db.commit()
        assert db.scalar(select(SellerChange.changed_at)) > first
    assert feed(feed_engine) == {(ALICE, "listings")}


def test_background_workers_announce_through_the_seller_context(feed_engine, monkeypatch):
    from anteroom.services import hosted_context

    monkeypatch.setattr("anteroom.database.engine", feed_engine)
    context = hosted_context.for_seller(ALICE)
    context.settings.write({"theme": "dark"})
    assert feed(feed_engine) == {(ALICE, "settings")}


def subscriber_rows(engine, user, statement, **claims):
    with engine.begin() as connection:
        connection.execute(text("SET LOCAL ROLE authenticated"))
        connection.execute(text("SELECT set_config('request.jwt.claims', :claims, true)"),
                           {"claims": json.dumps({"sub": user, "role": "authenticated", **claims})})
        return connection.execute(text(statement)).all()


def test_a_subscriber_reads_only_its_own_feed_and_no_seller_data(feed_engine):
    for user in (ALICE, BOB):
        with SellerDatabaseSession(bind=feed_engine, user_id=user) as db:
            db.add(Conversation(id=f"coat-{user}", title="Private title"))
            db.commit()
    assert subscriber_rows(feed_engine, ALICE, "SELECT user_id, topic FROM seller_changes") == [(ALICE, "listings")]
    assert subscriber_rows(feed_engine, BOB, "SELECT user_id, topic FROM seller_changes") == [(BOB, "listings")]
    # Supabase grants its client roles every new public table by default;
    # row security alone must keep a subscriber out of seller data.
    from anteroom.database import Base

    seller_tables = [table.name for table in Base.metadata.tables.values()
                     if "user_id" in table.c and table.name != "seller_changes"]
    with feed_engine.begin() as connection:
        for table in seller_tables:
            connection.execute(text(f'GRANT SELECT ON "{table}" TO authenticated'))
    for table in seller_tables:
        assert subscriber_rows(feed_engine, ALICE, f'SELECT * FROM "{table}"') == [], table
    for statement in ("INSERT INTO seller_changes (user_id, topic, changed_at) VALUES (:me, 'listings', now())",
                      "UPDATE seller_changes SET changed_at = now()",
                      "DELETE FROM seller_changes"):
        with pytest.raises(DBAPIError), feed_engine.begin() as connection:
            connection.execute(text("SET LOCAL ROLE authenticated"))
            connection.execute(text("SELECT set_config('request.jwt.claims', :claims, true)"),
                               {"claims": json.dumps({"sub": ALICE})})
            connection.execute(text(statement), {"me": ALICE})


def broadcasts(engine):
    with engine.connect() as connection:
        return connection.execute(text(
            "SELECT topic, event, payload ->> 'topic', private, extension FROM realtime.messages ORDER BY inserted_at, topic"
        )).all()


def test_a_committed_change_is_broadcast_once_on_the_sellers_private_channel(feed_engine):
    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        db.add(Conversation(id="coat", title="Coat"))
        db.commit()
        db.get(Conversation, "coat").title = "Wool coat"
        db.flush()
        db.rollback()  # a rolled-back change announces nothing
        db.get(Conversation, "coat").title = "Edited"
        db.commit()
    channel = f"seller-changes:{ALICE}"
    assert broadcasts(feed_engine) == [(channel, "change", "listings", True, "broadcast")] * 2


def joinable(engine, user, channel, **claims):
    """Whether Realtime would let this signed-in seller join the private channel.

    Realtime's own check: an admin writes a probe message on the channel, then
    the seller's session tries to read it back with realtime.topic set."""
    with engine.begin() as connection:
        probe = connection.scalar(text(
            "INSERT INTO realtime.messages (topic, extension, event, payload, private) "
            "VALUES (:channel, 'broadcast', 'probe', '{}', true) RETURNING id"), {"channel": channel})
        connection.execute(text("SET LOCAL ROLE authenticated"))
        connection.execute(text("SELECT set_config('request.jwt.claims', :claims, true), "
                                "set_config('realtime.topic', :channel, true)"),
                           {"claims": json.dumps({"sub": user, "role": "authenticated", **claims}), "channel": channel})
        readable = connection.scalar(text("SELECT count(*) FROM realtime.messages WHERE id = :id"), {"id": probe})
        connection.execute(text("RESET ROLE"))
        connection.execute(text("DELETE FROM realtime.messages WHERE id = :id"), {"id": probe})
        return readable == 1


def visible_channels(engine, user):
    with engine.begin() as connection:
        connection.execute(text("SET LOCAL ROLE authenticated"))
        connection.execute(text("SELECT set_config('request.jwt.claims', :claims, true), "
                                "set_config('realtime.topic', :channel, true)"),
                           {"claims": json.dumps({"sub": user}), "channel": f"seller-changes:{user}"})
        return set(connection.scalars(text("SELECT topic FROM realtime.messages")))


def test_a_seller_may_receive_only_its_own_channel_and_never_send(feed_engine):
    for user in (ALICE, BOB):
        with SellerDatabaseSession(bind=feed_engine, user_id=user) as db:
            db.add(Conversation(id=f"coat-{user}", title="Coat"))
            db.commit()
    assert joinable(feed_engine, ALICE, f"seller-changes:{ALICE}")
    assert not joinable(feed_engine, ALICE, f"seller-changes:{BOB}")
    assert not joinable(feed_engine, BOB, f"seller-changes:{ALICE}")
    # Joined to its own channel, a session still reads only that channel's messages.
    assert visible_channels(feed_engine, ALICE) == {f"seller-changes:{ALICE}"}
    with pytest.raises(DBAPIError), feed_engine.begin() as connection:
        connection.execute(text("SET LOCAL ROLE authenticated"))
        connection.execute(text("SELECT set_config('request.jwt.claims', :claims, true), "
                                "set_config('realtime.topic', :channel, true)"),
                           {"claims": json.dumps({"sub": ALICE}), "channel": f"seller-changes:{ALICE}"})
        connection.execute(text("INSERT INTO realtime.messages (topic, extension, event, payload, private) "
                                "VALUES (:channel, 'broadcast', 'change', '{}', true)"),
                           {"channel": f"seller-changes:{ALICE}"})


def test_a_connected_apps_token_cannot_follow_the_sellers_feed(feed_engine):
    """Claude, ChatGPT or Gemini reach Anteroom only through /api/mcp."""
    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        db.add(Conversation(id="coat", title="Coat"))
        db.commit()
    app = {"client_id": str(uuid.uuid4())}
    assert subscriber_rows(feed_engine, ALICE, "SELECT topic FROM seller_changes") == [("listings",)]
    assert subscriber_rows(feed_engine, ALICE, "SELECT topic FROM seller_changes", **app) == []
    assert joinable(feed_engine, ALICE, f"seller-changes:{ALICE}")
    assert not joinable(feed_engine, ALICE, f"seller-changes:{ALICE}", **app)


# Until 2026-12-20: iPhone builds from before Broadcast still follow the table
# through Postgres Changes (see revision 26c67b32452c).
def test_the_feed_is_published_to_realtime(feed_engine):
    with feed_engine.connect() as connection:
        assert connection.scalar(text(
            "SELECT count(*) FROM pg_publication_tables WHERE pubname = 'supabase_realtime' "
            "AND tablename = 'seller_changes'")) == 1


def test_previous_release_upgrades_to_the_feed(engine_at_revision):
    from alembic import command

    engine = engine_at_revision("3b9d6f2a1c47")
    config = migration_config(engine)
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO conversations (id, title) VALUES ('before-feed', 'Coat')"))
    command.upgrade(config, "head")
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT title FROM conversations WHERE id = 'before-feed'")) == "Coat"
        assert connection.scalar(text("SELECT count(*) FROM seller_changes")) == 0


def test_reading_a_committed_row_does_not_take_a_pooled_connection_back(feed_engine):
    # Generation commits a message, then reads its id and waits minutes on a
    # provider. An expired read there kept a connection out of the five-slot
    # Supabase pool for the whole wait, and a few drafts starved every request.
    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        message = Message(id="held", conversation_id="coat", role="user", text="hi")
        db.add(Conversation(id="coat", title="Coat"))
        db.flush()
        db.add(message)
        db.commit()
        assert message.id == "held" and message.text == "hi"
        assert not db.in_transaction()


def test_a_stamp_alone_announces_nothing_and_a_seller_visible_change_still_does(feed_engine):
    """A timed check's last-used and last-seen stamps are not changes to any screen (#2496)."""
    from datetime import UTC, datetime, timedelta

    from anteroom.models.cloud_session import CloudMarketplaceSession
    from anteroom.models.marketplace_sale import MarketplaceSale

    def changed_at(topic):
        with Session(feed_engine) as db:
            return db.scalar(select(SellerChange.changed_at).where(SellerChange.user_id == ALICE, SellerChange.topic == topic))

    later = datetime.now(UTC) + timedelta(minutes=1)
    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        db.add(CloudMarketplaceSession(id="posh", marketplace="poshmark", state="connected"))
        db.add(MarketplaceSale(id="sale", marketplace="depop", order_id="o", line_id="l",
                               financials={"currency": "USD", "item_revenue": "40.00", "updated_at": "a", "order_basis": "b"}))
        db.commit()
    settings, sales = changed_at("settings"), changed_at("sales")

    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        db.get(CloudMarketplaceSession, "posh").last_used_at = later
        sale = db.get(MarketplaceSale, "sale")
        sale.order_observed_at = later.replace(tzinfo=None)
        sale.financials = {**sale.financials, "updated_at": "c", "order_basis": "d"}
        db.commit()
    assert (changed_at("settings"), changed_at("sales")) == (settings, sales)

    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        db.get(CloudMarketplaceSession, "posh").state = "expired"
        db.commit()
    assert changed_at("settings") > settings
    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        sale = db.get(MarketplaceSale, "sale")
        sale.financials = {**sale.financials, "item_revenue": "35.00", "updated_at": "e"}
        db.commit()
    assert changed_at("sales") > sales
    sales = changed_at("sales")
    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        db.get(MarketplaceSale, "sale").order_status = "cancelled"
        db.commit()
    assert changed_at("sales") > sales


def test_job_events_and_intermediate_revisions_do_not_broadcast_whole_shop_changes(feed_engine):
    """Progress events, schema-only saves, and leased intermediate generation steps stay quiet (#2651)."""
    from collections import Counter
    from datetime import UTC, datetime, timedelta

    from anteroom.models.background_task import BackgroundTask
    from anteroom.models.job import Job, JobEvent
    from anteroom.models.listing_promotion import ListingPromotion
    from anteroom.models.promotion_automation import PromotionAutomation, PromotionRun
    from anteroom.services import listing_persistence, native_contract, promotion_automations

    def changed_at(topic):
        with Session(feed_engine) as db:
            return db.scalar(select(SellerChange.changed_at).where(SellerChange.user_id == ALICE, SellerChange.topic == topic))

    # 1. JobEvent writes do not announce "jobs"; Job writes still do.
    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        db.add(Conversation(id="coat", title="Coat"))
        db.flush()
        db.add(Job(id="job-1", conversation_id="coat", approved_revision_id="", listing_snapshot={}, status="dispatched", current_step="send"))
        db.commit()
    jobs_at = changed_at("jobs")
    assert jobs_at is not None

    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        db.add(JobEvent(id="ev-1", job_id="job-1", sequence=1, event_type="native_progress", step="send", payload={"label": "Working"}))
        db.commit()
    assert changed_at("jobs") == jobs_at

    # 2. Foreground native_schema saves that advance current_revision_id announce `listings`
    # so other open editors stay in sync; leased generation steps (including native_schema) stay quiet.
    base_listing = {"title": "Wool Coat", "price": 50, "category_path": "Women > Coats"}
    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        first_rev = listing_persistence.save_revision(db, "coat", base_listing, "user_form")
        assert "quiet_changes" not in db.info
    listings_at = changed_at("listings")
    assert listings_at is not None

    schema_only = {**base_listing, native_contract.KEY: {"poshmark": {"fields": [{"key": "brand"}]}}}
    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        rev = listing_persistence.save_revision(
            db, "coat", schema_only, "native_schema", parent_revision_id=first_rev.id, expected_revision_id=first_rev.id,
        )
        assert "quiet_changes" not in db.info
    assert changed_at("listings") > listings_at

    # During an active background generation lease, intermediate steps (including native_schema) stay quiet.
    lease_token = "lease-token-1"
    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        db.add(BackgroundTask(
            id="task-1", conversation_id="coat", kind="generate", status="running",
            payload={}, lease_token=lease_token, leased_until=datetime.now(UTC) + timedelta(minutes=5),
        ))
        db.commit()
    listings_at = changed_at("listings")

    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        db.info["background_lease"] = ("task-1", lease_token)
        from anteroom.repositories.queries import ConversationRepo
        ConversationRepo(db).add_message("coat", "assistant", "Analyzing photos...")
        for src, next_price in (("category_analysis", 50), ("native_schema", 50), ("model", 51), ("native_categories", 52), ("native_fields", 53)):
            rev = listing_persistence.save_revision(
                db, "coat", {**schema_only, "price": next_price}, src,
                parent_revision_id=rev.id, expected_revision_id=rev.id,
            )
            assert "quiet_changes" not in db.info
    assert changed_at("listings") == listings_at

    # Terminal completion of the leased task announces `listings` once.
    from anteroom.services import background_tasks, service_context

    def _leased_session():
        s = SellerDatabaseSession(bind=feed_engine, user_id=ALICE)
        s.info["background_lease"] = ("task-1", lease_token)
        return s

    ctx = service_context.ServiceContext(
        seller_id=ALICE, session_factory=_leased_session,
        settings=None, secrets=None, photos=None,  # type: ignore[arg-type]
    )
    with service_context.use(ctx):
        background_tasks.finish("task-1", lease_token)
    assert changed_at("listings") > listings_at
    listings_at = changed_at("listings")

    # A normal user_form edit still announces immediately.
    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        listing_persistence.save_revision(
            db, "coat", {**schema_only, "price": 60}, "user_form",
            parent_revision_id=rev.id, expected_revision_id=rev.id,
        )
        assert "quiet_changes" not in db.info
    assert changed_at("listings") > listings_at

    # 3. Routine per-item promotion automation writes and empty rounds stay quiet; real sends/pauses announce.
    now = datetime.now(UTC).replace(tzinfo=None)
    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        db.add(PromotionAutomation(
            id="auto-1", marketplace="poshmark", action="offer", name="Poshmark offers",
            enabled=True, discount_percent=10, next_run_at=now - timedelta(minutes=1),
        ))
        db.commit()
    auto_at = changed_at("promotions")
    assert auto_at is not None

    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        started = promotion_automations._begin_round(db, "auto-1", now, None, None)
        assert started is not None
        assert "quiet_changes" not in db.info
    assert changed_at("promotions") == auto_at

    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        skipped = ListingPromotion(
            batch_id="b1", conversation_id="coat", marketplace="poshmark", action="offer",
            listing_id="p1", title="Coat", automation_id="auto-1", state="skipped",
            expires_at=now + timedelta(minutes=10),
        )
        promotion_automations._record_review_failure(db, skipped, "auto-1", None)
        preview = ListingPromotion(
            batch_id="b1", conversation_id="coat", marketplace="poshmark", action="offer",
            listing_id="p2", title="Coat", automation_id="auto-1", state="preview",
            expires_at=now + timedelta(minutes=10),
        )
        send_id = promotion_automations._save_preview_send(db, preview)
        promotion_automations._mark_send_skipped(db, send_id, promotion_automations.PromotionError(409, "no likers"))
        assert "quiet_changes" not in db.info
    # Per-item preview/skip writes and round start did not broadcast "promotions".
    assert changed_at("promotions") == auto_at

    # An empty round (zero items processed, no stop note) stays quiet too.
    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        promotion_automations._finish_round(db, started.run_id, Counter(), None, Counter())
        assert "quiet_changes" not in db.info
    assert changed_at("promotions") == auto_at
    # So does a round that only passed over listings still waiting for a like (#2780).
    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        waiting = PromotionRun(automation_id="auto-1", started_at=now)
        db.info["quiet_changes"] = True
        db.add(waiting)
        db.commit()
        db.info.pop("quiet_changes", None)
        promotion_automations._finish_round(
            db, waiting.id, Counter(skipped=300), None,
            Counter({promotion_automations.WAITING_FOR_LIKES: 290, promotion_automations.HELD_AFTER_REFUSAL: 10}),
        )
    assert changed_at("promotions") == auto_at
    jobs_at = changed_at("jobs")

    # A round that actually acted on items announces once when it finishes,
    # including `jobs`, so a seller action waiting on the queue is released.
    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        run2 = PromotionRun(automation_id="auto-1", started_at=now)
        db.info["quiet_changes"] = True
        db.add(run2)
        db.commit()
        db.info.pop("quiet_changes", None)
        promotion_automations._finish_round(db, run2.id, Counter(sent=1), None, Counter())
    assert changed_at("promotions") > auto_at
    assert changed_at("jobs") > jobs_at


def test_sweeping_an_interrupted_background_task_announces_listings(feed_engine):
    """A worker that dies mid-task never finishes it; the claim sweep announces instead (#2651)."""
    from datetime import UTC, datetime, timedelta

    from anteroom.models.background_task import BackgroundTask
    from anteroom.services import background_tasks, listing_persistence

    def changed_at(user):
        with Session(feed_engine) as db:
            return db.scalar(select(SellerChange.changed_at).where(
                SellerChange.user_id == user, SellerChange.topic == "listings"))

    lease_token = str(uuid.uuid4())
    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        db.add(Conversation(id="coat", title="Coat", status="in_progress"))
        db.flush()
        db.add(BackgroundTask(
            id="task-1", conversation_id="coat", kind="generate", status="running",
            payload={}, lease_token=lease_token, leased_until=datetime.now(UTC) + timedelta(minutes=5),
        ))
        db.commit()
    with SellerDatabaseSession(bind=feed_engine, user_id=BOB) as db:
        db.add(Conversation(id="bob-coat", title="Coat"))
        db.commit()
    alice_at, bob_at = changed_at(ALICE), changed_at(BOB)

    # The leased generation saves a revision quietly, then its worker dies.
    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        db.info["background_lease"] = ("task-1", lease_token)
        listing_persistence.save_revision(db, "coat", {"title": "Wool Coat", "price": 50}, "model")
    assert changed_at(ALICE) == alice_at
    with feed_engine.begin() as connection:
        connection.execute(text("UPDATE background_tasks SET leased_until = now() - interval '1 minute' "
                                "WHERE id = 'task-1'"))

    assert background_tasks.claim(feed_engine) is None
    assert changed_at(ALICE) > alice_at
    assert changed_at(BOB) == bob_at
    with Session(feed_engine) as db:
        assert db.get(BackgroundTask, "task-1").status == "failed"
        assert db.get(Conversation, "coat").status == "draft"


def test_savepoint_commit_defers_seller_changes_until_outer_commit(feed_engine):
    """Releasing a savepoint must not upsert/lock seller_changes until the outer transaction commits."""
    from sqlalchemy import event

    upserts: list[str] = []

    def record_upsert(_conn, _cursor, statement, *_args):
        if "INSERT INTO seller_changes" in statement:
            upserts.append(statement)

    event.listen(feed_engine, "before_cursor_execute", record_upsert)
    try:
        with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
            with db.begin_nested():
                db.add(Conversation(id="sp-coat-1", title="Coat 1"))
            assert upserts == [], "Releasing a savepoint must not write seller_changes yet"
            assert db.scalar(select(SellerChange)) is None

            with db.begin_nested():
                db.add(UserPreference(key="sp-pref", value={"k": 1}))
            assert upserts == [], "A second savepoint must still defer seller_changes writes"
            assert db.scalar(select(SellerChange)) is None

            db.commit()
    finally:
        event.remove(feed_engine, "before_cursor_execute", record_upsert)

    assert len(upserts) == 1
    assert feed(feed_engine) == {(ALICE, "listings"), (ALICE, "settings")}


def test_savepoint_and_outer_rollbacks_discard_deferred_seller_changes(feed_engine):
    """Rolled-back savepoints drop only their own topics; outer rollback clears all deferred topics."""
    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        with db.begin_nested():
            db.add(Conversation(id="sp-keep", title="Keep"))
        try:
            with db.begin_nested():
                db.add(UserPreference(key="sp-drop", value={"k": 1}))
                db.flush()
                raise RuntimeError("rollback savepoint")
        except RuntimeError:
            pass
        db.commit()
    assert feed(feed_engine) == {(ALICE, "listings")}

    # A rolled-back savepoint when the outer transaction wrote nothing publishes nothing.
    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        try:
            with db.begin_nested():
                db.add(UserPreference(key="sp-only-drop", value={"k": 2}))
                db.flush()
                raise RuntimeError("rollback savepoint")
        except RuntimeError:
            pass
        db.commit()
    assert feed(feed_engine) == {(ALICE, "listings")}

    # Rolling back the outer transaction clears deferred topics from committed savepoints
    # so a subsequent commit on the same session does not publish them.
    with SellerDatabaseSession(bind=feed_engine, user_id=ALICE) as db:
        with db.begin_nested():
            db.add(UserPreference(key="sp-outer-drop", value={"k": 3}))
        db.rollback()
        db.get(Conversation, "sp-keep")  # read-only transaction
        db.commit()
    assert feed(feed_engine) == {(ALICE, "listings")}
