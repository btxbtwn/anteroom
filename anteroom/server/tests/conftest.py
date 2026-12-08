from __future__ import annotations

import json
import os
import shutil
import tempfile
import uuid
from pathlib import Path

import pytest


def _postgres_database(worker: str) -> None:
    """Point the app at a fresh Postgres database for this worker.

    Set ``ANTEROOM_TEST_DATABASE_URL`` to a server URL (any database on it) to
    run the suite on Postgres; each xdist worker gets its own database there.
    """
    import psycopg
    from sqlalchemy.engine import make_url

    base = make_url(os.environ["ANTEROOM_TEST_DATABASE_URL"])
    name = f"anteroom_test_{worker}"
    admin = base.set(drivername="postgresql").render_as_string(hide_password=False)
    with psycopg.connect(admin, autocommit=True) as connection:
        # Roles are cluster-wide. Create the operator role before any worker's
        # migrations install grants, rather than from a later per-test fixture.
        connection.execute("""DO $$ BEGIN
            CREATE ROLE anteroom_api NOLOGIN;
            EXCEPTION WHEN duplicate_object THEN NULL; END $$""")
        connection.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        connection.execute(f'CREATE DATABASE "{name}"')
    os.environ["ANTEROOM_DATABASE_URL"] = base.set(database=name).render_as_string(hide_password=False)


def pytest_configure(config):
    """Give each test process its own data dir before anteroom.config is imported.

    Without one, a run without xdist would write into the repo's data/ folder.
    """
    config.addinivalue_line("markers", "sqlite_only(reason): needs the Mac's SQLite database file")
    config.addinivalue_line("markers", "hosted_logging: exercises hosted stderr logging installation")
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    if os.environ.get("ANTEROOM_TEST_DATABASE_URL"):
        # Timestamps are stored as UTC without a zone, and Supabase sessions run
        # in UTC. A local server (pgserver on the Mac) defaults to the host's
        # zone, which shifts every aware datetime written into those columns.
        os.environ["PGTZ"] = "UTC"
        _postgres_database(worker or "main")
        # Workers migrate fresh databases at once and queue on the shared
        # seller role; the deploy's lock timeout is tested on its own.
        os.environ.setdefault("ANTEROOM_MIGRATION_LOCK_TIMEOUT", "0")
    base = Path(os.environ.get("ANTEROOM_DATA_DIR") or tempfile.mkdtemp(prefix="anteroom-tests-"))
    worker_dir = base / (worker or "main")
    worker_dir.mkdir(parents=True, exist_ok=True)
    os.environ["ANTEROOM_DATA_DIR"] = str(worker_dir)


def pytest_collection_modifyitems(config, items):
    if not os.environ.get("ANTEROOM_TEST_DATABASE_URL"):
        return
    for item in items:
        marker = item.get_closest_marker("sqlite_only")
        if marker is not None:
            reason = marker.args[0] if marker.args else "needs the Mac's SQLite database file"
            item.add_marker(pytest.mark.skip(reason=f"SQLite only: {reason}"))


@pytest.fixture(scope="session", autouse=True)
def _no_connection_held_during_chrome_waits():
    """Fail any test whose code waits on Chrome while holding a pooled database connection."""
    from anteroom.database import engine
    from anteroom.services import chrome_wait_connections

    chrome_wait_connections.watch(engine)
    chrome_wait_connections.strict = True
    yield
    chrome_wait_connections.strict = False
    chrome_wait_connections.unwatch(engine)


@pytest.fixture(autouse=True)
def _chrome_wait_check_stays_on(_no_connection_held_during_chrome_waits):
    """A hosted app's shutdown unwatches the shared engine; watch it again for every test."""
    from anteroom.database import engine
    from anteroom.services import chrome_wait_connections

    chrome_wait_connections.watch(engine)


@pytest.fixture(autouse=True)
def _empty_photo_cache(tmp_path_factory):
    """The hosted photo and signed-URL caches live for a process; every test starts empty."""
    from anteroom.services import hosted_photo_cache, hosted_photos

    hosted_photo_cache.configure(tmp_path_factory.mktemp("photo-cache"))
    hosted_photos.reset_signed_url_cache()


@pytest.fixture(autouse=True)
def _snapshots_rebuild_at_once(monkeypatch):
    """Tests write and read a seller's data back to back; the burst limit has tests of its own."""
    from anteroom.services import hosted_read_snapshots

    monkeypatch.setattr(hosted_read_snapshots, "REBUILD_SECONDS", {})


@pytest.fixture(autouse=True)
def _no_cached_catalogs():
    """A worker's per-seller catalog copy lives for a process; every test reads its own seed."""
    from anteroom.services import seller_catalog_cache

    seller_catalog_cache.reset()


@pytest.fixture(autouse=True)
def _no_cached_analytics_inputs():
    """The analytics inputs cache lives for a process; every test starts with its own DB."""
    from anteroom.services import inventory_analytics

    with inventory_analytics._inputs_lock:
        inventory_analytics._inputs_cache.clear()


