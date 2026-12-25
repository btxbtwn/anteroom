from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

import pytest


def _migrations_fingerprint() -> str:
    """Short content hash of all Alembic migration scripts so cached SQLite templates auto-invalidate."""
    migrations_dir = Path(__file__).resolve().parents[1] / "anteroom" / "migrations"
    digest = hashlib.sha256()
    if migrations_dir.is_dir():
        for path in sorted(migrations_dir.rglob("*")):
            if not path.is_file() or path.suffix not in {".py", ".ini", ".mako"}:
                continue
            digest.update(path.relative_to(migrations_dir).as_posix().encode())
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
    return digest.hexdigest()[:16]


def _test_run_uid() -> str:
    """Stable short identifier shared across the controller and all xdist workers."""
    raw = (
        os.environ.get("ANTEROOM_TEST_RUN_UID")
        or os.environ.get("PYTEST_XDIST_TESTRUNUID")
        or f"pid{os.getpid()}"
    )
    return hashlib.sha256(raw.encode()).hexdigest()[:12]


def _postgres_database(worker: str, *, create: bool = True) -> None:
    """Point the app at a fresh Postgres database for this worker.

    Set ``ANTEROOM_TEST_DATABASE_URL`` to a server URL (any database on it) to
    run the suite on Postgres; each xdist worker gets its own database there.
    """
    from sqlalchemy.engine import make_url

    base = make_url(os.environ["ANTEROOM_TEST_DATABASE_URL"])
    name = f"anteroom_test_{worker}"
    if create:
        import psycopg

        admin = base.set(drivername="postgresql").render_as_string(hide_password=False)
        with psycopg.connect(admin, autocommit=True) as connection:
            # Roles are cluster-wide. Create the operator role before any worker's
            # migrations install grants, rather than from a later per-test fixture.
            connection.execute("""DO $$ BEGIN
                CREATE ROLE anteroom_api NOLOGIN;
                EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL; END $$""")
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
    if worker is None:
        # Set before xdist spawns workers so controller and every worker share one template namespace.
        os.environ.setdefault("ANTEROOM_TEST_RUN_UID", uuid.uuid4().hex[:12])
    if os.environ.get("ANTEROOM_TEST_DATABASE_URL"):
        # Timestamps are stored as UTC without a zone, and Supabase sessions run
        # in UTC. A local server (pgserver on the Mac) defaults to the host's
        # zone, which shifts every aware datetime written into those columns.
        os.environ["PGTZ"] = "UTC"
        # Skip creating/dropping a database when only collecting node IDs (e.g. pg_timing_seed).
        _postgres_database(worker or "main", create=not config.option.collectonly)
        # Workers migrate fresh databases at once and queue on the shared
        # seller role; the deploy's lock timeout is tested on its own.
        os.environ.setdefault("ANTEROOM_MIGRATION_LOCK_TIMEOUT", "0")
    else:
        # An inherited app URL must never direct fixture writes outside the worker directory.
        os.environ.pop("ANTEROOM_DATABASE_URL", None)
    base = Path(os.environ.get("ANTEROOM_DATA_DIR") or tempfile.mkdtemp(prefix="anteroom-tests-"))
    worker_dir = base / (worker or "main")
    worker_dir.mkdir(parents=True, exist_ok=True)
    os.environ["ANTEROOM_DATA_DIR"] = str(worker_dir)


def pytest_sessionfinish(session, exitstatus):
    """Drop shared per-revision Postgres template DBs once all workers finish."""
    if hasattr(session.config, "workerinput") or session.config.option.collectonly:
        return
    raw_url = os.environ.get("ANTEROOM_TEST_DATABASE_URL")
    if not raw_url:
        return
    import psycopg
    from psycopg import sql
    from sqlalchemy.engine import make_url

    uid = _test_run_uid()
    admin = make_url(raw_url).set(drivername="postgresql").render_as_string(hide_password=False)
    try:
        with psycopg.connect(admin, autocommit=True, connect_timeout=5) as connection:
            rows = connection.execute(
                "SELECT datname FROM pg_database WHERE datname LIKE %s OR datname LIKE %s",
                (f"anteroom_tpl_{uid}_%", f"anteroom_wtpl_%_{uid}"),
            ).fetchall()
            for (dbname,) in rows:
                connection.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(dbname)))
    except Exception:
        pass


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
    mod = sys.modules.get("anteroom.services.seller_catalog_cache")
    if mod is not None:
        mod.reset()
    yield
    mod = sys.modules.get("anteroom.services.seller_catalog_cache")
    if mod is not None:
        mod.reset()


