"""Fixtures for the Deterministic Simulation Testing (DST) suite."""
from __future__ import annotations

import pytest

from sim.world import SimWorld


@pytest.fixture
def sim_world_factory(migrated_engine):
    """Build deterministic SimWorld instances backed by the test's migrated_engine."""
    created: list[SimWorld] = []

    def _build(seed: int) -> SimWorld:
        world = SimWorld(migrated_engine, seed=seed)
        created.append(world)
        return world

    yield _build
    for world in created:
        world.close()
