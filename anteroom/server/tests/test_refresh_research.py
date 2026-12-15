import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from anteroom.services import comp_research, listing_provider, provider_deadlines, refresh_research
from anteroom.services.sold_comps import SoldComp, SoldCompsReport, format_sold_comps

LISTING = {
    "brand": "Acme", "category_path": ["Women", "Jeans"], "price": 80,
    "title": "Acme jeans", "description": "Faded knee. Inseam 29 inches.",
    "notes": "private", "ebay_specifics": {"title": "marketplace override"},
}
COPY = {"title": "Acme denim jeans", "description": LISTING["description"], "tags": ["denim"]}


def sale(item, price):
    return SoldComp(price, "eBay", "Acme jeans", f"https://www.ebay.com/itm/{item}" if item else "")


def test_fresh_sold_only_midpoint_with_live_ceiling_and_no_forced_raise(monkeypatch):
    report = SoldCompsReport("jeans", "search", [sale(1, 10), sale(2, 20), sale(3, 30), sale(None, 90)])
    search = AsyncMock(return_value=format_sold_comps(report))
    monkeypatch.setattr(comp_research, "research_comps_for_fields", search)
    assert asyncio.run(refresh_research.sold_prices(LISTING)) == (20, 27)
    assert search.call_args.args[0]["brand"] == "Acme"
    report.live = [sale(4, 21), sale(5, 22), sale(6, 23)]
    search.return_value = format_sold_comps(report)
    assert asyncio.run(refresh_research.sold_prices(LISTING)) == (20, 22)
    assert search.await_count == 2


@pytest.mark.parametrize("sold", [
    [], [sale(1, 10), sale(2, 20), sale(None, 30)],
    [sale(1, 10), sale(2, 20), sale("slug/2?tracking=yes", 30)],
])
def test_reject_summary_active_only_and_unverified_sales(monkeypatch, sold):
    report = SoldCompsReport("jeans", "search", sold, market="$40-$60", live=[sale(i, 50) for i in range(4, 7)])
    monkeypatch.setattr(comp_research, "research_comps_for_fields", AsyncMock(return_value=format_sold_comps(report)))
    assert asyncio.run(refresh_research.sold_prices(LISTING)) is None


def test_lookup_unavailable(monkeypatch):
    monkeypatch.setattr(comp_research, "research_comps_for_fields", AsyncMock(side_effect=TimeoutError))
    assert asyncio.run(refresh_research.sold_prices(LISTING)) is None


def provider_reply(monkeypatch, reply):
    messages = []

    class Provider:
        async def chat(self, prompt, *, stream):
            messages.extend(prompt)
            yield reply

    monkeypatch.setattr(listing_provider, "managed_task_provider", lambda task: None)
    monkeypatch.setattr(listing_provider, "get_listing_provider", lambda: provider_deadlines.with_deadlines(Provider()))
    return messages


def test_rewrite_sends_only_general_facts(monkeypatch):
    messages = provider_reply(monkeypatch, json.dumps(COPY))
    assert asyncio.run(refresh_research.rewrite(LISTING)) == COPY
    assert "flaws" in messages[0]["content"] and "measurements" in messages[0]["content"]
    assert LISTING["description"] in messages[1]["content"]
    assert "private" not in str(messages) and "marketplace override" not in str(messages)


@pytest.mark.parametrize("change", [
    {"price": 90}, {"description": " "}, {"title": 1}, {"tags": "denim"}, {"tags": [1]}, {"tags": [" "]},
])
def test_rewrite_rejects_invalid_fields(monkeypatch, change):
    provider_reply(monkeypatch, json.dumps(COPY | change))
    with pytest.raises(ValueError, match="invalid"):
        asyncio.run(refresh_research.rewrite(LISTING))


def test_rewrite_rejects_non_json_without_echoing_response(monkeypatch):
    provider_reply(monkeypatch, "private provider response")
    with pytest.raises(ValueError, match="invalid") as error:
        asyncio.run(refresh_research.rewrite(LISTING))
    assert "private" not in str(error.value)


def test_managed_rewrite_stall_closes_stream(monkeypatch):
    closed = asyncio.Event()

    class Managed:
        async def structured_chat(self, messages, schema):
            assert set(schema["required"]) == set(COPY)
            try:
                await asyncio.sleep(5)
                yield json.dumps(COPY)
            finally:
                closed.set()

    def managed(task):
        assert task == "field_edit"
        return provider_deadlines.with_deadlines(Managed())

    monkeypatch.setattr(listing_provider, "managed_task_provider", managed)
    monkeypatch.setattr(provider_deadlines, "STREAM_IDLE_SEC", 0.01)
    with pytest.raises(RuntimeError, match="could not rewrite"):
        asyncio.run(asyncio.wait_for(refresh_research.rewrite(LISTING), 1))
    assert closed.is_set()
