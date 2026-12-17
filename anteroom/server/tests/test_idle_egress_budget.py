"""Combined idle egress-budget CI guard for all hosted background schedulers and repeated open-tab reads (#2498).

Enforces three invariants on Postgres against a realistic 1,400-item / 730-sale /
300-live-listing shop:

1. Every background scheduler and daemon thread registered in ``anteroom/server/anteroom/hosted.py``
   is explicitly registered in this suite; adding a new scheduler without adding coverage fails CI.
2. One full idle cycle of every hosted background scheduler plus every repeated open-tab read
   advances zero ``seller_changes`` topics, emits zero Supabase Realtime broadcasts, performs zero
   whole-row heavy reads (``listing_revisions.listing_json``, ``job_events.payload``,
   ``conversations.notes``, ``marketplace_listings.ebay_images``), and stays within a strict
   Postgres query, row, and byte budget.
3. Meta-tests prove the guard fails on a no-op ``seller_changes`` write, an accidental heavy-column
   read of any of the four guarded columns, or an unregistered scheduler in ``hosted.py``.
"""
from __future__ import annotations

import ast
import asyncio
import json
import re
import threading
from collections import Counter
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, insert, select, text
from sqlalchemy.orm import Session

from anteroom.models.conversation import Conversation
from anteroom.models.push_notification import SellerPushPreference
from anteroom.models.seller_change import SellerChange
from anteroom.models.seller_email import SellerEmailPreference
from anteroom.services import hosted_seller_email, hosted_seller_push
from anteroom.services.seller_email_sender import ResendEmailSender
from test_hosted_drafts import cloud, headers  # noqa: F401
from test_hosted_marketplaces import _fake_vault
from test_seller_ownership import migration_engine  # noqa: F401
from test_seller_sessions import PROJECT_URL, USER_ID, jwks, signing_keys  # noqa: F401

HOSTED_PATH = Path(__file__).resolve().parents[1] / "anteroom" / "hosted.py"

# Realistic shop dimensions required by #2498.
SHOP_ITEMS = 1400
SHOP_SALES = 730
NATIVE_LIVE = 250
IMPORTED_LIVE = 50
LIVE_RANGE = range(SHOP_SALES, SHOP_SALES + NATIVE_LIVE + IMPORTED_LIVE)
RECENT_ORDERS = 40
LISTING_JSON_BYTES = 35_000
DEEP_HISTORY_ITEMS = 3
DEEP_HISTORY_REVISIONS = 25

# Every repeated open-tab read listed in #2498 (plus profit-and-loss, which shares the snapshot cache).
REPEATED_OPEN_TAB_READS: tuple[str, ...] = (
    "/api/status",
    "/api/conversations",
    "/api/jobs/queue",
    "/api/marketplace-sales/still-listed",
    "/api/home?timezone=UTC",
    "/api/analytics?range=30d",
    "/api/analytics/overview?start=2026-06-01&end=2026-11-29",
    "/api/sales-ledger?start=2026-06-01&end=2026-11-29&q=&attention=all&sort=newest&page=1",
    "/api/business-expenses/profit-and-loss?start=2026-06-01&end=2026-11-29&mode=cash",
)

# Combined steady-state idle-cycle ceilings across ALL hosted background schedulers,
# lifespan threads, and repeated open-tab reads on Postgres (1,400 items / 730 sales /
# 300 live listings). Measured local Postgres 16 baseline: ~174 queries, ~1,810 rows, ~267 KB.
MAX_IDLE_QUERIES = 220
MAX_IDLE_ROWS = 2_200
MAX_IDLE_BYTES = 350_000
# Each individual repeated open-tab read should cost only a version check (no shop rebuild).
MAX_OPEN_TAB_ROWS = 20
MAX_OPEN_TAB_BYTES = 1_500

# Heavy columns that must never be fetched whole during an idle pass.
_HEAVY_COLUMNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "listing_revisions",
        "listing_revisions.listing_json",
        re.compile(r"\blisting_revisions\.listing_json\b(?!\s*(?:->>?|#>>?))"),
    ),
    (
        "job_events",
        "job_events.payload",
        re.compile(r"\bjob_events\.payload\b(?!\s*(?:->>?|#>>?))"),
    ),
    (
        "conversations",
        "conversations.notes",
        # Narrow note_fields() projections wrap conversations.notes in
        # pg_input_is_valid(...), CAST(... AS JSON), or ELSE conversations.notes END.
        re.compile(r"(?<!pg_input_is_valid\()(?<!CAST\()(?<!ELSE )\bconversations\.notes\b"),
    ),
    (
        "marketplace_listings",
        "marketplace_listings.ebay_images",
        re.compile(r"\bmarketplace_listings\.ebay_images\b(?!\s*(?:->>?|#>>?))"),
    ),
)

_SELLER_CHANGE_WRITE = re.compile(r"\b(?:INSERT\s+INTO|UPDATE)\s+\"?seller_changes\"?\b", re.IGNORECASE)