@pytest.fixture(autouse=True)
def _no_cached_analytics_inputs():
    """The analytics inputs cache lives for a process; every test starts with its own DB."""
    def _clear() -> None:
        mod = sys.modules.get("anteroom.services.inventory_analytics")
        if mod is not None:
            with mod._inputs_lock:
                mod._inputs_cache.clear()

    _clear()
    yield
    _clear()


@pytest.fixture(autouse=True)
def _not_draining():
    """A hosted app's shutdown leaves the process draining; every test starts as a fresh process."""
    mod = sys.modules.get("anteroom.services.process_handoff")
    if mod is not None:
        mod.reset()
    yield
    mod = sys.modules.get("anteroom.services.process_handoff")
    if mod is not None:
        mod.reset()


@pytest.fixture(autouse=True)
def _isolate_hosted_logging(request, monkeypatch):
    """Keep hosted lifespan tests from disabling root-logger propagation for pytest's caplog."""
    import logging

    from anteroom.services import error_alerts, hosted_logging, mcp_audit

    saved = [
        (logging.getLogger(name), logging.getLogger(name).propagate, list(logging.getLogger(name).handlers),
         logging.getLogger(name).level)
        for name in (*error_alerts.LOGGERS, mcp_audit.AUDIT_LOGGER_NAME)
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
def _isolate_studio_settings(tmp_path_factory, _revision_templates):
    previous = os.environ.get("ANTEROOM_DATA_DIR")
    root = tmp_path_factory.mktemp("studio-settings")
    os.environ["ANTEROOM_DATA_DIR"] = str(root)
    (root / "settings.json").write_text(json.dumps({
        "marketplaces": ["ebay", "poshmark", "mercari", "depop"],
    }) + "\n")
    # Code paths such as queue dispatch open the app's own SessionLocal. Create its
    # schema up front like app startup does, so results do not depend on test order.
    from anteroom.database import engine as app_engine, init_db, load_models

    if app_engine.dialect.name == "postgresql" and os.environ.get("ANTEROOM_TEST_DATABASE_URL"):
        # Clone this worker's default database from the shared head template
        # instead of replaying all migrations concurrently on every worker.
        load_models()
        app_engine.dispose()
        _revision_templates.pg_reset_database_from_head(app_engine.url.database)
    elif app_engine.dialect.name == "sqlite" and app_engine.url.database and app_engine.url.database != ":memory:":
        # Copy the pre-migrated SQLite head template instead of replaying 100+
        # Alembic revisions on every pytest startup and xdist worker.
        load_models()
        app_engine.dispose()
        _revision_templates.seed_sqlite(Path(app_engine.url.database))
    else:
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


@pytest.fixture(autouse=True)
def _fresh_mcp_rate_limiter():
    """Never bleed per-seller MCP rate-limit buckets between tests sharing the desktop app."""
    def _reset() -> None:
        main_mod = sys.modules.get("anteroom.main")
        if main_mod is not None:
            from anteroom.services import mcp_limits

            mcp_limits.reset_app_limiter(main_mod.app)

    _reset()
    yield
    _reset()


def _make_test_engine(url: str):
    """Create a test engine: pooled on Postgres to avoid per-query connect + RLS check churn."""
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url
    from sqlalchemy.pool import QueuePool

    from anteroom.database import POSTGRES_NETWORK_DEADLINES, database_url, make_engine

    normalized = database_url(url)
    if make_url(normalized).get_backend_name() == "sqlite":
        return make_engine(normalized)
    return create_engine(
        normalized,
        poolclass=QueuePool,
        pool_size=2,
        max_overflow=10,
        connect_args={**POSTGRES_NETWORK_DEADLINES, "prepare_threshold": None},
        echo=False,
        hide_parameters=True,
    )


class _RevisionTemplateCache:
    """Session-scoped incremental template database cache by Alembic revision.

    Shares templates across workers (and SQLite runs in this checkout), upgrading from the
    nearest valid cached ancestor so historical migration tests clone in ~100ms
    instead of replaying 100+ revisions from scratch.
    """

    def __init__(self, sqlite_dir: Path):
        self._sqlite_dir = sqlite_dir
        self._sqlite: dict[str, Path] = {}
        self._worker = os.environ.get("PYTEST_XDIST_WORKER") or "main"
        self._uid = _test_run_uid()
        self._worker_head_tpl: str | None = None
        self._admin_engine = None

    def _pg_admin(self):
        if self._admin_engine is None:
            from sqlalchemy import create_engine
            from sqlalchemy.pool import NullPool

            from anteroom.database import POSTGRES_NETWORK_DEADLINES, database_url, engine as application_engine

            raw = os.environ.get("ANTEROOM_TEST_DATABASE_URL") or application_engine.url.render_as_string(hide_password=False)
            self._admin_engine = create_engine(
                database_url(raw),
                poolclass=NullPool,
                isolation_level="AUTOCOMMIT",
                connect_args={**POSTGRES_NETWORK_DEADLINES, "prepare_threshold": None},
            )
        return self._admin_engine

    def pg_reset_database_from_head(self, dbname: str) -> None:
        import sqlalchemy as sa

        shared_head = self.pg_ensure_template("head")
        admin = self._pg_admin()
        with admin.connect() as connection:
            connection.execute(sa.text(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)'))
        self._pg_clone_locked(admin, shared_head, dbname)

    @staticmethod
    def _resolve_revision(target: str) -> str:
        from anteroom.services import schema_migrations

        if target == "head":
            return schema_migrations.head_revision()
        sd = schema_migrations.script_directory()
        rev = next(sd.iterate_revisions(target, "base"), None)
        if rev is None:
            raise ValueError(f"Unknown Alembic revision: {target}")
        return rev.revision

    @staticmethod
    def _best_ancestor(target_id: str, available_ids: set[str]) -> str | None:
        from anteroom.services import schema_migrations

        if not available_ids:
            return None
        sd = schema_migrations.script_directory()
        target_ancestors = {r.revision for r in sd.walk_revisions("base", target_id)}
        for rev in sd.walk_revisions("base", target_id):
            if rev.revision == target_id or rev.revision not in available_ids:
                continue
            anc = {r.revision for r in sd.walk_revisions("base", rev.revision)}
            steps = {r.revision for r in sd.iterate_revisions(target_id, rev.revision)}
            if (anc | steps) == target_ancestors and not (anc & steps):
                return rev.revision
        return None

    def seed_sqlite(self, target_db: Path) -> None:
        target_db.parent.mkdir(parents=True, exist_ok=True)
        # Never replace an existing database, including a symlink or a file
        # another process created between resolving the URL and opening it.
        with self.sqlite_template("head").open("rb") as source, target_db.open("xb") as target:
            shutil.copyfileobj(source, target)

    def sqlite_template(self, revision: str) -> Path:
        from alembic import command

        from anteroom.database import make_engine
        from anteroom.services import schema_migrations

        rev_id = self._resolve_revision(revision)
        if rev_id in self._sqlite and self._sqlite[rev_id].exists():
            return self._sqlite[rev_id]
        dest = self._sqlite_dir / f"{rev_id}.db"
        if dest.exists():
            self._sqlite[rev_id] = dest
            return dest
        # Discover any already-built templates on disk from prior runs or sibling workers.
        disk_ids = {p.stem for p in self._sqlite_dir.glob("*.db") if not p.name.startswith(".")}
        ancestor = self._best_ancestor(rev_id, set(self._sqlite) | disk_ids)
        tmp = self._sqlite_dir / f".{rev_id}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        try:
            if ancestor is not None:
                src = self._sqlite.get(ancestor) or (self._sqlite_dir / f"{ancestor}.db")
                if src.exists():
                    shutil.copyfile(src, tmp)
            engine = make_engine(f"sqlite:///{tmp}")
            try:
                command.upgrade(schema_migrations.alembic_config(str(engine.url)), rev_id)
            finally:
                engine.dispose()
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)
        self._sqlite[rev_id] = dest
        return dest

    def _pg_template_name(self, rev_id: str) -> str:
        slug = rev_id if len(rev_id) <= 24 else hashlib.sha256(rev_id.encode()).hexdigest()[:16]
        return f"anteroom_tpl_{self._uid}_{slug}"

    @staticmethod
    def _pg_terminate_sessions(connection, dbname: str) -> None:
        import sqlalchemy as sa

        connection.execute(
            sa.text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = :name AND pid <> pg_backend_pid()"
            ),
            {"name": dbname},
        )

    def _pg_clone_locked(self, admin, template_name: str, target_name: str) -> None:
        import sqlalchemy as sa

        with admin.connect() as connection:
            connection.execute(
                sa.text("SELECT pg_advisory_lock(hashtext(:key))"),
                {"key": f"clone:{template_name}"},
            )
            try:
                connection.execute(
                    sa.text(f'CREATE DATABASE "{target_name}" TEMPLATE "{template_name}" STRATEGY FILE_COPY')
                )
            finally:
                connection.execute(
                    sa.text("SELECT pg_advisory_unlock(hashtext(:key))"),
                    {"key": f"clone:{template_name}"},
                )

    def pg_ensure_template(self, revision: str) -> str:
        import sqlalchemy as sa
        from alembic import command

        from anteroom.database import engine as application_engine
        from anteroom.services import schema_migrations

        rev_id = self._resolve_revision(revision)
        tpl_name = self._pg_template_name(rev_id)
        admin = self._pg_admin()

        # Fast path: template already published atomically by this or another worker.
        with admin.connect() as connection:
            if connection.execute(
                sa.text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": tpl_name},
            ).first():
                return tpl_name

        # Build once under a per-revision advisory lock and publish via atomic RENAME.
        lock_key = f"build:{self._uid}:{rev_id}"
        with admin.connect() as lock_conn:
            lock_conn.execute(sa.text("SELECT pg_advisory_lock(hashtext(:key))"), {"key": lock_key})
            try:
                if lock_conn.execute(
                    sa.text("SELECT 1 FROM pg_database WHERE datname = :name"),
                    {"name": tpl_name},
                ).first():
                    return tpl_name

                prefix = f"anteroom_tpl_{self._uid}_"
                existing_rows = lock_conn.execute(
                    sa.text("SELECT datname FROM pg_database WHERE datname LIKE :pat"),
                    {"pat": f"{prefix}%"},
                ).scalars().all()
                available_ids = {name[len(prefix):] for name in existing_rows}
                ancestor = self._best_ancestor(rev_id, available_ids)

                staging = f"anteroom_stg_{self._worker}_{uuid.uuid4().hex[:8]}"
                try:
                    if ancestor is not None:
                        self._pg_clone_locked(admin, self._pg_template_name(ancestor), staging)
                    else:
                        lock_conn.execute(sa.text(f'CREATE DATABASE "{staging}"'))
                    staging_url = application_engine.url.set(database=staging).render_as_string(hide_password=False)
                    command.upgrade(schema_migrations.alembic_config(staging_url), rev_id)
                    self._pg_terminate_sessions(lock_conn, staging)
                    lock_conn.execute(sa.text(f'ALTER DATABASE "{staging}" RENAME TO "{tpl_name}"'))
                except Exception:
                    lock_conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{staging}" WITH (FORCE)'))
                    raise
            finally:
                lock_conn.execute(sa.text("SELECT pg_advisory_unlock(hashtext(:key))"), {"key": lock_key})
        return tpl_name

    def pg_worker_head_template(self) -> str:
        """Clone the shared head template once per worker so migrated_engine never contends."""
        import sqlalchemy as sa

        if self._worker_head_tpl is not None:
            return self._worker_head_tpl

        shared_head = self.pg_ensure_template("head")
        worker_tpl = f"anteroom_wtpl_{self._worker}_{self._uid}"
        admin = self._pg_admin()
        with admin.connect() as connection:
            connection.execute(sa.text(f'DROP DATABASE IF EXISTS "{worker_tpl}" WITH (FORCE)'))
        self._pg_clone_locked(admin, shared_head, worker_tpl)
        self._worker_head_tpl = worker_tpl
        return worker_tpl

    def clone_pg(self, revision: str, prefix: str = "hosted_rev_") -> tuple[str, object]:
        import sqlalchemy as sa

        from anteroom.database import engine as application_engine

        admin = self._pg_admin()
        name = prefix + uuid.uuid4().hex
        if revision == "head":
            worker_tpl = self.pg_worker_head_template()
            with admin.connect() as connection:
                connection.execute(
                    sa.text(f'CREATE DATABASE "{name}" TEMPLATE "{worker_tpl}" STRATEGY FILE_COPY')
                )
        else:
            tpl_name = self.pg_ensure_template(revision)
            self._pg_clone_locked(admin, tpl_name, name)
        engine = _make_test_engine(application_engine.url.set(database=name).render_as_string(hide_password=False))
        return name, engine

    def cleanup_worker(self) -> None:
        import sqlalchemy as sa

        if self._worker_head_tpl is not None:
            admin = self._pg_admin()
            with admin.connect() as connection:
                connection.execute(sa.text(f'DROP DATABASE IF EXISTS "{self._worker_head_tpl}" WITH (FORCE)'))
            self._worker_head_tpl = None
        if self._admin_engine is not None:
            self._admin_engine.dispose()
            self._admin_engine = None


