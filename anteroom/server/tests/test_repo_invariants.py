"""Executable checks for repository invariants formerly enforced only by AGENTS.md prose."""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[3]
ANTEROOM_ROOT = ROOT / "anteroom"
MODELS_DIR = ANTEROOM_ROOT / "server" / "anteroom" / "models"
FRONTEND_SRC = ANTEROOM_ROOT / "src"

# Legacy pre-migration columns in database.py. This record may only shrink;
# every new column belongs in an Alembic revision.
FROZEN_BACKFILLED_COLUMNS: dict[str, set[str]] = {
    "conversations": {"settled_at", "unsettled_at"},
    "field_registry": {"options_source"},
    "marketplace_listings": {"executor"},
}

# Legacy layer-boundary exemptions in pyproject.toml. This record may only shrink;
# never suppress a new upward import between layers.
FROZEN_IMPORT_LINTER_IGNORES: frozenset[str] = frozenset({
    "anteroom.database -> anteroom.services.schema_migrations",
    "anteroom.database -> anteroom.services.service_context",
    "anteroom.repositories.hosted_drafts -> anteroom.services.background_tasks",
    "anteroom.repositories.hosted_drafts -> anteroom.services.hosted_fields",
    "anteroom.repositories.inventory_imports -> anteroom.services.marketplace_identity",
    "anteroom.repositories.queries -> anteroom.services.activity",
    "anteroom.repositories.queries -> anteroom.services.draft_cache",
    "anteroom.repositories.queries -> anteroom.services.item_status",
    "anteroom.repositories.queries -> anteroom.services.streaming",
    "anteroom.repositories.queries -> anteroom.services.vendoo_import",
    "anteroom.services.automation_actions -> anteroom.routes.chat",
    "anteroom.services.background_worker -> anteroom.routes.chat",
    "anteroom.services.marketplace_accounts -> anteroom.desktop",
})

FORBIDDEN_INFRA_PACKAGES: frozenset[str] = frozenset({
    "bullmq",
    "celery",
    "ioredis",
    "mongodb",
    "mongoose",
    "motor",
    "pymongo",
    "redis",
})


def _package_name(requirement: str) -> str:
    match = re.match(r"^\s*([A-Za-z0-9_.-]+)", requirement)
    assert match, f"Could not parse requirement name from {requirement!r}"
    return match.group(1).lower().replace("_", "-")


def test_backfilled_columns_never_grows() -> None:
    """New schema changes go through Alembic revisions, never BACKFILLED_COLUMNS."""
    from anteroom.database import BACKFILLED_COLUMNS

    added: list[str] = []
    for table, columns in BACKFILLED_COLUMNS.items():
        allowed = FROZEN_BACKFILLED_COLUMNS.get(table, set())
        for column in columns:
            if column not in allowed:
                added.append(f"{table}.{column}")
    assert not added, (
        "Do not add entries to BACKFILLED_COLUMNS in database.py; write an Alembic revision instead: "
        f"{sorted(added)}"
    )