@pytest.fixture(autouse=True)
def _not_draining():
    """A hosted app's shutdown leaves the process draining; every test starts as a fresh process."""
    from anteroom.services import process_handoff

    process_handoff.reset()


@pytest.fixture(autouse=True)
def _isolate_hosted_logging(request, monkeypatch):
    """Keep hosted lifespan tests from disabling root-logger propagation for pytest's caplog."""
    import logging

    from anteroom.services import error_alerts, hosted_logging

    saved = [
        (logging.getLogger(name), logging.getLogger(name).propagate, list(logging.getLogger(name).handlers),
         logging.getLogger(name).level)
        for name in error_alerts.LOGGERS
    ]
    if request.node.get_closest_marker("hosted_logging") is None:
        monkeypatch.setattr(hosted_logging, "install", lambda: None)
    try:
        yield
    finally:
        for logger, propagate, handlers, level in saved:
            logger.propagate = propagate
            logger.handlers[:] = handlers
            logger.setLevel(level)


@pytest.fixture(scope="session")
def _endpoint_checkouts():
    """Watch every pool for connections an async route handler takes on the event loop."""
    from sqlalchemy import event
    from sqlalchemy.pool import Pool

    from loop_checkouts import EndpointCheckouts

    watcher = EndpointCheckouts()
    event.listen(Pool, "checkout", watcher.checkout)
    yield watcher
    event.remove(Pool, "checkout", watcher.checkout)


@pytest.fixture(autouse=True)
def _no_database_work_on_the_event_loop(_endpoint_checkouts):
    """Fail a test whose request ran a query on the event loop from an async route handler.

    The production counterpart is ``LoopCheckoutWarning`` in ``hosted.py``, which only logs.
    """
    _endpoint_checkouts.found.clear()
    yield
    found = dict(_endpoint_checkouts.found)
    _endpoint_checkouts.found.clear()
    assert not found, ("An async route handler took a database connection on the event loop. Make it a "
                       f"plain def, or run its database steps through database.in_worker_session: {found}")


@pytest.fixture(scope="session", autouse=True)
def _local_test_client_origin():
    """Exercise the same Host checks as the real loopback app, not testserver."""
    from unittest.mock import patch
    from starlette.testclient import TestClient

    original = TestClient.__init__
    original_websocket = TestClient.websocket_connect

    def initialize(self, *args, **kwargs):
        if len(args) < 2:
            kwargs.setdefault("base_url", "http://127.0.0.1:4318")
        original(self, *args, **kwargs)

    def websocket(self, url, *args, **kwargs):
        if url.startswith("/"):
            url = str(self.base_url.copy_with(scheme="ws")).rstrip("/") + url
        return original_websocket(self, url, *args, **kwargs)

    with patch.object(TestClient, "__init__", initialize), patch.object(TestClient, "websocket_connect", websocket):
        yield


@pytest.fixture(scope="session", autouse=True)
def _isolate_studio_settings(tmp_path_factory):
    previous = os.environ.get("ANTEROOM_DATA_DIR")
    root = tmp_path_factory.mktemp("studio-settings")
    os.environ["ANTEROOM_DATA_DIR"] = str(root)
    (root / "settings.json").write_text(json.dumps({
        "marketplaces": ["ebay", "poshmark", "mercari", "depop"],
    }) + "\n")
    # Code paths such as queue dispatch open the app's own SessionLocal. Create its
    # schema up front like app startup does, so results do not depend on test order.
    from anteroom.database import init_db

    init_db()
    yield
    if previous is None:
        os.environ.pop("ANTEROOM_DATA_DIR", None)
    else:
        os.environ["ANTEROOM_DATA_DIR"] = previous


@pytest.fixture(autouse=True)
def _fresh_sales_archive(_isolate_studio_settings):
    """Each test may seed a new inventory before its first archive read."""
    from anteroom.services.user_settings import update_settings
    from anteroom.services.vendoo_sales_archive import ARCHIVED_KEY

    update_settings(lambda settings: settings.pop(ARCHIVED_KEY, None))


@pytest.fixture(autouse=True)
def _fresh_saved_choices(_isolate_studio_settings):
    """Saved marketplace account choices belong to one test, never the next."""
    from anteroom.services import saved_choices

    saved_choices._path().unlink(missing_ok=True)


@pytest.fixture(scope="session", autouse=True)
def _no_category_fills():
    """Keep app startup from arming the category field fill.

    With it armed, a test that saves a new marketplace category through the app
    would queue a model call after the test ended. Its own tests arm it themselves.
    """
    from unittest import mock

    from anteroom.services import native_field_fill

    with mock.patch.object(native_field_fill, "start_category_fills", return_value=None):
        yield


@pytest.fixture(autouse=True)
def _fresh_browser_relays():
    """Each test starts with no hosted Chrome relays: a relay's wake-up Event belongs to the
    event loop of the test that waited on it, and another test's loop can't wait on it."""
    from anteroom.services import hosted_browser_relay

    hosted_browser_relay._relays.clear()
    yield
    hosted_browser_relay._relays.clear()