@pytest.fixture(scope="session")
def _revision_templates(pytestconfig, tmp_path_factory):
    # Keep persistent templates inside this checkout's pytest cache. Independent
    # workers publish only complete templates via os.replace.
    if getattr(pytestconfig, "cache", None) is None or os.environ.get("ANTEROOM_TEST_DATABASE_URL"):
        sqlite_dir = tmp_path_factory.mktemp("sqlite-templates")
    else:
        sqlite_dir = pytestconfig.cache.mkdir("anteroom-sqlite-templates") / _migrations_fingerprint()
        sqlite_dir.mkdir(exist_ok=True)
    cache = _RevisionTemplateCache(sqlite_dir)
    try:
        yield cache
    finally:
        cache.cleanup_worker()


@pytest.fixture(scope="session")
def _migrated_template_db(_revision_templates):
    """Ensure this worker has a ready head template DB (shared across xdist on Postgres)."""
    from anteroom.database import engine as application_engine

    if application_engine.dialect.name == "sqlite":
        yield ("sqlite", _revision_templates.sqlite_template("head"))
        return
    yield ("postgresql", _revision_templates.pg_worker_head_template())


@pytest.fixture
def engine_at_revision(tmp_path, monkeypatch, _revision_templates):
    """Factory fixture returning a fresh isolated DB cloned at any Alembic revision."""
    import sqlalchemy as sa

    from anteroom.database import engine as application_engine, make_engine
    from anteroom.services import backups

    monkeypatch.setattr(backups, "BACKUPS_DIR", str(tmp_path / "backups"))
    created: list[tuple[str, object, str | None]] = []

    def open_db(revision: str, *, dialect: str | None = None):
        target_dialect = dialect or application_engine.dialect.name
        if target_dialect == "sqlite":
            template = _revision_templates.sqlite_template(revision)
            target = tmp_path / f"rev_{len(created)}.db"
            shutil.copyfile(template, target)
            engine = make_engine(f"sqlite:///{target}")
            created.append(("sqlite", engine, None))
            return engine
        name, engine = _revision_templates.clone_pg(revision, prefix="rev_migrated_")
        created.append(("postgresql", engine, name))
        return engine

    try:
        yield open_db
    finally:
        admin = None
        for target_dialect, engine, name in reversed(created):
            engine.dispose()
            if target_dialect == "postgresql" and name is not None:
                if admin is None:
                    admin = application_engine.execution_options(isolation_level="AUTOCOMMIT")
                with admin.connect() as connection:
                    connection.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))


@pytest.fixture
def migrated_engine(tmp_path, monkeypatch, _revision_templates):
    """Isolated database already migrated to Alembic head (cloned from this worker's template)."""
    import sqlalchemy as sa

    from anteroom.database import engine as application_engine, make_engine
    from anteroom.services import backups

    monkeypatch.setattr(backups, "BACKUPS_DIR", str(tmp_path / "backups"))
    if application_engine.dialect.name == "sqlite":
        target = tmp_path / "migrated.db"
        shutil.copyfile(_revision_templates.sqlite_template("head"), target)
        engine = make_engine(f"sqlite:///{target}")
        yield engine
        engine.dispose()
        return

    name, engine = _revision_templates.clone_pg("head", prefix="hosted_migrated_")
    try:
        yield engine
    finally:
        engine.dispose()
        admin = application_engine.execution_options(isolation_level="AUTOCOMMIT")
        with admin.connect() as connection:
            connection.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))
