"""The sale banner is the Mac's. A hosted process's output is the Fly.io log."""
import asyncio
import logging
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import sessionmaker

from anteroom import database, desktop
from anteroom.models.conversation import Conversation
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.services import marketplace_accounts
from anteroom.services.service_context import ServiceContext, use

TITLE = "Zanzibar Quilted Chore Coat"


@pytest.fixture
def sold(tmp_path):
    """One recorded sale of a titled item, in a database of its own."""
    database.load_models()
    engine = database.make_engine(f"sqlite:///{tmp_path / 'sales.db'}")
    database.Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    with sessions() as db:
        db.add(Conversation(id="coat", title=TITLE))
        db.add(MarketplaceSale(id="sale", marketplace="ebay", listing_id="123456789012",
                               order_id="order", line_id="line", quantity=1, conversation_id="coat"))
        db.commit()
    yield sessions
    engine.dispose()


@pytest.fixture
def commands(monkeypatch):
    """The programs a banner would start, as on a Mac that has osascript."""
    started = []
    monkeypatch.setattr(desktop.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(desktop.subprocess, "run", lambda command, **_kwargs: started.append(command))
    return started


def test_hosted_sale_writes_no_item_title_to_output_or_logs(sold, commands, monkeypatch, capfd, caplog):
    monkeypatch.setenv("ANTEROOM_HOSTED", "1")
    caplog.set_level(logging.DEBUG)
    settings = SimpleNamespace(read=dict, read_fresh=dict)
    with use(ServiceContext("seller", sold, settings=settings, secrets=None, photos=None)):
        asyncio.run(marketplace_accounts.announce_sales(["sale"], session_factory=sold))

    output = capfd.readouterr()
    written = output.out + output.err + caplog.text
    assert TITLE not in written
    assert "Sold on" not in written
    assert commands == []
    # Every step before the banner ran; none of them failed and was swallowed.
    assert [record for record in caplog.records if record.name.startswith("anteroom")] == []


def test_mac_sale_still_shows_the_desktop_notification(sold, commands, monkeypatch, capfd):
    monkeypatch.delenv("ANTEROOM_HOSTED", raising=False)
    monkeypatch.setattr(database, "_local_sessions", sold)
    asyncio.run(marketplace_accounts.announce_sales(["sale"], session_factory=sold))

    message = f"Sold on eBay: {TITLE}. Open Anteroom to delist it elsewhere."
    assert capfd.readouterr().out == message + "\n"
    [command] = commands
    assert command[:2] == ["osascript", "-e"]
    assert "display notification (item 1 of argv) with title (item 2 of argv)" in command[2]
    assert command[3:] == [message, "Anteroom"]