@pytest.fixture(autouse=True)
def _fresh_business_context():
    """Each test reads its own shop, never the assistant's copy from the test before."""
    from anteroom.services.business_context import invalidate_business_context

    invalidate_business_context()
    yield
    invalidate_business_context()


@pytest.fixture(autouse=True)
def _claude_signed_out(monkeypatch):
    """Keep the machine's own Claude Code login out of tests unless one opts in."""
    from anteroom.services import claude_auth

    monkeypatch.setattr(claude_auth, "claude_cli_path", lambda: None)
    claude_auth.forget_status()
    yield
    claude_auth.forget_status()


@pytest.fixture(autouse=True)
def _no_real_keychain():
    """Give every test an empty in-memory keyring instead of the login Keychain.

    The real Keychain does not trust the test interpreter, so each read pops a
    "Python wants to use anteroom" password dialog — one per read, per
    xdist worker, every time the suite runs.
    """
    import keyring

    from anteroom.memory_keyring import MemoryKeyring

    original = keyring.get_keyring()
    keyring.set_keyring(MemoryKeyring())
    yield
    keyring.set_keyring(original)


@pytest.fixture(autouse=True)
def _keychain_memory_is_pristine():
    """Leave the keychain module's in-memory state as a fresh process has it.

    A test that reads a secret without a fake keyring leaves ``_store`` set,
    and a later test's setter would flush it. ``RealKeychainIsUntouchedTest``
    checks for exactly that, and with xdist the test that leaked can be any
    test the worker ran first, so the state is reset around every test.
    """
    from anteroom.services import keychain

    def reset() -> None:
        keychain._store = None
        keychain._store_readable = False
        keychain._touched.clear()
        keychain._deleted.clear()

    reset()
    yield
    reset()


@pytest.fixture(autouse=True)
def _fresh_mercari_quote_cache():
    """Never bleed cached Mercari shipping quotes between tests."""
    from anteroom.services import mercari_form

    mercari_form.clear_quote_cache()
    yield
    mercari_form.clear_quote_cache()


@pytest.fixture(autouse=True)
def _fresh_category_leaves():
    """Never answer one test's category tree from leaves another test left in the process."""
    from anteroom.services import agent_categories

    agent_categories._leaves.clear()
    yield
    agent_categories._leaves.clear()


@pytest.fixture(scope="session")
def _migrated_template_db(tmp_path_factory):
    """Migrate one template database per xdist worker so hosted tests clone instead of re-running Alembic."""
    import sqlalchemy as sa

    from anteroom.database import engine as application_engine, make_engine
    from anteroom.services import schema_migrations

    if application_engine.dialect.name == "sqlite":
        template_path = tmp_path_factory.mktemp("migrated-sqlite-template") / "template.db"
        engine = make_engine(f"sqlite:///{template_path}")
        try:
            schema_migrations.ensure_schema(engine)
        finally:
            engine.dispose()
        yield ("sqlite", template_path)
        return

    worker = os.environ.get("PYTEST_XDIST_WORKER") or "main"
    template_name = f"anteroom_migrated_template_{worker}_{uuid.uuid4().hex[:8]}"
    admin = application_engine.execution_options(isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(sa.text(f'DROP DATABASE IF EXISTS "{template_name}" WITH (FORCE)'))
        connection.execute(sa.text(f'CREATE DATABASE "{template_name}"'))
    template_engine = make_engine(
        application_engine.url.set(database=template_name).render_as_string(hide_password=False)
    )
    try:
        schema_migrations.ensure_schema(template_engine)
    finally:
        template_engine.dispose()
    # Ensure no lingering session blocks CREATE DATABASE ... TEMPLATE in this worker.
    with admin.connect() as connection:
        connection.execute(
            sa.text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = :name AND pid <> pg_backend_pid()"
            ),
            {"name": template_name},
        )
    try:
        yield ("postgresql", template_name)
    finally:
        with admin.connect() as connection:
            connection.execute(sa.text(f'DROP DATABASE IF EXISTS "{template_name}" WITH (FORCE)'))


@pytest.fixture
def migrated_engine(tmp_path, monkeypatch, _migrated_template_db):
    """Isolated database already migrated to Alembic head (cloned from this worker's template)."""
    import sqlalchemy as sa

    from anteroom.database import engine as application_engine, make_engine
    from anteroom.services import backups

    monkeypatch.setattr(backups, "BACKUPS_DIR", str(tmp_path / "backups"))
    dialect, template = _migrated_template_db
    if dialect == "sqlite":
        target = tmp_path / "migrated.db"
        shutil.copyfile(template, target)
        engine = make_engine(f"sqlite:///{target}")
        yield engine
        engine.dispose()
        return

    name = "hosted_migrated_" + uuid.uuid4().hex
    admin = application_engine.execution_options(isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(sa.text(f'CREATE DATABASE "{name}" TEMPLATE "{template}"'))
    engine = make_engine(application_engine.url.set(database=name).render_as_string(hide_password=False))
    try:
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))