def test_models_use_mapped_column_not_legacy_column() -> None:
    """SQLAlchemy ORM models use Mapped[...] = mapped_column(...), never legacy Column(...)."""
    violations: list[str] = []
    for path in sorted(MODELS_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("sqlalchemy"):
                if any(alias.name == "Column" for alias in node.names):
                    violations.append(f"{path.name}:{node.lineno}: imports legacy sqlalchemy.Column")
            elif isinstance(node, ast.Call):
                func = node.func
                if (isinstance(func, ast.Name) and func.id == "Column") or (
                    isinstance(func, ast.Attribute) and func.attr == "Column"
                ):
                    violations.append(f"{path.name}:{node.lineno}: calls legacy Column(...)")
    assert not violations, (
        "Use SQLAlchemy 2.0 Mapped[...] = mapped_column(...) in models/: " + "; ".join(violations)
    )


def test_no_unapproved_infrastructure_dependencies() -> None:
    """Do not introduce Redis, MongoDB, or Celery without explicit approval."""
    pyproject = tomllib.loads((ANTEROOM_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    declared_python: set[str] = {_package_name(req) for req in pyproject["project"]["dependencies"]}
    for reqs in pyproject["project"].get("optional-dependencies", {}).values():
        declared_python.update(_package_name(req) for req in reqs)
    for reqs in pyproject.get("dependency-groups", {}).values():
        declared_python.update(_package_name(req) for req in reqs)

    bad_python = sorted(declared_python & FORBIDDEN_INFRA_PACKAGES)
    assert not bad_python, f"Unapproved infrastructure Python dependencies in pyproject.toml: {bad_python}"

    for pkg_json_path in (ANTEROOM_ROOT / "package.json", ROOT / "webhook-relay" / "package.json"):
        pkg = json.loads(pkg_json_path.read_text(encoding="utf-8"))
        declared_js: set[str] = set()
        for key in ("dependencies", "devDependencies", "optionalDependencies"):
            declared_js.update(name.lower() for name in pkg.get(key, {}))
        bad_js = sorted(declared_js & FORBIDDEN_INFRA_PACKAGES)
        assert not bad_js, f"Unapproved infrastructure JS dependencies in {pkg_json_path.relative_to(ROOT)}: {bad_js}"


def test_desktop_only_dependencies_do_not_leak_into_core_or_hosted() -> None:
    """Mac-only packages stay in the desktop extra so the hosted image installs without them."""
    pyproject = tomllib.loads((ANTEROOM_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    core = {_package_name(req) for req in pyproject["project"]["dependencies"]}
    extras = pyproject["project"]["optional-dependencies"]
    hosted = {_package_name(req) for req in extras.get("hosted", [])}
    desktop = {_package_name(req) for req in extras.get("desktop", [])}

    leaked = sorted((core | hosted) & desktop)
    assert not leaked, f"Desktop-only packages must not be declared in core or hosted dependencies: {leaked}"


def test_import_linter_ignore_list_only_shrinks() -> None:
    """Never suppress a new layer violation in pyproject.toml's import-linter ignore_imports."""
    pyproject = tomllib.loads((ANTEROOM_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    contracts = pyproject["tool"]["importlinter"]["contracts"]
    actual = set(contracts[0].get("ignore_imports", []))
    added = sorted(actual - FROZEN_IMPORT_LINTER_IGNORES)
    assert not added, (
        "Do not add new exemptions to tool.importlinter ignore_imports; fix the layer direction instead: "
        f"{added}"
    )
    removed = sorted(FROZEN_IMPORT_LINTER_IGNORES - actual)
    assert not removed, (
        "Recorded import-linter exemptions were fixed; remove them from FROZEN_IMPORT_LINTER_IGNORES too: "
        f"{removed}"
    )


def test_local_server_binds_loopback_only() -> None:
    """The Mac app binds only to 127.0.0.1; non-loopback ANTEROOM_HOST values are rejected at import."""
    from anteroom import config

    assert config.HOST == "127.0.0.1"
    env = {k: v for k, v in os.environ.items() if k != "ANTEROOM_HOST"}
    env["ANTEROOM_HOST"] = "0.0.0.0"
    result = subprocess.run(
        [sys.executable, "-c", "import anteroom.config"],
        cwd=ANTEROOM_ROOT / "server",
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "127.0.0.1" in result.stderr


def test_frontend_does_not_hardcode_app_version() -> None:
    """The UI reads the version from the API; never hardcode anteroom/VERSION in frontend source."""
    version = (ANTEROOM_ROOT / "VERSION").read_text(encoding="utf-8").strip()
    assert re.fullmatch(r"\d+\.\d+\.\d+", version)
    hits: list[str] = []
    for path in sorted(FRONTEND_SRC.rglob("*")):
        if not path.is_file() or ".test." in path.name or path.suffix not in {".ts", ".tsx", ".css"}:
            continue
        if version in path.read_text(encoding="utf-8"):
            hits.append(path.relative_to(ROOT).as_posix())
    assert not hits, f"Frontend source hardcodes VERSION ({version}); read it from the API instead: {hits}"


def test_publish_update_delist_and_opt_in_automations_default_safe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Core publishing invariant: explicit confirm & named marketplaces; all opt-in automations default OFF."""
    from anteroom.models.automation import MarketplaceRelistRule
    from anteroom.routes.marketplace_listings import DelistRequest
    from anteroom.routes.native_marketplaces import ResetRequest
    from anteroom.services import mcp_marketplace_tools, mcp_tokens, subscriptions, user_settings
    from anteroom.services.native_marketplaces import ListRequest

    # Ad-hoc routes require explicit confirmation (strict boolean, never coerced) and named marketplaces.
    assert ListRequest(revision_id="rev-1").confirm is False
    assert DelistRequest(marketplaces=["ebay"]).confirm is False
    assert ResetRequest().confirm is False
    for coerced in ("true", "yes", 1):
        with pytest.raises(ValidationError):
            ListRequest(revision_id="rev-1", confirm=coerced)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            DelistRequest(marketplaces=["ebay"], confirm=coerced)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            ResetRequest(confirm=coerced)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        DelistRequest(marketplaces=[], confirm=True)

    # Hosted monthly cap enforcement stays off by default.
    assert subscriptions.PLAN_LIMITS_ENFORCED is False

    # Exception 1 (post-sale auto-delist / auto-adjust quantity): off by default.
    monkeypatch.setattr(user_settings, "read_settings", lambda: {})
    assert user_settings.autodelist_enabled() is False
    assert user_settings.auto_adjust_quantity_enabled() is False

    # Exception 3 (auto-relist): off by default at the ORM column level.
    enabled_col = MarketplaceRelistRule.__table__.c.enabled
    assert enabled_col.default is not None
    assert enabled_col.default.arg is False

    # Exception 4 (MCP marketplace tools): permission defaults to "none"; mutating tools require confirm + explicit enum.
    assert mcp_tokens.DEFAULT_PERMISSIONS["marketplaces"] == "none"
    assert mcp_tokens.stored_permissions({})["marketplaces"] == "none"
    tools_by_name = {tool["name"]: tool for tool in mcp_marketplace_tools.TOOLS}
    for name in ("publish_listing", "send_unsent_edits", "delist_listing"):
        schema = tools_by_name[name]["inputSchema"]
        assert "confirm" in schema["required"], f"MCP tool {name} must require confirm"
        assert "marketplaces" in schema["required"], f"MCP tool {name} must require explicit marketplaces"
        enum = schema["properties"]["marketplaces"]["items"]["enum"]
        assert "all" not in enum, f"MCP tool {name} must never accept 'all'"


def test_desktop_validation_errors_reject_non_finite_floats_without_500() -> None:
    """Raw JSON NaN/Infinity inputs return 422 on the desktop app, never a 500 JSON encoding crash."""
    from fastapi.testclient import TestClient

    from anteroom.main import app

    client = TestClient(app, base_url="http://127.0.0.1:4318", raise_server_exceptions=False)
    headers = {"Content-Type": "application/json", "Origin": "http://127.0.0.1:4318"}
    for bad_number in ("NaN", "Infinity", "-Infinity"):
        raw = (
            '{"revision_id":"rev-1","confirm":true,"etsy_package":'
            f'{{"item_weight":{bad_number},"item_length":1,"item_width":1,"item_height":1,'
            '"item_weight_unit":"oz","item_dimensions_unit":"in"}}'
        )
        resp = client.post(
            "/api/conversations/conv-invalid/native-marketplaces/etsy/list",
            content=raw,
            headers=headers,
        )
        assert resp.status_code == 422, f"Expected 422 for {bad_number}, got {resp.status_code}: {resp.text}"
        body = resp.json()
        assert isinstance(body.get("detail"), list) and body["detail"]


def test_agents_md_stays_concise() -> None:
    """Keep root AGENTS.md concise (<= 2048 bytes) and avoid nested component AGENTS.md files."""
    root_agents = ROOT / "AGENTS.md"
    assert root_agents.is_file(), "Root AGENTS.md must exist"
    size = root_agents.stat().st_size
    assert size <= 2048, (
        f"Root AGENTS.md grew to {size} bytes (limit 2048). Enforce rules in tests/lints instead of adding prose."
    )
    ignored_parts = {".git", ".venv", "node_modules", "dist", "build", ".pytest_cache"}
    nested = [
        path.relative_to(ROOT).as_posix()
        for path in sorted(ROOT.rglob("AGENTS.md"))
        if path != root_agents and not (set(path.parts) & ignored_parts)
    ]
    assert not nested, f"Nested AGENTS.md files are disallowed (keep instructions minimal at root): {nested}"
