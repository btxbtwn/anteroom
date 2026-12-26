"""Tests for canonical domain marketplace helpers and AST codemods."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from anteroom.domain.marketplaces import (
    DIRECT_MARKETPLACES,
    DIRECT_MARKETPLACE_SET,
    MARKETPLACE_DISPLAY_NAMES,
)

from anteroom.models.marketplace_listing import BUSY_STATES, LIVE_STATES

ANTEROOM_ROOT = Path(__file__).resolve().parents[2]
CODEMOD_PATH = ANTEROOM_ROOT / "scripts" / "codemods" / "domain_marketplaces.py"


def _load_codemod():
    if str(ANTEROOM_ROOT) not in sys.path:
        sys.path.insert(0, str(ANTEROOM_ROOT))
    spec = importlib.util.spec_from_file_location("domain_marketplaces_codemod", CODEMOD_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["domain_marketplaces_codemod"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_domain_marketplace_constants() -> None:
    assert DIRECT_MARKETPLACE_SET == frozenset(DIRECT_MARKETPLACES)
    assert "vendoo" not in DIRECT_MARKETPLACE_SET
    assert MARKETPLACE_DISPLAY_NAMES.keys() == DIRECT_MARKETPLACE_SET
    assert MARKETPLACE_DISPLAY_NAMES["ebay"] == "eBay"
    assert set(LIVE_STATES) == {"published", "pending_review"}
    assert set(LIVE_STATES).isdisjoint(BUSY_STATES)


def test_domain_marketplaces_codemod_rewrites_literals_preserving_comments(tmp_path: Path) -> None:
    mod = _load_codemod()
    sample = tmp_path / "sample_service.py"
    sample.write_text(
        '"""Service docstring."""\n'
        "from __future__ import annotations\n"
        "from typing import Literal  # noqa: F401\n\n"
        "# Keep this comment intact!\n"
        'DirectType = Literal["ebay", "etsy", "poshmark", "mercari", "depop"]\n'
        'MARKETS = ("ebay", "etsy", "poshmark", "mercari", "depop")\n'
        'MARKET_SET = frozenset({"depop", "ebay", "etsy", "mercari", "poshmark"})\n'
        'OTHER = ("ebay", "etsy")\n',
        encoding="utf-8",
    )

    result = mod.run_codemod([sample], mod.plan_domain_marketplace_edits, write=True)
    assert str(sample) in result
    updated = sample.read_text(encoding="utf-8")
    assert "from typing import Literal  # noqa: F401\nfrom anteroom.domain.marketplaces import" in updated
    assert "# Keep this comment intact!" in updated
    assert "from anteroom.domain.marketplaces import DIRECT_MARKETPLACES, DIRECT_MARKETPLACE_SET, DirectMarketplace" in updated
    assert "DirectType = DirectMarketplace" in updated
    assert "MARKETS = DIRECT_MARKETPLACES" in updated
    assert "MARKET_SET = DIRECT_MARKETPLACE_SET" in updated
    assert 'OTHER = ("ebay", "etsy")' in updated
    # Idempotent: a second pass plans zero edits.
    assert mod.plan_domain_marketplace_edits(sample, updated) == []