def _select_columns_clause(normalized_sql: str) -> str | None:
    """Return the top-level SELECT column list before the outer FROM, or None if not a SELECT."""
    upper = normalized_sql.upper()
    if not upper.startswith("SELECT "):
        return None
    depth = 0
    i = len("SELECT ")
    length = len(upper)
    while i < length:
        ch = upper[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0 and upper.startswith(" FROM ", i):
            return normalized_sql[len("SELECT "):i]
        i += 1
    return normalized_sql[len("SELECT "):]


def _detect_heavy_column_reads(normalized_sql: str) -> list[str]:
    """Return any guarded heavy column names read whole by ``normalized_sql``."""
    columns_clause = _select_columns_clause(normalized_sql)
    if columns_clause is None:
        return []
    hits: list[str] = []
    for table, label, pattern in _HEAVY_COLUMNS:
        if pattern.search(columns_clause):
            hits.append(label)
            continue
        # Catch SELECT * or SELECT <alias>.* against any guarded table.
        if re.search(rf"\b(?:FROM|JOIN)\s+\"?{table}\"?\b", normalized_sql, re.IGNORECASE):
            if re.search(r"(?:^|[,\s])(?:\w+\.)?\*(?:$|[,\s])", columns_clause):
                hits.append(f"{label} (SELECT *)")
                continue
            # Catch aliased table references such as `SELECT lr.listing_json FROM listing_revisions AS lr`.
            col = label.split(".", 1)[1]
            for match in re.finditer(
                rf"\b(?:FROM|JOIN)\s+\"?{table}\"?(?:\s+AS)?\s+\"?(\w+)\"?\b",
                normalized_sql,
                re.IGNORECASE,
            ):
                alias = match.group(1)
                if alias.upper() in {"WHERE", "ON", "JOIN", "LEFT", "RIGHT", "INNER", "OUTER", "GROUP", "ORDER", "LIMIT"}:
                    continue
                if table == "conversations":
                    alias_pat = re.compile(rf"(?<!pg_input_is_valid\()(?<!CAST\()(?<!ELSE )\b{re.escape(alias)}\.{col}\b")
                else:
                    alias_pat = re.compile(rf"\b{re.escape(alias)}\.{col}\b(?!\s*(?:->>?|#>>?))")
                if alias_pat.search(columns_clause):
                    hits.append(label)
                    break
    return hits


def _seller_changes_snapshot(engine) -> dict[tuple[str, str], datetime]:
    with Session(engine) as db:
        return {
            (row.user_id, row.topic): row.changed_at
            for row in db.scalars(select(SellerChange))
        }


def _broadcast_count(engine) -> int:
    with engine.connect() as conn:
        return int(conn.scalar(text("SELECT count(*) FROM realtime.messages")) or 0)


@dataclass
class PhaseMetrics:
    queries: int = 0
    rows: int = 0
    bytes: int = 0


class IdleEgressGuard:
    """Measures Postgres queries, rows, bytes, heavy-column reads, and seller_changes writes during an idle cycle."""

    def __init__(self, engine):
        self.engine = engine
        self.query_count = 0
        self.rows: Counter[str] = Counter()
        self.bytes: Counter[str] = Counter()
        self.statements: list[tuple[str, str]] = []
        self.heavy_reads: list[tuple[str, str, str]] = []
        self.seller_change_writes: list[tuple[str, str]] = []
        self.phase_stats: dict[str, PhaseMetrics] = {}
        self._phase = "default"
        self._before_changes: dict[tuple[str, str], datetime] = {}
        self._after_changes: dict[tuple[str, str], datetime] = {}
        self._before_broadcasts = 0
        self._after_broadcasts = 0

    def __enter__(self) -> IdleEgressGuard:
        self._before_changes = _seller_changes_snapshot(self.engine)
        self._before_broadcasts = _broadcast_count(self.engine)
        event.listen(self.engine, "after_cursor_execute", self._record)
        return self

    def __exit__(self, *_exc) -> None:
        event.remove(self.engine, "after_cursor_execute", self._record)
        self._after_changes = _seller_changes_snapshot(self.engine)
        self._after_broadcasts = _broadcast_count(self.engine)

    @contextmanager
    def phase(self, name: str):
        previous = self._phase
        self._phase = name
        self.phase_stats.setdefault(name, PhaseMetrics())
        try:
            yield
        finally:
            self._phase = previous

    def _record(self, _conn, cursor, statement, *_args) -> None:
        normalized = re.sub(r"\s+", " ", statement).strip()
        self.query_count += 1
        self.statements.append((self._phase, normalized))
        metrics = self.phase_stats.setdefault(self._phase, PhaseMetrics())
        metrics.queries += 1

        if _SELLER_CHANGE_WRITE.search(normalized):
            self.seller_change_writes.append((self._phase, normalized[:220]))

        for column in _detect_heavy_column_reads(normalized):
            self.heavy_reads.append((self._phase, column, normalized[:220]))

        result = getattr(cursor, "pgresult", None)
        if result is None or not result.ntuples:
            return
        ntuples = result.ntuples
        nbytes = sum(
            len(result.get_value(row, col) or b"")
            for row in range(ntuples)
            for col in range(result.nfields)
        )
        self.rows[normalized] += ntuples
        self.bytes[normalized] += nbytes
        metrics.rows += ntuples
        metrics.bytes += nbytes

    @property
    def total(self) -> tuple[int, int, int]:
        return self.query_count, sum(self.rows.values()), sum(self.bytes.values())

    @property
    def advanced_topics(self) -> dict[tuple[str, str], tuple[datetime | None, datetime]]:
        advanced: dict[tuple[str, str], tuple[datetime | None, datetime]] = {}
        for key, after_at in self._after_changes.items():
            before_at = self._before_changes.get(key)
            if before_at is None or after_at > before_at:
                advanced[key] = (before_at, after_at)
        return advanced

    @property
    def broadcast_delta(self) -> int:
        return self._after_broadcasts - self._before_broadcasts

    def summary(self) -> str:
        queries, rows, size = self.total
        lines = [f"idle cycle totals: {queries} queries, {rows} rows, {size:,} bytes"]
        for name, stats in self.phase_stats.items():
            lines.append(f"  phase {name:38s}: {stats.queries:3d} queries, {stats.rows:4d} rows, {stats.bytes:8,d} B")
        lines.append("  top statements by bytes:")
        for sql, nbytes in self.bytes.most_common(8):
            lines.append(f"    {self.rows[sql]:6d} rows {nbytes:10,d} B  {sql[:140]}")
        return "\n".join(lines)

    def assert_within_budget(self, *, max_queries: int, max_rows: int, max_bytes: int) -> None:
        report = self.summary()
        assert not self.advanced_topics and not self.seller_change_writes and self.broadcast_delta == 0, (
            f"Idle cycle wrote seller_changes or emitted realtime broadcasts: "
            f"advanced={self.advanced_topics}, writes={self.seller_change_writes}, "
            f"broadcast_delta={self.broadcast_delta}\n{report}"
        )
        assert not self.heavy_reads, f"Idle cycle performed whole-row heavy column reads: {self.heavy_reads}\n{report}"
        queries, rows, size = self.total
        assert queries <= max_queries, f"Idle cycle exceeded query budget ({queries} > {max_queries})\n{report}"
        assert rows <= max_rows, f"Idle cycle exceeded row budget ({rows} > {max_rows})\n{report}"
        assert size <= max_bytes, f"Idle cycle exceeded byte budget ({size:,} > {max_bytes:,})\n{report}"


# ---------------------------------------------------------------------------
# Introspection of hosted.py background schedulers and lifespan daemon threads
# ---------------------------------------------------------------------------

def _string_literal(node: ast.AST, context: str) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    raise AssertionError(f"Expected string literal name in {context}, got {ast.dump(node)}")


def _extract_hosted_background_registrations(source: str) -> tuple[set[str], set[str]]:
    """Inspect ``hosted.py``'s ``lifespan`` to find every registered background loop and daemon starter."""
    tree = ast.parse(source)
    lifespan_fn: ast.AsyncFunctionDef | None = None
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "lifespan":
            lifespan_fn = node
            break
    assert lifespan_fn is not None, "Could not locate lifespan() in anteroom/server/anteroom/hosted.py"

    loops: set[str] = set()
    threads: set[str] = set()

    # Walk lifespan body while skipping nested helper defs (start_background, scheduler_set, etc.)
    # so we inspect actual registrations, not internal thread.start() calls inside scheduler_set.
    def visit(node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node is not lifespan_fn:
            return
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id == "scheduler_set":
                assert len(node.args) == 1 and isinstance(node.args[0], (ast.List, ast.Tuple)), (
                    "scheduler_set() in hosted.py must receive a literal list/tuple of (serve, name) pairs"
                )
                for elt in node.args[0].elts:
                    assert isinstance(elt, ast.Tuple) and len(elt.elts) == 2, (
                        f"scheduler_set() entry must be a (serve, name) tuple, got {ast.dump(elt)}"
                    )
                    loops.add(_string_literal(elt.elts[1], "scheduler_set"))
            elif isinstance(node.func, ast.Name) and node.func.id == "start_background":
                assert len(node.args) >= 2, f"start_background() missing name argument: {ast.dump(node)}"
                loops.add(_string_literal(node.args[1], "start_background"))
            elif isinstance(node.func, ast.Attribute) and node.func.attr in {"start", "start_sampler"}:
                if isinstance(node.func.value, ast.Name):
                    threads.add(f"{node.func.value.id}.{node.func.attr}")
                else:
                    raise AssertionError(f"Unrecognized background starter call in hosted.py: {ast.dump(node)}")
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(lifespan_fn)
    return loops, threads


def _discover_runtime_background_loops(monkeypatch) -> set[str]:
    """Start create_app with all worker roles enabled and capture every BackgroundLoop name created."""
    from anteroom import hosted
    from anteroom.services import process_handoff

    started_loops: set[str] = set()
    captured_starts: dict[str, Callable[[], Callable[[], None]]] = {}
    led = threading.Event()
    pending_futures: list[Future[None]] = []

    class RecordingLoop:
        def __init__(self, name: str):
            self.name = name
            started_loops.add(name)

        def run(self, coroutine):
            if asyncio.iscoroutine(coroutine):
                coroutine.close()
            done: Future[None] = Future()
            pending_futures.append(done)
            return done

        def stop(self) -> None:
            for done in pending_futures:
                if not done.done():
                    done.set_result(None)

    def fake_lead(_engine, starts, _on_drain):
        captured_starts.update(starts)
        led.set()

        async def _noop() -> None:
            return None

        return _noop()

    real_begin_draining = process_handoff.begin_draining

    def drain_and_finish() -> None:
        real_begin_draining()
        for done in pending_futures:
            if not done.done():
                done.set_result(None)

    monkeypatch.setenv("ANTEROOM_BACKGROUND_WORKER", "1")
    monkeypatch.setenv("ANTEROOM_PROCESS_ROLE", "all")
    monkeypatch.setattr(hosted, "BackgroundLoop", RecordingLoop)
    monkeypatch.setattr(process_handoff, "lead", fake_lead)
    monkeypatch.setattr(process_handoff, "begin_draining", drain_and_finish)

    with TestClient(hosted.create_app(PROJECT_URL)):
        assert led.wait(2)
        for start in captured_starts.values():
            stop = start()
            stop()
    return started_loops


# ---------------------------------------------------------------------------
# Realistic 1,400-item / 730-sale / 300-live-listing shop seeder
# ---------------------------------------------------------------------------

def _post(i: int) -> str:
    return f"{i:024x}"


@dataclass
class IdleContext:
    client: TestClient
    engine: Any
    auth: dict[str, str]
    now: datetime
    retention_clean_versions: dict[str, datetime | None]
    promotion_recovered: set[str]
    promotion_like_checks: dict[tuple[str, str], float]
    chrome_promotion_recovered: set[str]
    sales_event_failures: dict[int, int]


def _seed_realistic_shop(engine, now: datetime) -> None:
    from anteroom.models.automation import Automation, MarketplaceRelistRule
    from anteroom.models.cloud_session import CloudMarketplaceSession
    from anteroom.models.ebay_offer import EbayOfferPolicy
    from anteroom.models.job import Job, JobEvent
    from anteroom.models.listing import Listing, ListingRevision
    from anteroom.models.listing_promotion import ListingPromotion
    from anteroom.models.marketplace_listing import MarketplaceListing
    from anteroom.models.marketplace_sale import MarketplaceSale
    from anteroom.models.plaid import PlaidConnection
    from anteroom.models.promotion_automation import PromotionAutomation
    from anteroom.models.user_secret import UserSecretReference

    listed = now - timedelta(days=90)
    sale_start = now - timedelta(days=120)
    padding = "Measurements and condition notes. " * (LISTING_JSON_BYTES // 34)
    seller_notes_pad = "Small mark near the hem, see photo 4. " * 24

    conversations = []
    revisions = []
    listings = []
    market_rows = []
    jobs = []
    events = []
    sales = []
    checks = []

    for i in range(SHOP_ITEMS):
        sold = i < SHOP_SALES
        native = (SHOP_SALES <= i < SHOP_SALES + NATIVE_LIVE) or (sold and i % 3 == 1)
        notes = {
            "sellerNotes": f"Bin {i % 40}. {seller_notes_pad}",
            "measurements": {"pit_to_pit": "21", "length": "28", "sleeve": "24"},
            "vendooStatus": "sold" if sold else "active",
            "vendooMarketplaces": ["ebay", "poshmark"],
            "vendooLabels": f"Bin {i % 40}",
            "vendooDates": {
                "listed": (listed - timedelta(minutes=i)).isoformat(),
                **({"sold": (sale_start + timedelta(days=i % 120)).isoformat()} if sold else {}),
            },
            **(
                {"vendooListingUrls": {"poshmark": f"https://poshmark.com/listing/Jacket-{_post(i)}"}}
                if i in LIVE_RANGE and not native
                else {}
            ),
        }
        conversations.append(dict(
            user_id=USER_ID,
            id=f"item-{i}",
            title=f"Vintage jacket {i}",
            status="sold" if sold else "active",
            notes=json.dumps(notes),
        ))
        if i < DEEP_HISTORY_ITEMS:
            # 25 chained pinned revisions (r0 <- r1 <- ... <- r24) to prove hosted_revision_retention
            # does not run wasted DELETE FROM listing_revisions statements on linear edit chains.
            prev_rev: str | None = None
            for step in range(DEEP_HISTORY_REVISIONS):
                rev_id = f"rev-{i}-{step:02d}"
                revisions.append(dict(
                    user_id=USER_ID,
                    id=rev_id,
                    conversation_id=f"item-{i}",
                    source="user_form",
                    parent_revision_id=prev_rev,
                    created_at=listed + timedelta(minutes=step),
                    listing_json={
                        "title": f"Vintage jacket {i}",
                        "price": 40 + i % 30,
                        "cost": 8,
                        "quantity": 1,
                        "brand": ("Levi", "Carhartt", "Patagonia")[i % 3],
                        "category_path": "Men > Coats & Jackets",
                        "description": padding if step == DEEP_HISTORY_REVISIONS - 1 else f"Edit {step}",
                    },
                ))
                prev_rev = rev_id
            current_rev = prev_rev
        else:
            current_rev = f"rev-{i}"
            revisions.append(dict(
                user_id=USER_ID,
                id=current_rev,
                conversation_id=f"item-{i}",
                source="import",
                created_at=listed,
                listing_json={
                    "title": f"Vintage jacket {i}",
                    "price": 40 + i % 30,
                    "cost": 8,
                    "quantity": 1,
                    "brand": ("Levi", "Carhartt", "Patagonia")[i % 3],
                    "category_path": "Men > Coats & Jackets",
                    "description": padding,
                },
            ))
        listings.append(dict(user_id=USER_ID, conversation_id=f"item-{i}", current_revision_id=current_rev))

        if native:
            market_rows.append(dict(
                user_id=USER_ID,
                id=f"posh-{i}",
                conversation_id=f"item-{i}",
                marketplace="poshmark",
                state="published",
                listing_id=_post(i),
                revision_id=current_rev,
                listing_url=f"https://poshmark.com/listing/Jacket-{_post(i)}",
                listed_price=40 + i % 30,
                ebay_images=["x" * 400],
                created_at=listed,
                updated_at=listed,
            ))
            jobs.append(dict(
                id=f"job-{i}",
                user_id=USER_ID,
                conversation_id=f"item-{i}",
                approved_revision_id=current_rev,
                listing_snapshot={"description": padding},
                status="completed",
                current_step="native_poshmark_list",
                created_at=listed,
                updated_at=listed,
            ))
            events.append(dict(
                job_id=f"job-{i}",
                user_id=USER_ID,
                event_type="native_result",
                created_at=listed,
                payload={
                    "ok": True,
                    "action": "list",
                    "state": "published",
                    "marketplace": "poshmark",
                    "log": "x" * 2000,
                },
            ))

        if sold:
            is_posh = i % 3 == 1
            financials = (
                {
                    "currency": "USD",
                    "item_revenue": "45",
                    "fees": "6.1",
                    "shipping_cost": "0",
                    "shipping_credit": "0",
                    "item_cost": "8",
                    "refunds": None,
                    "order_final": True,
                }
                if i % 3 == 0
                else ({"currency": "USD", "item_revenue": "45", "order_final": i % 2 == 0} if is_posh else None)
            )
            sales.append(dict(
                user_id=USER_ID,
                id=f"sale-{i}",
                marketplace="poshmark" if is_posh else ("ebay" if i % 3 == 0 else "depop"),
                order_id=f"order-{i}",
                line_id=f"line-{i}",
                listing_id=_post(i) if is_posh else str(100_000 + i),
                conversation_id=f"item-{i}",
                source="marketplace" if is_posh else ("vendoo" if i % 3 == 2 else "marketplace"),
                quantity=1,
                order_status="refunded" if i % 41 == 0 else "paid",
                state="matched",
                financials=financials,
                # Keep sales older than the 14-day still-listed alert window so no pending delist retries fire.
                sold_at=now - timedelta(days=20 + (i % 90)),
                received_at=now - timedelta(days=20 + (i % 90)),
            ))

        if i in LIVE_RANGE:
            checks.append(dict(
                id=f"check-{i}",
                batch_id="earlier",
                user_id=USER_ID,
                conversation_id=f"item-{i}",
                automation_id="offer-rule",
                marketplace="poshmark",
                action="offer",
                listing_id=_post(i),
                state="skipped",
                like_count=0,
                title=f"Vintage jacket {i}",
                note="fewer likes than the rule needs",
                created_at=now - timedelta(days=2),
                expires_at=now - timedelta(days=2),
            ))

    with Session(engine) as db:
        db.add_all([
            PromotionAutomation(
                id="offer-rule",
                user_id=USER_ID,
                name="Poshmark Offers",
                marketplace="poshmark",
                action="offer",
                enabled=True,
                scope="all",
                discount_percent=10,
                min_likes=1,
                like_events_since=now - timedelta(hours=1),
                next_run_at=now + timedelta(minutes=30),
            ),
            MarketplaceRelistRule(
                id="relist-rule",
                user_id=USER_ID,
                marketplace="poshmark",
                enabled=True,
                min_age_days=120,
                daily_cap=20,
                filters={},
                last_run_at=now - timedelta(minutes=40),
            ),
            Automation(
                id="scheduled-auto",
                user_id=USER_ID,
                name="Weekly price check",
                status="active",
                schedule={"type": "interval", "hours": 24},
                filters=[],
                actions=[],
                marketplaces=["poshmark"],
                next_run_at=now + timedelta(hours=2),
            ),
            EbayOfferPolicy(
                id="ebay-policy",
                user_id=USER_ID,
                account_id="ebay-seller-1",
                approval_id="approval-1",
                enabled=True,
                discount_percent=10,
                minimum_price_cents=1500,
            ),
            CloudMarketplaceSession(
                id="cloud-posh",
                user_id=USER_ID,
                marketplace="poshmark",
                state="connected",
                connected_at=now.replace(tzinfo=UTC),
            ),
            UserSecretReference(
                user_id=USER_ID,
                account="marketplace-accounts",
                secret_id="00000000-0000-0000-0000-000000000123",
            ),
            PlaidConnection(
                id="plaid-conn-1",
                user_id=USER_ID,
                institution_id="ins_1",
                institution_name="Sandbox Bank",
                environment="sandbox",
                accounts=[{"name": "Checking", "type": "depository"}],
                history_complete=True,
                last_attempted_at=now - timedelta(minutes=5),
                last_synced_at=now - timedelta(minutes=5),
            ),
        ])
        db.flush()
        for table, values in (
            (Conversation, conversations),
            (ListingRevision, revisions),
            (Listing, listings),
            (MarketplaceListing, market_rows),
            (Job, jobs),
            (JobEvent, events),
            (MarketplaceSale, sales),
            (ListingPromotion, checks),
        ):
            db.execute(insert(table), values)
        db.commit()


# ---------------------------------------------------------------------------
# Idle-cycle runners for every hosted scheduler and lifespan daemon thread
# ---------------------------------------------------------------------------

def _run_automations_idle(ctx: IdleContext) -> None:
    from anteroom.services import hosted_automation_scheduler

    owners = hosted_automation_scheduler.due_owners(ctx.engine)
    assert USER_ID in owners  # Auto-relist rule is due to check (min_age_days=120 -> 0 eligible).
    for owner in owners:
        asyncio.run(hosted_automation_scheduler.run_owner(owner))


def _run_offers_idle(ctx: IdleContext) -> None:
    from anteroom.services import ebay_offers, hosted_offer_scheduler
    from anteroom.services.hosted_context import for_seller
    from anteroom.services.service_context import use

    owners = hosted_offer_scheduler.offer_owners(ctx.engine)
    assert (USER_ID, False) in owners
    for owner, _interrupted in owners:
        with use(for_seller(owner)):
            asyncio.run(ebay_offers.run_automation())


def _run_watchdog_idle(ctx: IdleContext) -> None:
    from anteroom.services import hosted_job_watchdog

    owners = hosted_job_watchdog.unsettled_owners(ctx.engine)
    assert owners == []


def _run_sales_idle(ctx: IdleContext) -> None:
    from anteroom.services import hosted_sales_scheduler, sale_delist_followup
    from anteroom.services.hosted_context import for_seller
    from anteroom.services.service_context import use

    owners = hosted_sales_scheduler.sales_owners(ctx.engine)
    assert USER_ID in owners
    for owner in owners:
        asyncio.run(hosted_sales_scheduler.check_owner(owner, ctx.sales_event_failures))
        # Also run the steady-state follow-up sweep directly so it is measured in this cycle.
        context = for_seller(owner)
        with use(context), context.session_factory() as db:
            assert sale_delist_followup._sweep(db, act=True) == []


def _run_seller_email_idle(ctx: IdleContext) -> None:
    sender = ResendEmailSender("stub", "alerts@example.test", None, 25)
    owners = hosted_seller_email._due_owners(ctx.engine, ctx.now)
    assert owners == [USER_ID]
    asyncio.run(hosted_seller_email.check_owner(USER_ID, sender, ctx.now))


def _run_seller_push_idle(ctx: IdleContext) -> None:
    sender = SimpleNamespace(send=AsyncMock(side_effect=AssertionError("An idle cycle must not send seller push")))
    owners = hosted_seller_push._due_owners(ctx.engine, ctx.now)
    assert owners == [USER_ID]
    asyncio.run(hosted_seller_push.check_owner(USER_ID, sender, ctx.now))


def _run_revision_retention_idle(ctx: IdleContext) -> None:
    from anteroom.services import hosted_revision_retention

    asyncio.run(
        hosted_revision_retention.sweep_once(
            ctx.engine,
            clean_versions=ctx.retention_clean_versions,
            step_interval=0,
        )
    )


def _run_plaid_idle(ctx: IdleContext) -> None:
    from anteroom.services import plaid_expenses
    from anteroom.services.hosted_context import for_seller
    from anteroom.services.service_context import use

    owners = plaid_expenses._owners()
    assert USER_ID in owners
    for owner in owners:
        context = for_seller(owner)
        with use(context), context.session_factory() as db:
            assert plaid_expenses._due(db, "sandbox") == []


def _run_cloud_sales_idle(ctx: IdleContext) -> None:
    from anteroom.services import chrome_sales, hosted_sale_checks

    chrome_sales._next.clear()
    asyncio.run(hosted_sale_checks.check_cloud_sellers(ctx.engine))


def _run_cloud_promotions_idle(ctx: IdleContext) -> None:
    from anteroom.services import hosted_promotion_scheduler

    asyncio.run(
        hosted_promotion_scheduler.check_cloud_sellers(
            ctx.engine,
            ctx.promotion_recovered,
            ctx.promotion_like_checks,
        )
    )


def _run_cloud_buyer_inbox_idle(ctx: IdleContext) -> None:
    from anteroom.services import hosted_buyer_inbox

    asyncio.run(hosted_buyer_inbox.check_cloud_sellers(ctx.engine))


def _run_chrome_buyer_inbox_idle(_ctx: IdleContext) -> None:
    from anteroom.services import hosted_buyer_inbox

    asyncio.run(hosted_buyer_inbox.check_ready_sellers())


def _run_chrome_sales_idle(_ctx: IdleContext) -> None:
    from anteroom.services import hosted_sale_checks

    asyncio.run(hosted_sale_checks.check_ready_sellers())


def _run_chrome_promotions_idle(ctx: IdleContext) -> None:
    from anteroom.services import hosted_promotion_scheduler

    asyncio.run(hosted_promotion_scheduler.check_ready_sellers(ctx.chrome_promotion_recovered))


def _run_drafts_idle(ctx: IdleContext) -> None:
    from anteroom.services import background_tasks

    assert background_tasks.claim(ctx.engine) is None


def _run_handoff_idle(ctx: IdleContext) -> None:
    import os
    from anteroom.services import process_handoff

    prev_machine = os.environ.get("FLY_MACHINE_ID")
    prev_app = os.environ.get("FLY_APP_NAME")
    os.environ["FLY_MACHINE_ID"] = "idleguardmachine1"
    os.environ["FLY_APP_NAME"] = "anteroom-test"
    try:
        assert process_handoff.hold(ctx.engine, process_handoff.LEASE) is True
        assert process_handoff.hold(ctx.engine, process_handoff.CHROME_LEASE) is True
    finally:
        if prev_machine is None:
            os.environ.pop("FLY_MACHINE_ID", None)
        else:
            os.environ["FLY_MACHINE_ID"] = prev_machine
        if prev_app is None:
            os.environ.pop("FLY_APP_NAME", None)
        else:
            os.environ["FLY_APP_NAME"] = prev_app


def _run_invariant_auditor_idle(ctx: IdleContext) -> None:
    from anteroom.services import runtime_invariant_auditor

    counts = runtime_invariant_auditor.audit_once(ctx.engine)
    assert isinstance(counts, dict)


def _run_sourcing_catalog_idle(ctx: IdleContext) -> None:
    from anteroom.services import sourcing_catalog

    with Session(ctx.engine) as db:
        stats = sourcing_catalog.upsert_catalog_lots(db, sourcing_catalog.SUPPLIER_PAPERCRANE, [])
    assert stats["active"] == 0


def _run_database_watch_idle(ctx: IdleContext) -> None:
    from anteroom.services import database_watch, schema_migrations

    status, error = database_watch.readiness(ctx.engine, schema_migrations.head_revision)
    assert status == "ok" and error is None


def _run_task_signals_idle(ctx: IdleContext) -> None:
    # TaskSignals keeps one LISTEN connection and runs a lightweight `SELECT 1` keepalive every 30 s.
    with ctx.engine.connect() as conn:
        assert conn.scalar(text("SELECT 1")) == 1


def _run_worker_pressure_idle(_ctx: IdleContext) -> None:
    from anteroom.services import worker_pressure

    reading = worker_pressure.sample(previous_cpu=None)
    assert isinstance(reading, dict)


# Authoritative coverage map for EVERY background loop and lifespan thread registered in hosted.py.
COVERED_SCHEDULERS: dict[str, Callable[[IdleContext], None]] = {
    "anteroom-automations": _run_automations_idle,
    "anteroom-offers": _run_offers_idle,
    "anteroom-watchdog": _run_watchdog_idle,
    "anteroom-sales": _run_sales_idle,
    "anteroom-seller-email": _run_seller_email_idle,
    "anteroom-seller-push": _run_seller_push_idle,
    "anteroom-revision-retention": _run_revision_retention_idle,
    "anteroom-plaid": _run_plaid_idle,
    "anteroom-cloud-sales": _run_cloud_sales_idle,
    "anteroom-cloud-promotions": _run_cloud_promotions_idle,
    "anteroom-cloud-buyer-inbox": _run_cloud_buyer_inbox_idle,
    "anteroom-chrome-sales": _run_chrome_sales_idle,
    "anteroom-promotions": _run_chrome_promotions_idle,
    "anteroom-buyer-inbox": _run_chrome_buyer_inbox_idle,
    "anteroom-drafts": _run_drafts_idle,
    "anteroom-handoff": _run_handoff_idle,
    "anteroom-invariant-auditor": _run_invariant_auditor_idle,
    "anteroom-sourcing-catalog": _run_sourcing_catalog_idle,
}

COVERED_LIFESPAN_THREADS: dict[str, Callable[[IdleContext], None]] = {
    "database_watch.start": _run_database_watch_idle,
    "task_signals.start": _run_task_signals_idle,
    "worker_pressure.start_sampler": _run_worker_pressure_idle,
}


def _assert_schedulers_covered(source: str, runtime_loops: set[str] | None = None) -> None:
    ast_loops, ast_threads = _extract_hosted_background_registrations(source)
    missing_loops = ast_loops - set(COVERED_SCHEDULERS)
    extra_loops = set(COVERED_SCHEDULERS) - ast_loops
    assert not missing_loops, (
        f"New background scheduler(s) registered in hosted.py without idle egress-budget coverage: "
        f"{sorted(missing_loops)}. Add them to COVERED_SCHEDULERS in test_idle_egress_budget.py."
    )
    assert not extra_loops, (
        f"COVERED_SCHEDULERS has stale entries no longer in hosted.py: {sorted(extra_loops)}"
    )
    if runtime_loops is not None:
        assert runtime_loops == ast_loops, (
            f"Runtime BackgroundLoop registrations ({sorted(runtime_loops)}) diverged from hosted.py AST ({sorted(ast_loops)})"
        )
    missing_threads = ast_threads - set(COVERED_LIFESPAN_THREADS)
    extra_threads = set(COVERED_LIFESPAN_THREADS) - ast_threads
    assert not missing_threads, (
        f"New lifespan background thread(s) registered in hosted.py without idle egress-budget coverage: "
        f"{sorted(missing_threads)}. Add them to COVERED_LIFESPAN_THREADS in test_idle_egress_budget.py."
    )
    assert not extra_threads, (
        f"COVERED_LIFESPAN_THREADS has stale entries no longer in hosted.py: {sorted(extra_threads)}"
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_every_hosted_scheduler_is_registered_in_idle_egress_budget(monkeypatch):
    """Fail CI if any new background scheduler or daemon thread is added to hosted.py without coverage."""
    source = HOSTED_PATH.read_text(encoding="utf-8")
    with monkeypatch.context() as disabled:
        disabled.delenv("ANTEROOM_SELLER_EMAIL_DAILY_LIMIT", raising=False)
        assert "anteroom-seller-email" not in _discover_runtime_background_loops(disabled)
        for key in ("ANTEROOM_APNS_KEY_ID", "ANTEROOM_APNS_TEAM_ID", "ANTEROOM_APNS_KEY_P8",
                    "ANTEROOM_APNS_ENVIRONMENT", "ANTEROOM_APNS_BUNDLE_ID"):
            disabled.delenv(key, raising=False)
        assert "anteroom-seller-push" not in _discover_runtime_background_loops(disabled)
    sender = ResendEmailSender("stub", "alerts@example.test", None, 25)
    monkeypatch.setattr(hosted_seller_email, "available_sender", lambda: sender)
    monkeypatch.setattr(hosted_seller_push, "available_sender", lambda: SimpleNamespace())
    runtime_loops = _discover_runtime_background_loops(monkeypatch)
    _assert_schedulers_covered(source, runtime_loops=runtime_loops)


@pytest.mark.parametrize(
    ("anchor", "injection", "expected_name"),
    [
        (
            "(lambda: hosted_promotion_scheduler.serve_cloud(engine), 'anteroom-cloud-promotions'),",
            "(lambda: hosted_promotion_scheduler.serve_cloud(engine), 'anteroom-cloud-promotions'),\n"
            "                (lambda: mystery_scheduler.serve(engine), 'anteroom-mystery'),",
            "anteroom-mystery",
        ),
        (
            "_, worker = start_background(background_worker.serve(engine, stopping), 'anteroom-drafts')",
            "_, worker = start_background(background_worker.serve(engine, stopping), 'anteroom-drafts')\n"
            "            start_background(rogue_loop.serve(engine), 'anteroom-rogue')",
            "anteroom-rogue",
        ),
        (
            "stop_pressure = worker_pressure.start_sampler(app.state.process_role)",
            "stop_pressure = worker_pressure.start_sampler(app.state.process_role)\n"
            "        rogue_thread.start(database_engine)",
            "rogue_thread.start",
        ),
    ],
    ids=["scheduler-set", "start-background", "lifespan-thread"],
)
def test_scheduler_introspection_fails_when_new_scheduler_is_added(anchor, injection, expected_name):
    """Meta-test: prove the hosted.py introspection catches every kind of newly registered background loop."""
    source = HOSTED_PATH.read_text(encoding="utf-8")
    assert anchor in source
    mutated = source.replace(anchor, injection, 1)
    with pytest.raises(AssertionError, match=re.escape(expected_name)):
        _assert_schedulers_covered(mutated)


def test_full_idle_cycle_stays_within_egress_budget(cloud, signing_keys, monkeypatch):  # noqa: F811
    """One full idle cycle of every hosted scheduler + repeated open-tab read on a 1,400-item Postgres shop."""
    from anteroom.services import (
        chrome_sales,
        cloud_marketplace,
        cloud_sessions,
        ebay_api,
        hosted_read_snapshots,
        marketplace_accounts,
        order_amounts,
        order_recovery,
        recent_orders,
        relay_client,
        sale_delist_followup,
    )
    from anteroom.services.hosted_context import for_seller
    from anteroom.services.service_context import use

    client, engine = cloud
    auth = headers(signing_keys)
    now = datetime.now(UTC).replace(tzinfo=None)
    _seed_realistic_shop(engine, now)
    with Session(engine) as db:
        db.add(SellerEmailPreference(
            user_id=USER_ID, enabled=True, kinds={"item_sold": "instant"},
            sales_started_at=now, next_check_at=now, updated_at=now,
        ))
        db.add(SellerPushPreference(
            user_id=USER_ID, enabled=True, kinds={"item_sold": True},
            sales_started_at=now, next_check_at=now, updated_at=now,
        ))
        db.commit()
    monkeypatch.setenv("ANTEROOM_SELLER_EMAIL_UNSUBSCRIBE_SECRET", "disposable-unsubscribe-key-for-idle-guard")
    send_email = AsyncMock(side_effect=AssertionError("An idle cycle must not send seller email"))
    monkeypatch.setattr(ResendEmailSender, "send", send_email)
    vault = _fake_vault(monkeypatch)
    vault[(USER_ID, "marketplace-accounts")] = json.dumps({
        "ebay": {
            "accountId": "ebay-seller-1",
            "accessToken": "stub",
            "connectedAt": "2026-01-01T00:00:00Z",
        },
    })

    # Stub only external network/marketplace calls; every database query runs against real Postgres.
    # Keep 5 recent Poshmark orders still open (`final: False`) so each idle sales poll exercises
    # save_orders() on real in-transit orders while settled orders are skipped via payload["settled"].
    recorded_posh = [i for i in range(SHOP_SALES) if i % 3 == 1][-RECENT_ORDERS:]
    open_ids = set(recorded_posh[-5:])
    steady_orders = [
        {
            "order_id": f"order-{i}",
            "status": "paid",
            "currency": "USD",
            "final": i not in open_ids,
            "sold_at": (now - timedelta(days=20 + (i % 90))).isoformat() + "Z",
            "totals": {"item_revenue": "45.00"},
            "lines": [{"line_id": f"line-{i}", "listing_id": _post(i)}],
        }
        for i in recorded_posh
    ]

    async def fake_cloud_execute(_marketplace, command, timeout=45):
        _ = timeout
        if command["type"] == "marketplace.like_events":
            return {"ok": True, "events": []}
        if command["type"] == "marketplace.sales_history":
            settled = set(command.get("payload", {}).get("settled") or ())
            return {"ok": True, "orders": [o for o in steady_orders if o["order_id"] not in settled]}
        if command["type"] == "marketplace.buyer_inbox":
            return {"ok": True, "threads": []}
        raise AssertionError(f"Unexpected cloud marketplace command during idle cycle: {command}")

    async def fake_relay_request(_method, _path, **_kwargs):
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"events": []})

    async def fake_eligible_items():
        return set()

    async def fake_recover(*_args, **_kwargs):
        return {"nextPage": None}

    monkeypatch.setenv("ANTEROOM_CLOUD_MARKETPLACES", "poshmark")
    monkeypatch.setattr(cloud_marketplace, "execute", fake_cloud_execute)
    monkeypatch.setattr(cloud_sessions, "has_active_write_session", lambda *_args, **_kw: True)
    monkeypatch.setattr(cloud_sessions, "has_active_session", lambda *_args, **_kw: True)
    monkeypatch.setattr(chrome_sales, "sale_detection_enabled", lambda *_args: True)
    monkeypatch.setattr(marketplace_accounts, "announce_sales", lambda *_args, **_kw: asyncio.sleep(0))
    monkeypatch.setattr(relay_client, "relay_request", fake_relay_request)
    monkeypatch.setattr(ebay_api, "eligible_items", fake_eligible_items)
    monkeypatch.setattr(order_recovery, "recover", fake_recover)
    monkeypatch.setattr(order_amounts, "backfill", lambda *_args, **_kw: asyncio.sleep(0))
    monkeypatch.setattr(hosted_read_snapshots, "monotonic", lambda: 0.0)
    recent_orders._due.clear()
    sale_delist_followup._sweep_cache.clear()
    sale_delist_followup._next.clear()

    ctx = IdleContext(
        client=client,
        engine=engine,
        auth=auth,
        now=now,
        retention_clean_versions={},
        promotion_recovered={USER_ID},
        promotion_like_checks={},
        chrome_promotion_recovered=set(),
        sales_event_failures={},
    )

    # Warm one-time startup/cache state (first order-history sync, initial sale-delist sweep
    # cache, recent_orders throttle, one-time archive marker, and all whole-shop snapshots)
    # so the measured pass represents a true steady-state idle cycle.
    with use(for_seller(USER_ID)):
        chrome_sales._next.clear()
        asyncio.run(chrome_sales.check_due(marketplaces=("poshmark",)))
        with for_seller(USER_ID).session_factory() as db:
            assert sale_delist_followup._sweep(db, act=True) == []
        # Warm recent_orders throttle window (runs once per 5 min) so steady-state sales check matches production.
        asyncio.run(recent_orders.refresh())
    for _ in range(2):
        for path in REPEATED_OPEN_TAB_READS:
            response = client.get(path, headers=auth)
            assert response.status_code == 200, (path, response.status_code, response.text)

    # Measure one complete idle cycle across EVERY registered scheduler, lifespan thread, and open-tab read.
    with IdleEgressGuard(engine) as guard:
        for name, runner in COVERED_SCHEDULERS.items():
            with guard.phase(f"scheduler:{name}"):
                runner(ctx)
        for name, runner in COVERED_LIFESPAN_THREADS.items():
            with guard.phase(f"thread:{name}"):
                runner(ctx)
        for path in REPEATED_OPEN_TAB_READS:
            with guard.phase(f"http:{path.split('?')[0]}"):
                response = client.get(path, headers=auth)
                assert response.status_code == 200, (path, response.status_code, response.text)

    print(guard.summary())
    send_email.assert_not_awaited()
    with Session(engine) as db:
        assert db.scalar(select(SellerEmailPreference.next_check_at).where(
            SellerEmailPreference.user_id == USER_ID,
        )) == now + hosted_seller_email.CHECK_INTERVAL
        assert db.scalar(select(SellerPushPreference.next_check_at).where(
            SellerPushPreference.user_id == USER_ID,
        )) == now + hosted_seller_push.CHECK_INTERVAL

    # Confirm cloud schedulers and handoff actually exercised Postgres (not skipped on unset env).
    for active_phase in (
        "scheduler:anteroom-cloud-sales",
        "scheduler:anteroom-cloud-promotions",
        "scheduler:anteroom-cloud-buyer-inbox",
        "scheduler:anteroom-handoff",
    ):
        assert guard.phase_stats[active_phase].queries > 0, f"{active_phase} ran 0 queries"

    # Every repeated open-tab read must hit its snapshot/lightweight path (never rebuild the shop).
    for path in REPEATED_OPEN_TAB_READS:
        phase_key = f"http:{path.split('?')[0]}"
        stats = guard.phase_stats[phase_key]
        assert stats.rows <= MAX_OPEN_TAB_ROWS and stats.bytes <= MAX_OPEN_TAB_BYTES, (
            f"{phase_key} rebuilt instead of serving a lightweight/cached read: {stats}\n{guard.summary()}"
        )

    # Revision retention must execute zero DELETE FROM listing_revisions on linear pinned chains.
    retention_deletes = [
        sql for phase, sql in guard.statements
        if phase == "scheduler:anteroom-revision-retention" and sql.upper().startswith("DELETE FROM LISTING_REVISIONS")
    ]
    assert retention_deletes == [], f"hosted_revision_retention ran no-op DELETEs: {retention_deletes}"

    guard.assert_within_budget(
        max_queries=MAX_IDLE_QUERIES,
        max_rows=MAX_IDLE_ROWS,
        max_bytes=MAX_IDLE_BYTES,
    )


def test_hosted_revision_retention_skips_pinned_chains_and_unchanged_sellers(cloud):  # noqa: F811
    """Revision retention avoids no-op DELETEs on pinned chains and skips unchanged sellers on repeat sweeps."""
    from anteroom.models.listing import Listing, ListingRevision
    from anteroom.services import hosted_revision_retention
    from anteroom.services.hosted_database import SellerDatabaseSession

    _, engine = cloud
    base = datetime(2026, 9, 1)
    with SellerDatabaseSession(bind=engine, user_id=USER_ID) as db:
        db.add(Conversation(id="chain-item", title="Linear chain"))
        db.flush()
        prev_id: str | None = None
        for i in range(DEEP_HISTORY_REVISIONS):
            rev_id = f"chain-rev-{i:02d}"
            db.add(ListingRevision(
                id=rev_id,
                conversation_id="chain-item",
                source="user_form",
                parent_revision_id=prev_id,
                created_at=base + timedelta(minutes=i),
                listing_json={"title": "Linear chain", "price": 30},
            ))
            prev_id = rev_id
        db.add(Listing(conversation_id="chain-item", current_revision_id=prev_id))
        db.commit()

    clean_versions: dict[str, datetime | None] = {}
    with IdleEgressGuard(engine) as first:
        asyncio.run(hosted_revision_retention.sweep_once(engine, clean_versions=clean_versions, step_interval=0))
    assert not any(sql.upper().startswith("DELETE FROM LISTING_REVISIONS") for _p, sql in first.statements)
    assert USER_ID in clean_versions

    # Repeat sweep with nothing changed skips scanning listings entirely.
    with IdleEgressGuard(engine) as repeat:
        asyncio.run(hosted_revision_retention.sweep_once(engine, clean_versions=clean_versions, step_interval=0))
    assert not any("FROM listings" in sql for _p, sql in repeat.statements)
    repeat.assert_within_budget(max_queries=10, max_rows=8, max_bytes=1_000)


def test_hosted_revision_retention_does_not_cache_lock_skipped_seller(cloud):  # noqa: F811
    """A listing locked during the sweep keeps its seller uncached so the next sweep retries it."""
    from anteroom.models.listing import Listing, ListingRevision
    from anteroom.services import hosted_revision_retention
    from anteroom.services.hosted_database import SellerDatabaseSession

    _, engine = cloud
    base = datetime(2026, 9, 1)
    with SellerDatabaseSession(bind=engine, user_id=USER_ID) as db:
        db.add(Conversation(id="locked-item", title="Locked"))
        db.flush()
        for i in range(DEEP_HISTORY_REVISIONS):
            db.add(ListingRevision(
                id=f"locked-rev-{i:02d}",
                conversation_id="locked-item",
                source="user_form",
                created_at=base + timedelta(minutes=i),
                listing_json={"title": "Locked", "price": 30},
            ))
        db.add(Listing(conversation_id="locked-item", current_revision_id=f"locked-rev-{DEEP_HISTORY_REVISIONS - 1:02d}"))
        db.commit()

    clean_versions: dict[str, datetime | None] = {}
    with SellerDatabaseSession(bind=engine, user_id=USER_ID) as holder:
        holder.execute(select(Conversation.id).where(Conversation.id == "locked-item").with_for_update())
        asyncio.run(hosted_revision_retention.sweep_once(engine, clean_versions=clean_versions, step_interval=0))
        holder.rollback()
    assert USER_ID not in clean_versions

    asyncio.run(hosted_revision_retention.sweep_once(engine, clean_versions=clean_versions, step_interval=0))
    with SellerDatabaseSession(bind=engine, user_id=USER_ID) as db:
        remaining = db.scalars(select(ListingRevision.id).where(ListingRevision.conversation_id == "locked-item")).all()
    assert len(remaining) < DEEP_HISTORY_REVISIONS


def test_guard_catches_noop_seller_changes_write(cloud):  # noqa: F811
    """Meta-test: prove the guard fails if an idle step triggers a no-op seller_changes write."""
    from anteroom.services.hosted_database import SellerDatabaseSession

    _, engine = cloud
    with SellerDatabaseSession(bind=engine, user_id=USER_ID) as db:
        db.add(Conversation(id="noop-item", title="Coat"))
        db.commit()

    with IdleEgressGuard(engine) as guard:
        with guard.phase("simulated-noop-writer"):
            with SellerDatabaseSession(bind=engine, user_id=USER_ID) as db:
                row = db.get(Conversation, "noop-item")
                assert row is not None
                row.title = "Coat (re-stamped)"
                db.commit()

    with pytest.raises(AssertionError, match="seller_changes"):
        guard.assert_within_budget(max_queries=100, max_rows=100, max_bytes=100_000)


@pytest.mark.parametrize(
    ("column_label", "sql"),
    [
        ("listing_revisions.listing_json", "SELECT listing_revisions.listing_json FROM listing_revisions LIMIT 1"),
        ("job_events.payload", "SELECT job_events.payload FROM job_events LIMIT 1"),
        ("conversations.notes", "SELECT conversations.notes FROM conversations LIMIT 1"),
        ("marketplace_listings.ebay_images", "SELECT marketplace_listings.ebay_images FROM marketplace_listings LIMIT 1"),
    ],
    ids=["listing_json", "job_events_payload", "conversations_notes", "ebay_images"],
)
def test_guard_catches_accidental_heavy_column_read(cloud, column_label, sql):  # noqa: F811
    """Meta-test: prove the guard fails if an idle step reads any guarded heavy column whole."""
    _, engine = cloud
    with IdleEgressGuard(engine) as guard:
        with guard.phase("simulated-heavy-read"):
            with engine.connect() as conn:
                conn.execute(text(sql)).all()

    with pytest.raises(AssertionError, match=re.escape(column_label)):
        guard.assert_within_budget(max_queries=100, max_rows=100, max_bytes=100_000)


def test_guard_allows_narrow_json_and_note_field_extractions(cloud):  # noqa: F811
    """Meta-test: legitimate narrow SQL projections do not trigger false positives."""
    from anteroom.models.job import Job, JobEvent
    from anteroom.repositories.note_fields import SUMMARY_NOTE_KEYS, note_fields
    from anteroom.services.hosted_database import SellerDatabaseSession

    _, engine = cloud
    with SellerDatabaseSession(bind=engine, user_id=USER_ID) as db:
        db.add(Conversation(id="narrow-1", title="Tee", notes=json.dumps({"vendooStatus": "active", "sellerNotes": "x" * 500})))
        db.flush()
        db.add(Job(id="narrow-job", conversation_id="narrow-1", approved_revision_id="r1", listing_snapshot={}, status="completed"))
        db.flush()
        db.add(JobEvent(job_id="narrow-job", event_type="native_result", payload={"ok": True, "log": "y" * 500}))
        db.commit()

    with IdleEgressGuard(engine) as guard:
        with SellerDatabaseSession(bind=engine, user_id=USER_ID) as db:
            db.execute(select(Conversation.id, note_fields(Conversation.notes, db.get_bind(), SUMMARY_NOTE_KEYS))).all()
            db.execute(select(JobEvent.id, JobEvent.payload["ok"].as_string())).all()

    guard.assert_within_budget(max_queries=20, max_rows=20, max_bytes=10_000)


# Each repeated idle cycle of a seller with enabled Auto-Relist and Cloud Promotion offer rules,
# once the worker's catalog copy is warm (#2780). The relist scan still reads its due fields
# (time decides what is due) and the offer round its own checks; the items, their links and
# sales, and their listed dates are not read again. Measured local Postgres 16 per cycle:
# 74 queries, 1,318 rows, 203,718 bytes (before: 82 queries, 3,484 rows, 440,783 bytes, and
# every round announced `jobs` and `automations`).
IDLE_TICKS = 3
MAX_TICK_QUERIES = 90
MAX_TICK_ROWS = 1_500
MAX_TICK_BYTES = 240_000
# What only the worker's catalog copy reads: an idle cycle must not read any of it again.
_CATALOG_READS = {
    "listed dates from jobs": re.compile(
        r"^SELECT jobs\.conversation_id, jobs\.status, jobs\.current_step\b"),
    "listed dates from job events": re.compile(r"\bFROM job_events\b"),
    "item summaries": re.compile(r"^SELECT conversations\.id, conversations\.title, conversations\.status\b"),
    "listing links": re.compile(r"^SELECT marketplace_listings\.conversation_id, marketplace_listings\.marketplace, "
                                r"marketplace_listings\.listing_url FROM\b"),
    "listing dates": re.compile(r"^SELECT marketplace_listings\.conversation_id, marketplace_listings\.marketplace, "
                                r"marketplace_listings\.state, marketplace_listings\.created_at FROM\b"),
}


def _catalog_reads(guard: IdleEgressGuard, phase: str) -> set[str]:
    return {name for name, pattern in _CATALOG_READS.items()
            for statement_phase, sql in guard.statements if statement_phase == phase and pattern.search(sql)}


def _make_rules_due(engine, now: datetime) -> None:
    """What half an hour passing does to the rules' own stamps, without announcing anything."""
    from anteroom.models.automation import MarketplaceRelistRule
    from anteroom.models.promotion_automation import PromotionAutomation

    with Session(engine) as db:
        db.get(MarketplaceRelistRule, "relist-rule").last_run_at = now - timedelta(minutes=40)
        db.get(PromotionAutomation, "offer-rule").next_run_at = now - timedelta(minutes=1)
        db.commit()


def _relist_and_promotion_cycle(engine) -> None:
    from anteroom.services import hosted_automation_scheduler, hosted_promotion_scheduler

    assert USER_ID in hosted_automation_scheduler.due_owners(engine)
    asyncio.run(hosted_automation_scheduler.run_owner(USER_ID))
    asyncio.run(hosted_promotion_scheduler.check_cloud_sellers(engine, {USER_ID}, {}))


def test_enabled_relist_and_promotion_rules_stay_within_budget_across_idle_ticks(cloud, monkeypatch):  # noqa: F811
    """Repeated idle passes with enabled Auto-Relist and Cloud Promotion rules reuse the worker's catalog copy."""
    from anteroom.models.automation import MarketplaceRelistRule
    from anteroom.models.promotion_automation import PromotionRun
    from anteroom.services import cloud_marketplace, cloud_sessions
    from anteroom.services.hosted_database import SellerDatabaseSession

    _, engine = cloud
    now = datetime.now(UTC).replace(tzinfo=None)
    _seed_realistic_shop(engine, now)
    marketplace_calls: list[str] = []

    async def fake_cloud_execute(_marketplace, command, timeout=45):
        _ = timeout
        marketplace_calls.append(command["type"])
        if command["type"] == "marketplace.like_events":
            return {"ok": True, "events": []}
        raise AssertionError(f"An idle cycle sent a marketplace command: {command}")

    monkeypatch.setenv("ANTEROOM_CLOUD_MARKETPLACES", "poshmark")
    monkeypatch.setattr(cloud_marketplace, "execute", fake_cloud_execute)
    monkeypatch.setattr(cloud_sessions, "has_active_write_session", lambda *_args, **_kw: True)
    monkeypatch.setattr(cloud_sessions, "has_active_session", lambda *_args, **_kw: True)

    # The first cycle reads the catalog into the worker's copy.
    _make_rules_due(engine, now)
    _relist_and_promotion_cycle(engine)

    phases = []
    with IdleEgressGuard(engine) as guard:
        for tick in range(IDLE_TICKS):
            _make_rules_due(engine, now)
            phases.append(f"idle-tick-{tick}")
            with guard.phase(phases[-1]):
                _relist_and_promotion_cycle(engine)

    print(guard.summary())
    assert set(marketplace_calls) <= {"marketplace.like_events"}
    with Session(engine) as db:
        rule = db.get(MarketplaceRelistRule, "relist-rule")
        assert rule is not None and rule.last_run_at is not None and rule.last_run_at >= now
        # Every cycle ran an offer round over the whole shop, skipping listings still waiting for likes.
        rounds = db.query(PromotionRun).filter_by(automation_id="offer-rule").all()
        assert len(rounds) == IDLE_TICKS + 1 and all(run.skipped == NATIVE_LIVE + IMPORTED_LIVE for run in rounds)
    for phase in phases:
        stats = guard.phase_stats[phase]
        assert stats.queries <= MAX_TICK_QUERIES and stats.rows <= MAX_TICK_ROWS and stats.bytes <= MAX_TICK_BYTES, (
            f"{phase} exceeded the per-cycle budget: {stats}\n{guard.summary()}"
        )
        assert not _catalog_reads(guard, phase), f"{phase} re-read {_catalog_reads(guard, phase)}\n{guard.summary()}"
    guard.assert_within_budget(
        max_queries=MAX_TICK_QUERIES * IDLE_TICKS,
        max_rows=MAX_TICK_ROWS * IDLE_TICKS,
        max_bytes=MAX_TICK_BYTES * IDLE_TICKS,
    )

    # A seller's change to a listing is read on the next cycle.
    with SellerDatabaseSession(bind=engine, user_id=USER_ID) as db:
        item = db.get(Conversation, f"item-{LIVE_RANGE.start}")
        assert item is not None
        item.title = "Vintage jacket, renamed"
        db.commit()
    _make_rules_due(engine, now)
    with IdleEgressGuard(engine) as changed:
        with changed.phase("after-change"):
            _relist_and_promotion_cycle(engine)
    assert _catalog_reads(changed, "after-change") >= {"item summaries", "listed dates from jobs"}, changed.summary()
