#!/usr/bin/env python3
"""Backend test files that inspect frontend, public, e2e, or extension source files.

When a change touches only those paths (and not backend runtime/tests), CI and
check.sh run this fast SQLite contract subset instead of the full SQLite and
Postgres backend suites. A meta-test in test_ci_changed_components.py enforces
that any new backend test reading those directories is listed here.
"""

from __future__ import annotations

SOURCE_CONTRACT_TESTS: tuple[str, ...] = (
    "server/tests/test_ai_key_providers.py",
    "server/tests/test_api_contract.py",
    "server/tests/test_audit_fixes.py",
    "server/tests/test_bridge_approvals.py",
    "server/tests/test_bridge_config.py",
    "server/tests/test_chrome_web_store.py",
    "server/tests/test_cli_and_evaluator_inputs.py",
    "server/tests/test_config.py",
    "server/tests/test_desktop.py",
    "server/tests/test_hosted_browser_relay.py",
    "server/tests/test_listing_sheet.py",
    "server/tests/test_marketplace_value_matrix.py",
    "server/tests/test_mcp_feedback_tools.py",
    "server/tests/test_repo_invariants.py",
)

if __name__ == "__main__":
    print("\n".join(SOURCE_CONTRACT_TESTS))
