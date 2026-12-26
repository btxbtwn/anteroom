from types import SimpleNamespace

from anteroom.services import seller_catalog_cache


def _fake_db(seller_id: str):
    return SimpleNamespace(user_id=seller_id)


def test_catalog_cache_bounds_sellers_and_evicts_idle_entries(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(seller_catalog_cache.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(seller_catalog_cache, "_key", lambda db: ("hosted", db.user_id))
    monkeypatch.setattr(seller_catalog_cache, "_writing_catalog", lambda _db: False)
    monkeypatch.setattr(seller_catalog_cache, "_version", lambda _db: ())

    assert seller_catalog_cache.MAX_SELLERS == 32
    assert seller_catalog_cache.MAX_AGE_S >= 1800.0
    assert seller_catalog_cache.IDLE_TTL_S == 1800.0

    # Cap total cached sellers at MAX_SELLERS, evicting least-recently-used first.
    for index in range(seller_catalog_cache.MAX_SELLERS + 5):
        seller_catalog_cache.current(_fake_db(f"seller-{index}"))
    assert len(seller_catalog_cache._catalogs) == seller_catalog_cache.MAX_SELLERS
    assert ("hosted", "seller-0") not in seller_catalog_cache._catalogs
    assert ("hosted", f"seller-{seller_catalog_cache.MAX_SELLERS + 4}") in seller_catalog_cache._catalogs

    # Active sellers stay cached across IDLE_TTL_S while idle sellers are swept from the LRU head.
    seller_catalog_cache.reset()
    clock[0] = 0.0
    alice = seller_catalog_cache.current(_fake_db("alice"))
    bob = seller_catalog_cache.current(_fake_db("bob"))
    assert alice is not None and bob is not None

    clock[0] = seller_catalog_cache.IDLE_TTL_S * 0.5
    assert seller_catalog_cache.current(_fake_db("alice")) is alice

    clock[0] = seller_catalog_cache.IDLE_TTL_S + 1.0
    assert seller_catalog_cache.current(_fake_db("alice")) is alice
    assert ("hosted", "bob") not in seller_catalog_cache._catalogs
    assert ("hosted", "alice") in seller_catalog_cache._catalogs

    # Even an actively polled seller still refreshes once MAX_AGE_S elapses since built_at.
    clock[0] = seller_catalog_cache.MAX_AGE_S - 10.0
    assert seller_catalog_cache.current(_fake_db("alice")) is alice
    clock[0] = seller_catalog_cache.MAX_AGE_S
    refreshed = seller_catalog_cache.current(_fake_db("alice"))
    assert refreshed is not None and refreshed is not alice
