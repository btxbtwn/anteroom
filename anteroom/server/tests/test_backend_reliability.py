"""Background steps fail visibly and closed, and prompts follow the seller's own formulas."""
from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import patch

from anteroom.services import automations


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def filter(self, *_args):
        return self

    def all(self):
        return self.rows


def test_a_sale_whose_stock_cannot_be_read_counts_as_sold(caplog):
    db = SimpleNamespace(query=lambda _model: _Rows([SimpleNamespace(marketplace="ebay", listing_id="1")]))
    with patch("anteroom.services.sale_inventory.stock_after_sale", side_effect=RuntimeError("bad row")), \
            caplog.at_level(logging.ERROR, logger="anteroom.automations"):
        assert automations._sold_marketplaces(db, "conv-1") == {"ebay"}
    assert "conv-1" in caplog.text
