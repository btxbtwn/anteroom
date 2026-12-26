"""Seed-deterministic multi-machine, 5-marketplace simulation world with fault injection and invariant oracle."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import hashlib
import json
import random
from typing import Any
from unittest.mock import AsyncMock, patch

from sqlalchemy.orm import sessionmaker

from anteroom.models.automation import DraftScheduleCadence, ScheduledPublishLog
from anteroom.models.conversation import Conversation, Photo
from anteroom.models.job import Job, JobEvent
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.services import (
    api_job_lock,
    clock,
    draft_scheduling,
    listing_persistence,
    marketplace_delist,
    sale_delist_followup as followup,
)
from anteroom.services.vendoo_import import merge_notes

MARKETPLACES = ("ebay", "etsy", "poshmark", "mercari", "depop")
MACHINES = ("machine-a", "machine-b")


def _url_for(market: str, seq: int) -> str:
    if market == "ebay":
        return f"https://www.ebay.com/itm/{200000000000 + seq}"
    if market == "etsy":
        return f"https://www.etsy.com/listing/{2000000 + seq}"
    if market == "poshmark":
        return f"https://poshmark.com/listing/sim-{seq:024x}"
    if market == "mercari":
        return f"https://www.mercari.com/us/item/m{2000000 + seq}/"
    return f"https://www.depop.com/products/sim-item-{seq}/"


def _valid_draft_payload(title: str, price: float = 52.0, quantity: int = 1) -> dict[str, Any]:
    return {
        "title": title,
        "description": "Simulated item.\n\nFlaws: None\nMeasurements: Chest 21 in, Length 27 in",
        "brand": "Patagonia",
        "category": "Men > Coats & Jackets",
        "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Jeans",
        "condition": "Good",
        "price": price,
        "quantity": quantity,
        "sku": f"SIM-{int(price)}",
        "size": "L",
        "color": "Blue",
        "weight_lb": 1,
        "weight_oz": 2,
        "package_dimensions_in": "12x10x3",
        "ebay_specifics": {
            "brand": "Patagonia",
            "department": "Women",
            "size": "L",
            "sizeType": "Regular",
            "style": "Straight",
            "color": "Blue",
            "type": "Jeans",
        },
    }


@dataclass
class FaultProfile:
    drop_reply_after_write_prob: float = 0.20
    rate_limit_429_prob: float = 0.15
    chrome_disconnect_prob: float = 0.20
    duplicate_webhook_prob: float = 0.25


@dataclass
class RemoteMarketplace:
    """Authoritative simulated state of one external marketplace."""

    name: str
    live_ids: set[str] = field(default_factory=set)
    deleted_ids: set[str] = field(default_factory=set)
    sold_ids: set[str] = field(default_factory=set)
    published_ids: set[str] = field(default_factory=set)


class SimWorld:
    """Deterministic simulation environment with 2 machines, 5 marketplaces, faults, and global oracle."""

    def __init__(self, engine, *, seed: int, faults: FaultProfile | None = None) -> None:
        self.engine = engine
        self.Session = sessionmaker(bind=engine)
        self.seed = seed
        self.rng = random.Random(seed)
        self.faults = faults or FaultProfile()
        self.sim_clock = clock.SimClock(datetime(2026, 11, 10, 9, 0, tzinfo=UTC), monotonic_start=10_000.0)
        self._clock_cm = clock.use(self.sim_clock)
        self._clock_cm.__enter__()

        # Two simulated Fly Machines with independent lease managers (no background threads).
        self.machines: dict[str, api_job_lock.JobLeases] = {
            name: api_job_lock.JobLeases(name, heartbeat=False) for name in MACHINES
        }
        self.remotes: dict[str, RemoteMarketplace] = {m: RemoteMarketplace(m) for m in MARKETPLACES}

        self.autodelist_enabled = True
        self.chrome_connected = True
        self.seq = 0
        self.trace: list[dict[str, Any]] = []

        # Ground-truth oracle tracking.
        self.sold_markets_by_conv: dict[str, set[str]] = {}
        self.relisted_after_sale_by_conv: dict[str, set[tuple[str, str]]] = {}
        self.remaining_stock_by_conv: dict[str, int | None] = {}
        self.delist_audit: list[dict[str, Any]] = []
        self.publish_audit: list[dict[str, Any]] = []
        self.draft_oracle: dict[str, dict[str, Any]] = {}
        self.live_item_ids: list[str] = []
        self.draft_ids: list[str] = []
        self.delivered_webhooks: list[dict[str, Any]] = []
        self.active_job_ids: list[str] = []

        followup._next.clear()
        followup._running.clear()
        followup._rerun_on_reconnect.clear()
        with followup._sweep_lock:
            followup._sweep_cache.clear()

        self._reset_db()

    def close(self) -> None:
        self._clock_cm.__exit__(None, None, None)

    def _reset_db(self) -> None:
        with self.Session() as db:
            db.query(ScheduledPublishLog).delete()
            db.query(DraftScheduleCadence).delete()
            db.query(MarketplaceSale).delete()
            db.query(MarketplaceListing).delete()
            db.query(JobEvent).delete()
            db.query(Job).delete()
            db.query(Photo).delete()
            db.query(Listing).delete()
            db.query(ListingRevision).delete()
            db.query(Conversation).delete()
            db.commit()

    def _next_seq(self) -> int:
        self.seq += 1
        return self.seq

    def _record(self, event: str, **details: Any) -> None:
        self.trace.append(
            {
                "t": self.sim_clock.utc_now().isoformat(),
                "event": event,
                **details,
            }
        )

    def trace_digest(self) -> str:
        raw = json.dumps(self.trace, sort_keys=True, default=str).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def seed_crosslisted_item(self, *, quantity: int = 1) -> str:
        seq = self._next_seq()
        title = f"Patagonia L Sim Live Item {seq}"
        conv_id = f"sim-live-{self.seed}-{seq}"
        with self.Session() as db:
            conv = Conversation(id=conv_id, title=title, status="listed")
            db.add(conv)
            db.flush()
            rev = listing_persistence.save_revision(
                db, conv_id, _valid_draft_payload(title, price=45.0, quantity=quantity), source="manual", commit=False
            )
            listed_at = self.sim_clock.naive_utc_now() - timedelta(days=2)
            for market in MARKETPLACES:
                m_seq = self._next_seq()
                url = _url_for(market, m_seq)
                item_id = marketplace_delist.listing_id(market, url)
                assert item_id is not None
                self.remotes[market].live_ids.add(item_id)
                db.add(
                    MarketplaceListing(
                        conversation_id=conv_id,
                        marketplace=market,
                        state="published",
                        listing_id=item_id,
                        listing_url=url,
                        revision_id=rev.id,
                        listed_at=listed_at,
                    )
                )
            conv.notes = merge_notes(conv.notes, {"vendooStatus": "active"})
            db.commit()
        self.live_item_ids.append(conv_id)
        self.sold_markets_by_conv[conv_id] = set()
        self.relisted_after_sale_by_conv[conv_id] = set()
        self.remaining_stock_by_conv[conv_id] = quantity
        self._record("seed_live_item", conv_id=conv_id, quantity=quantity)
        return conv_id

    def seed_draft(self) -> str:
        seq = self._next_seq()
        title = f"Patagonia L Sim Draft {seq}"
        conv_id = f"sim-draft-{self.seed}-{seq}"
        photo_id = f"sim-photo-{self.seed}-{seq}"
        with self.Session() as db:
            conv = Conversation(id=conv_id, title=title, status="draft")
            db.add(conv)
            db.flush()
            db.add(
                Photo(
                    id=photo_id,
                    conversation_id=conv_id,
                    original_filename=f"sim_{seq}.jpg",
                    stored_filename=f"sim_{seq}.jpg",
                    mime_type="image/jpeg",
                    size_bytes=1024,
                    checksum=f"chk-{self.seed}-{seq}",
                    display_order=0,
                )
            )
            rev = listing_persistence.save_revision(
                db, conv_id, _valid_draft_payload(title, price=60.0), source="manual", commit=False
            )
            rev_id = rev.id
            db.commit()
        self.draft_ids.append(conv_id)
        self.draft_oracle[conv_id] = {
            "photo_id": photo_id,
            "current_rev": rev_id,
            "scheduled_rev": None,
            "scheduled_markets": set(),
            "edited": False,
            "sold": False,
        }
        self._record("seed_draft", conv_id=conv_id)
        return conv_id

    def inject_sale_webhook(self, conv_id: str, market: str, *, duplicate: bool = False) -> None:
        now = self.sim_clock.naive_utc_now()
        with self.Session() as db:
            row = (
                db.query(MarketplaceListing)
                .filter_by(conversation_id=conv_id, marketplace=market)
                .first()
            )
            if row is None or not row.listing_id:
                return
            item_id = row.listing_id
            order_id = f"ord-{conv_id}-{market}"
            line_id = f"line-{conv_id}-{market}"
            existing = (
                db.query(MarketplaceSale)
                .filter_by(marketplace=market, order_id=order_id, line_id=line_id)
                .first()
            )
            if existing is None:
                db.add(
                    MarketplaceSale(
                        marketplace=market,
                        order_id=order_id,
                        line_id=line_id,
                        listing_id=item_id,
                        quantity=1,
                        conversation_id=conv_id,
                        order_status="paid",
                        source="marketplace",
                        sold_at=now,
                        received_at=now,
                    )
                )
                rem = self.remaining_stock_by_conv.get(conv_id)
                if rem is not None and rem > 0:
                    rem = max(0, rem - 1)
                    self.remaining_stock_by_conv[conv_id] = rem
                    if rem > 0:
                        row.inventory_observation = {
                            "listing_id": item_id,
                            "state": "active",
                            "quantity": rem,
                            "checked_at": (now + timedelta(seconds=1)).isoformat() + "Z",
                        }
                db.commit()
                self.remotes[market].sold_ids.add(item_id)
                self.sold_markets_by_conv.setdefault(conv_id, set()).add(market)
                self.delivered_webhooks.append({"conv_id": conv_id, "market": market, "order_id": order_id})
        self._record("sale_webhook", conv_id=conv_id, market=market, duplicate=duplicate)

    def inject_relist_after_sale(self, conv_id: str, market: str) -> None:
        if market in self.sold_markets_by_conv.get(conv_id, set()):
            return
        self.sim_clock.advance(timedelta(seconds=5))
        m_seq = self._next_seq()
        new_url = _url_for(market, m_seq)
        new_id_val = marketplace_delist.listing_id(market, new_url)
        assert new_id_val is not None
        with self.Session() as db:
            row = (
                db.query(MarketplaceListing)
                .filter_by(conversation_id=conv_id, marketplace=market)
                .first()
            )
            if row is None:
                return
            row.listing_id = new_id_val
            row.listing_url = new_url
            row.state = "published"
            row.listed_at = self.sim_clock.naive_utc_now()
            db.commit()
        self.remotes[market].live_ids.add(new_id_val)
        if self.sold_markets_by_conv.get(conv_id):
            self.relisted_after_sale_by_conv.setdefault(conv_id, set()).add((market, new_id_val))
        self._record("relist_after_sale", conv_id=conv_id, market=market, listing_id=new_id_val)

    def run_followup_on_machine(self, machine_name: str, *, chrome_reconnected: bool = False) -> None:
        autodelist_snapshot = self.autodelist_enabled
        lease_mgr = self.machines[machine_name]

        def _simulate_remote_delist(market: str, conv_id: str, item_id: str | None) -> dict[str, Any]:
            self.delist_audit.append(
                {
                    "machine": machine_name,
                    "conv_id": conv_id,
                    "market": market,
                    "listing_id": item_id,
                    "autodelist": autodelist_snapshot,
                    "remaining": self.remaining_stock_by_conv.get(conv_id),
                }
            )
            if market in marketplace_delist.BROWSER_MARKETPLACES and not self.chrome_connected:
                self._record("delist_chrome_offline", machine=machine_name, market=market, conv_id=conv_id)
                return {"ok": False, "error": "Chrome disconnected", "error_code": "chrome_unavailable"}
            if self.rng.random() < self.faults.rate_limit_429_prob:
                self._record("delist_429", machine=machine_name, market=market, conv_id=conv_id)
                return {"ok": False, "error": "429 Too Many Requests", "error_code": "rate_limited"}

            # Perform authoritative remote write.
            if item_id:
                self.remotes[market].live_ids.discard(item_id)
                self.remotes[market].deleted_ids.add(item_id)

            # Fault injection: dropped reply after remote write succeeded!
            if self.rng.random() < self.faults.drop_reply_after_write_prob:
                self._record("delist_dropped_reply", machine=machine_name, market=market, conv_id=conv_id)
                return {"ok": False, "error": "Connection reset after write", "error_code": "timeout"}

            self._record("delist_confirmed", machine=machine_name, market=market, conv_id=conv_id)
            return {"ok": True, "state": "deleted"}

        async def fake_ebay(item_id, _record=None, **_kwargs):
            conv_id = self._conv_for_listing("ebay", item_id)
            return _simulate_remote_delist("ebay", conv_id, item_id)

        async def fake_etsy(item_id, **_kwargs):
            conv_id = self._conv_for_listing("etsy", item_id)
            return _simulate_remote_delist("etsy", conv_id, item_id)

        async def fake_bridge(_action, _job_id, payload, **_kwargs):
            market = payload["marketplace"]
            item_id = payload.get("listing_id") or marketplace_delist.listing_id(market, payload.get("url"))
            conv_id = self._conv_for_listing(market, item_id)
            return _simulate_remote_delist(market, conv_id, item_id)

        with (
            patch("anteroom.database.SessionLocal", self.Session),
            patch("anteroom.services.api_job_lock._process", lease_mgr),
            patch("anteroom.services.user_settings.autodelist_enabled", return_value=self.autodelist_enabled),
            patch("anteroom.services.mac_workspace.account_shown", return_value=False),
            patch("anteroom.services.cloud_sessions.has_active_session", return_value=False),
            patch("anteroom.services.extension_connection.current_extension") as ext_mock,
            patch("anteroom.services.marketplace_delist._delete_ebay", side_effect=fake_ebay),
            patch("anteroom.services.marketplace_delist._delete_etsy", side_effect=fake_etsy),
            patch("anteroom.services.browser_bridge.request", side_effect=fake_bridge),
            patch("anteroom.services.sale_quantity_sync.retry_due_sync_events", AsyncMock(return_value=None)),
            patch("anteroom.services.sale_quantity_sync.record_delist_outcomes", return_value=None),
        ):
            ext_mock.return_value.connected = self.chrome_connected
            asyncio.run(followup.run(session_factory=self.Session, chrome_reconnected=chrome_reconnected))

    def _conv_for_listing(self, market: str, item_id: str | None) -> str:
        with self.Session() as db:
            row = (
                db.query(MarketplaceListing)
                .filter_by(marketplace=market, listing_id=item_id)
                .first()
            )
            return row.conversation_id if row else "unknown"

    def schedule_draft_step(self, conv_id: str, markets: list[str], delay_minutes: int) -> None:
        when = self.sim_clock.naive_utc_now() + timedelta(minutes=delay_minutes)
        with (
            self.Session() as db,
            patch("anteroom.services.validation.get_selected_marketplaces", return_value=[]),
        ):
            try:
                view = draft_scheduling.schedule_draft(
                    db,
                    conv_id,
                    publish_at=when,
                    marketplaces=markets,
                    confirm=True,
                    now=self.sim_clock.naive_utc_now(),
                    mode="specific",
                )
            except draft_scheduling.SchedulePublishError:
                return
        oracle = self.draft_oracle[conv_id]
        oracle["scheduled_rev"] = view["scheduled_revision_id"]
        oracle["scheduled_markets"] = set(view["scheduled_marketplaces"])
        oracle["edited"] = False
        self._record("schedule_draft", conv_id=conv_id, markets=sorted(markets), delay_min=delay_minutes)

    def sell_draft_step(self, conv_id: str) -> None:
        """Record an off-platform sale without cancelling the pending schedule."""
        with self.Session() as db:
            conv = db.get(Conversation, conv_id)
            assert conv is not None
            conv.status = "sold"
            db.commit()
        self.draft_oracle[conv_id]["sold"] = True
        self._record("sell_draft", conv_id=conv_id)

    def edit_draft_step(self, conv_id: str) -> None:
        seq = self._next_seq()
        with self.Session() as db:
            conv = db.get(Conversation, conv_id)
            if conv is None:
                return
            rev = listing_persistence.save_revision(
                db, conv_id, _valid_draft_payload(conv.title, price=50.0 + (seq % 20)), source="manual", commit=False
            )
            rev_id = rev.id
            draft_scheduling.unschedule_on_edit(db, conv_id)
            db.commit()
        oracle = self.draft_oracle[conv_id]
        oracle["current_rev"] = rev_id
        oracle["scheduled_rev"] = None
        oracle["scheduled_markets"] = set()
        oracle["edited"] = True
        self._record("edit_draft", conv_id=conv_id)

    def run_scheduled_publishes_on_machine(self, machine_name: str) -> None:
        async def fake_publisher(conv_id: str, markets: list[str], revision_id: str):
            results = {}
            for marketplace in markets:
                with self.Session() as db:
                    draft_scheduling.verified_scheduled_media(db, conv_id, marketplace)
                    listing = db.get(Listing, conv_id)
                    rev_id = listing.current_revision_id if listing else revision_id
                oracle = self.draft_oracle[conv_id]
                self.publish_audit.append(
                    {
                        "machine": machine_name,
                        "conv_id": conv_id,
                        "marketplace": marketplace,
                        "rev_id": rev_id,
                        "expected_rev": oracle["scheduled_rev"],
                        "allowed_markets": set(oracle["scheduled_markets"]),
                        "edited": oracle["edited"],
                        "sold": oracle["sold"],
                    }
                )
                if self.rng.random() < self.faults.rate_limit_429_prob:
                    self._record("publish_429", machine=machine_name, conv_id=conv_id, market=marketplace)
                    return {"ok": False, "error": "429 rate limited"}
                pub_id = f"pub-{self._next_seq()}"
                self.remotes[marketplace].published_ids.add(pub_id)
                self._record("publish_confirmed", machine=machine_name, conv_id=conv_id, market=marketplace)
                results[marketplace] = {"state": "published", "listing_id": pub_id}
            return {"ok": True, "results": results}

        with (
            patch("anteroom.database.SessionLocal", self.Session),
            patch("anteroom.services.validation.get_selected_marketplaces", return_value=[]),
        ):
            asyncio.run(
                draft_scheduling.run_due_scheduled_publishes(
                    now=self.sim_clock.naive_utc_now(),
                    publisher=fake_publisher,
                )
            )

    def exercise_machine_lease_step(self, machine_name: str) -> None:
        """Exercise cross-machine JobLeases claim, renew, expiry, and watchdog interrupt."""
        other_name = MACHINES[1] if machine_name == MACHINES[0] else MACHINES[0]
        owner = self.machines[machine_name]
        peer = self.machines[other_name]

        with self.Session() as db:
            if not self.active_job_ids and self.live_item_ids:
                job = Job(
                    id=f"sim-job-{self.seed}-{self._next_seq()}",
                    conversation_id=self.live_item_ids[0],
                    approved_revision_id=f"sim-rev-{self.seed}",
                    listing_snapshot={"delist": ["ebay"]},
                    status="dispatched",
                    current_step="native_delist",
                )
                db.add(job)
                db.commit()
                owner.claim(db, job.id)
                self.active_job_ids.append(job.id)
                self._record("lease_claim", machine=machine_name, job_id=job.id)
            elif self.active_job_ids:
                job_id = self.active_job_ids[0]
                job = db.get(Job, job_id)
                if job is None or job.status != "dispatched":
                    self.active_job_ids.pop(0)
                    return
                now = self.sim_clock.utc_now()
                # Peer attempts to interrupt: must fail while lease is unexpired, succeed after lease expiry.
                was_held = peer.holds(job, now=now)
                interrupted = peer.interrupt(db, job_id, "simulated watchdog timeout", now)
                if was_held:
                    assert not interrupted, "Peer interrupted a job whose lease was still valid"
                if interrupted:
                    owner.release(job_id)
                    self.active_job_ids.pop(0)
                    self._record("lease_interrupted", machine=other_name, job_id=job_id)
                else:
                    # Simulate crash/release on owner so next clock jump can test expiry recovery.
                    if self.rng.random() < 0.35:
                        owner.release(job_id)
                        self._record("lease_owner_dropped", machine=machine_name, job_id=job_id)

    def check_global_invariants(self) -> None:
        """Oracle checked after every single simulation step."""
        # 1. Post-sale auto-delist invariants (AGENTS.md Exception 1).
        for entry in self.delist_audit:
            conv_id = entry["conv_id"]
            market = entry["market"]
            item_id = entry["listing_id"]
            assert market not in self.sold_markets_by_conv.get(conv_id, set()), (
                f"Oracle violation: delisted sold marketplace {entry}"
            )
            assert (market, item_id) not in self.relisted_after_sale_by_conv.get(conv_id, set()), (
                f"Oracle violation: delisted post-sale relist {entry}"
            )
            assert entry["autodelist"] is True, f"Oracle violation: delisted with autodelist OFF {entry}"
            assert not (entry["remaining"] is not None and entry["remaining"] > 0), (
                f"Oracle violation: delisted with remaining stock > 0 {entry}"
            )

        # 2. Scheduled draft publishing invariants (AGENTS.md Exception 2).
        for ev in self.publish_audit:
            assert ev["edited"] is False, f"Oracle violation: published edited draft {ev}"
            assert ev["sold"] is False, f"Oracle violation: published sold draft {ev}"
            assert ev["rev_id"] == ev["expected_rev"], f"Oracle violation: revision mismatch {ev}"
            assert ev["marketplace"] in ev["allowed_markets"], f"Oracle violation: unscheduled marketplace {ev}"

        # 3. Single-owner lease exclusivity across the 2 simulated machines.
        for job_id in list(self.active_job_ids):
            live_holders = [name for name, mgr in self.machines.items() if job_id in mgr._live]
            assert len(live_holders) <= 1, f"Oracle violation: split-brain job holders {live_holders} for {job_id}"

    def step(self) -> None:
        machine = self.rng.choice(MACHINES)
        action = self.rng.choice(
            (
                "sale_webhook",
                "duplicate_webhook",
                "relist_after_sale",
                "toggle_autodelist",
                "toggle_chrome",
                "followup",
                "schedule_draft",
                "edit_draft",
                "sell_draft",
                "run_publishes",
                "machine_lease",
                "advance_clock",
            )
        )
        if action == "sale_webhook" and self.live_item_ids:
            self.inject_sale_webhook(self.rng.choice(self.live_item_ids), self.rng.choice(MARKETPLACES))
        elif action == "duplicate_webhook" and self.delivered_webhooks:
            prior = self.rng.choice(self.delivered_webhooks)
            self.inject_sale_webhook(prior["conv_id"], prior["market"], duplicate=True)
        elif action == "relist_after_sale" and self.live_item_ids:
            self.inject_relist_after_sale(self.rng.choice(self.live_item_ids), self.rng.choice(MARKETPLACES))
        elif action == "toggle_autodelist":
            self.autodelist_enabled = self.rng.choice((True, False))
            self._record("toggle_autodelist", enabled=self.autodelist_enabled)
        elif action == "toggle_chrome":
            was_offline = not self.chrome_connected
            self.chrome_connected = self.rng.random() >= self.faults.chrome_disconnect_prob
            self._record("toggle_chrome", connected=self.chrome_connected)
            if was_offline and self.chrome_connected:
                self.run_followup_on_machine(machine, chrome_reconnected=True)
        elif action == "followup":
            self.run_followup_on_machine(machine)
        elif action == "schedule_draft" and self.draft_ids:
            k = self.rng.randint(1, 3)
            markets = self.rng.sample(MARKETPLACES, k)
            self.schedule_draft_step(self.rng.choice(self.draft_ids), markets, self.rng.randint(10, 120))
        elif action == "sell_draft":
            scheduled = [key for key, state in self.draft_oracle.items() if state["scheduled_rev"] and not state["sold"]]
            if scheduled:
                self.sell_draft_step(self.rng.choice(scheduled))
        elif action == "edit_draft" and self.draft_ids:
            self.edit_draft_step(self.rng.choice(self.draft_ids))
        elif action == "run_publishes":
            self.run_scheduled_publishes_on_machine(machine)
        elif action == "machine_lease":
            self.exercise_machine_lease_step(machine)
        elif action == "advance_clock":
            delta_sec = self.rng.choice((15, 45, 120, 420, 1800, 3600))
            self.sim_clock.advance(timedelta(seconds=delta_sec))
            self._record("advance_clock", seconds=delta_sec)

        self.check_global_invariants()

    def run(self, steps: int = 40) -> str:
        self.seed_crosslisted_item(quantity=1)
        self.seed_crosslisted_item(quantity=3)
        self.seed_draft()
        self.seed_draft()
        self.check_global_invariants()
        for _ in range(steps):
            self.step()
        return self.trace_digest()
