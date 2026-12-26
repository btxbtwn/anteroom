from datetime import timedelta

import pytest

from anteroom.services import draft_scheduling
from sim.world import MACHINES


def test_simulator_detects_interrupt_of_live_owner(sim_world_factory, monkeypatch):
    world = sim_world_factory(3321)
    world.seed_crosslisted_item()
    world.exercise_machine_lease_step(MACHINES[0])
    monkeypatch.setattr(world.machines[MACHINES[1]], "interrupt", lambda *_: True)
    with pytest.raises(AssertionError, match="Peer interrupted"):
        world.exercise_machine_lease_step(MACHINES[0])


@pytest.mark.parametrize("bypass_guard", [False, True])
def test_sold_scheduled_draft_cannot_publish(sim_world_factory, monkeypatch, bypass_guard):
    world = sim_world_factory(3321)
    draft = world.seed_draft()
    world.schedule_draft_step(draft, ["ebay"], 15)
    assert world.draft_oracle[draft]["scheduled_rev"]
    world.sell_draft_step(draft)
    world.sim_clock.advance(timedelta(minutes=16))
    if bypass_guard:
        monkeypatch.setattr(draft_scheduling, "_is_sold_or_has_sale", lambda *_: False)
    world.run_scheduled_publishes_on_machine(MACHINES[1])
    assert world.draft_oracle[draft]["sold"]
    if bypass_guard:
        with pytest.raises(AssertionError, match="published sold draft"):
            world.check_global_invariants()
    else:
        assert not world.publish_audit
        world.check_global_invariants()
