"""Deterministic Simulation Testing (DST) scenarios with multi-machine & fault injection."""
from __future__ import annotations

from datetime import timedelta

import pytest

from sim.world import FaultProfile, SimWorld


@pytest.mark.parametrize("seed", [101, 202, 303, 404, 505])
def test_deterministic_simulation_preserves_all_automation_invariants(sim_world_factory, seed):
    world = sim_world_factory(seed)
    digest = world.run(steps=45)
    assert len(digest) == 64
    assert len(world.trace) >= 20


def test_simulation_is_strictly_seed_reproducible(migrated_engine):
    world_a = SimWorld(migrated_engine, seed=777)
    try:
        digest_a = world_a.run(steps=35)
    finally:
        world_a.close()

    world_b = SimWorld(migrated_engine, seed=777)
    try:
        digest_b = world_b.run(steps=35)
    finally:
        world_b.close()

    assert digest_a == digest_b


def test_dropped_reply_and_chrome_disconnect_recovery_converges_safely(migrated_engine):
    """Under aggressive dropped replies + 429s + Chrome disconnects, retries converge without violating invariants."""
    faults = FaultProfile(
        drop_reply_after_write_prob=0.5,
        rate_limit_429_prob=0.3,
        chrome_disconnect_prob=0.4,
        duplicate_webhook_prob=0.5,
    )
    world = SimWorld(migrated_engine, seed=9001, faults=faults)
    try:
        conv_id = world.seed_crosslisted_item(quantity=1)
        world.inject_sale_webhook(conv_id, "ebay")
        # Duplicate webhook on second machine must be harmless.
        world.inject_sale_webhook(conv_id, "ebay", duplicate=True)
        # Relist on Poshmark after the sale: must NEVER be delisted even across retries.
        world.inject_relist_after_sale(conv_id, "poshmark")

        # Run alternating machines while advancing clock across backoff intervals.
        for i in range(12):
            world.chrome_connected = i % 2 == 1
            world.run_followup_on_machine("machine-a" if i % 2 == 0 else "machine-b", chrome_reconnected=world.chrome_connected)
            world.sim_clock.advance(timedelta(minutes=15))
            world.check_global_invariants()

        # Verify eBay (sold marketplace) was never delisted.
        assert all(ev["market"] != "ebay" for ev in world.delist_audit)
    finally:
        world.close()
