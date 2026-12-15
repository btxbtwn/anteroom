"""Executable checks for repository invariants formerly enforced only by AGENTS.md prose."""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import tomllib
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[3]
ANTEROOM_ROOT = ROOT / "anteroom"
SERVER_APP_DIR = ANTEROOM_ROOT / "server" / "anteroom"
MODELS_DIR = SERVER_APP_DIR / "models"
FRONTEND_SRC = ANTEROOM_ROOT / "src"
IOS_SOURCES_DIR = ROOT / "anteroom-ios" / "Sources"

# Legacy pre-migration columns in database.py. This record may only shrink;
# every new column belongs in an Alembic revision.
FROZEN_BACKFILLED_COLUMNS: dict[str, set[str]] = {
    "conversations": {"settled_at", "unsettled_at"},
    "field_registry": {"options_source"},
    "marketplace_listings": {"executor"},
}

# Legacy layer-boundary exemptions in pyproject.toml, keyed by contract name.
# Every set here may only shrink; never suppress a new architecture violation.
FROZEN_IMPORT_LINTER_IGNORES_BY_CONTRACT: dict[str, frozenset[str]] = {
    "Routes, then services, then repositories, then models": frozenset({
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
    }),
    "Routes do not import models directly": frozenset({
        "anteroom.routes.ad_spend -> anteroom.models.ad_spend",
        "anteroom.routes.assistant -> anteroom.models.assistant",
        "anteroom.routes.assistant -> anteroom.models.listing_evidence",
        "anteroom.routes.automations -> anteroom.models.automation",
        "anteroom.routes.business_expenses -> anteroom.models.business_expense",
        "anteroom.routes.catalog -> anteroom.models.catalog",
        "anteroom.routes.catalog -> anteroom.models.listing_values",
        "anteroom.routes.conversations -> anteroom.models.conversation",
        "anteroom.routes.conversations -> anteroom.models.job",
        "anteroom.routes.conversations -> anteroom.models.listing_evidence",
        "anteroom.routes.conversations -> anteroom.models.marketplace_listing",
        "anteroom.routes.ebay -> anteroom.models.ebay_action",
        "anteroom.routes.health -> anteroom.models.conversation",
        "anteroom.routes.health -> anteroom.models.job",
        "anteroom.routes.hosted_account_import -> anteroom.models.conversation",
        "anteroom.routes.hosted_attachments -> anteroom.models.assistant",
        "anteroom.routes.hosted_browser_relay -> anteroom.models.job",
        "anteroom.routes.hosted_direct_listing -> anteroom.models.listing_values",
        "anteroom.routes.hosted_listing_videos -> anteroom.models.conversation",
        "anteroom.routes.hosted_listing_videos -> anteroom.models.listing_video",
        "anteroom.routes.hosted_photos -> anteroom.models.conversation",
        "anteroom.routes.hosted_prices -> anteroom.models.conversation",
        "anteroom.routes.hosted_tasks -> anteroom.models.background_task",
        "anteroom.routes.hosted_tasks -> anteroom.models.conversation",
        "anteroom.routes.hosted_workspace -> anteroom.models.background_task",
        "anteroom.routes.hosted_workspace -> anteroom.models.conversation",
        "anteroom.routes.hosted_workspace -> anteroom.models.job",
        "anteroom.routes.hosted_workspace -> anteroom.models.listing",
        "anteroom.routes.hosted_workspace -> anteroom.models.marketplace_listing",
        "anteroom.routes.jobs -> anteroom.models.conversation",
        "anteroom.routes.listing_videos -> anteroom.models.conversation",
        "anteroom.routes.listing_videos -> anteroom.models.job",
        "anteroom.routes.listing_videos -> anteroom.models.listing_video",
        "anteroom.routes.listings -> anteroom.models.listing_evidence",
        "anteroom.routes.marketplace_accounts -> anteroom.models.conversation",
        "anteroom.routes.marketplace_accounts -> anteroom.models.marketplace_sale",
        "anteroom.routes.measurements -> anteroom.models.conversation",
        "anteroom.routes.photos -> anteroom.models.conversation",
        "anteroom.routes.sale_calendar -> anteroom.models.sale_event",
        "anteroom.routes.seller_email_alerts -> anteroom.models.conversation",
        "anteroom.routes.updates -> anteroom.models.job",
        "anteroom.routes.vendoo_api -> anteroom.models.listing_values",
    }),
    "Hosted modules do not import desktop-only modules": frozenset({
        "anteroom.services.hosted_provider -> anteroom.services.keychain",
        "anteroom.services.hosted_sales_scheduler -> anteroom.services.keychain",
    }),
    "Lower layers do not import app entrypoints": frozenset(),
    "Routes do not import sibling routes": frozenset({
        "anteroom.routes.* -> anteroom.routes.api_contract",
        "anteroom.services.automation_actions -> anteroom.routes.chat",
        "anteroom.services.background_worker -> anteroom.routes.chat",
        "anteroom.services.marketplace_accounts -> anteroom.desktop",
        "anteroom.routes.assistant -> anteroom.routes.attachments",
        "anteroom.routes.assistant -> anteroom.routes.hosted_tasks",
        "anteroom.routes.chat -> anteroom.routes.attachments",
        "anteroom.routes.chat -> anteroom.routes.conversations",
        "anteroom.routes.hosted_automations -> anteroom.routes.automations",
        "anteroom.routes.hosted_automations -> anteroom.routes.errors",
        "anteroom.routes.hosted_browser_relay -> anteroom.routes.jobs",
        "anteroom.routes.hosted_direct_listing -> anteroom.routes.marketplace_listings",
        "anteroom.routes.hosted_direct_listing -> anteroom.routes.native_marketplaces",
        "anteroom.routes.hosted_direct_listing -> anteroom.routes.vendoo_api",
        "anteroom.routes.hosted_marketplace_accounts -> anteroom.routes.ebay",
        "anteroom.routes.hosted_marketplace_accounts -> anteroom.routes.etsy",
        "anteroom.routes.hosted_marketplace_accounts -> anteroom.routes.marketplace_accounts",
        "anteroom.routes.hosted_marketplaces -> anteroom.routes.ebay",
        "anteroom.routes.hosted_marketplaces -> anteroom.routes.ebay_offers",
        "anteroom.routes.hosted_marketplaces -> anteroom.routes.etsy",
        "anteroom.routes.hosted_marketplaces -> anteroom.routes.marketplace_accounts",
        "anteroom.routes.hosted_photos -> anteroom.routes.hosted_workspace",
        "anteroom.routes.hosted_settings -> anteroom.routes.ai_keys",
        "anteroom.routes.hosted_settings -> anteroom.routes.mac_inference",
        "anteroom.routes.hosted_settings -> anteroom.routes.settings",
        "anteroom.routes.hosted_tasks -> anteroom.routes.attachments",
        "anteroom.routes.hosted_workspace -> anteroom.routes.hosted_direct_listing",
        "anteroom.routes.hosted_workspace -> anteroom.routes.hosted_tasks",
        "anteroom.routes.hosted_workspace -> anteroom.routes.marketplace_accounts",
        "anteroom.routes.hosted_workspace -> anteroom.routes.settings",
        "anteroom.routes.mcp -> anteroom.routes.chat",
        "anteroom.routes.mcp -> anteroom.routes.mcp_photo_uploads",
        "anteroom.routes.photos -> anteroom.routes.conversations",
        "anteroom.routes.settings -> anteroom.routes.mac_inference",
        "anteroom.routes.subscriptions -> anteroom.routes.operator_usage",
    }),
}

# Interactive Mac launcher/installer subprocess calls in desktop.py without timeout=.
# Shrink-only cap; zero unguarded calls are allowed outside desktop.py.
MAX_DESKTOP_UNTIMED_SUBPROCESS_CALLS = 14

# Cross-module imports of _private symbols in server/anteroom/. Shrink-only cap.
MAX_CROSS_MODULE_PRIVATE_IMPORTS = 122

# @unchecked Sendable annotations in anteroom-ios/Sources/. Shrink-only cap.
MAX_IOS_UNCHECKED_SENDABLE = 4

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
    """Never suppress a new architecture violation in any pyproject.toml import-linter contract."""
    pyproject = tomllib.loads((ANTEROOM_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    contracts = pyproject["tool"]["importlinter"]["contracts"]
    by_name = {c["name"]: c for c in contracts}
    assert set(by_name) == set(FROZEN_IMPORT_LINTER_IGNORES_BY_CONTRACT), (
        "Update FROZEN_IMPORT_LINTER_IGNORES_BY_CONTRACT when adding or renaming import-linter contracts: "
        f"extra={sorted(set(by_name) - set(FROZEN_IMPORT_LINTER_IGNORES_BY_CONTRACT))}, "
        f"missing={sorted(set(FROZEN_IMPORT_LINTER_IGNORES_BY_CONTRACT) - set(by_name))}"
    )
    for name, contract in by_name.items():
        expected = FROZEN_IMPORT_LINTER_IGNORES_BY_CONTRACT[name]
        actual = set(contract.get("ignore_imports", []))
        added = sorted(actual - expected)
        assert not added, (
            f"Do not add new exemptions to import-linter contract {name!r}; fix the dependency instead: {added}"
        )
        removed = sorted(expected - actual)
        assert not removed, (
            f"Recorded exemptions in {name!r} were fixed; remove them from FROZEN_IMPORT_LINTER_IGNORES_BY_CONTRACT too: "
            f"{removed}"
        )

    # Every hosted* Python module must be covered by the hosted-isolation contract.
    hosted_contract = by_name["Hosted modules do not import desktop-only modules"]
    declared_hosted = set(hosted_contract.get("source_modules", []))
    actual_hosted: set[str] = set()
    for path in SERVER_APP_DIR.rglob("*.py"):
        if "migrations" in path.parts:
            continue
        rel = path.relative_to(SERVER_APP_DIR.parent).with_suffix("")
        parts = list(rel.parts)
        if parts[-1] == "__init__":
            continue
        if "hosted" in parts[-1]:
            actual_hosted.add(".".join(parts))
    missing_hosted = sorted(actual_hosted - declared_hosted)
    assert not missing_hosted, (
        "Add new hosted* modules to 'Hosted modules do not import desktop-only modules' in pyproject.toml: "
        f"{missing_hosted}"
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


def test_external_httpx_and_subprocess_calls_specify_timeout() -> None:
    """Every httpx and subprocess call in server/anteroom/ must carry an explicit timeout=."""
    httpx_methods = {"Client", "AsyncClient", "get", "post", "put", "patch", "delete", "request"}
    subprocess_methods = {"run", "check_output", "check_call"}
    violations: list[str] = []
    desktop_subprocess_untimed: list[str] = []

    for path in sorted(SERVER_APP_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(SERVER_APP_DIR).as_posix()
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
            ):
                continue
            mod, attr = node.func.value.id, node.func.attr
            is_httpx = mod == "httpx" and attr in httpx_methods
            is_subproc = mod == "subprocess" and attr in subprocess_methods
            if not (is_httpx or is_subproc):
                continue
            if any(kw.arg == "timeout" for kw in node.keywords):
                continue
            label = f"{rel}:{node.lineno}: {mod}.{attr}(...) missing timeout="
            if rel == "desktop.py" and is_subproc:
                desktop_subprocess_untimed.append(label)
            else:
                violations.append(label)

    assert not violations, "Add an explicit timeout= to external calls:\n" + "\n".join(violations)
    assert len(desktop_subprocess_untimed) <= MAX_DESKTOP_UNTIMED_SUBPROCESS_CALLS, (
        f"Untimed desktop.py subprocess calls grew ({len(desktop_subprocess_untimed)} > "
        f"{MAX_DESKTOP_UNTIMED_SUBPROCESS_CALLS}):\n" + "\n".join(desktop_subprocess_untimed)
    )


def test_no_top_level_python_import_cycles() -> None:
    """server/anteroom/ must have zero top-level module import cycles (Tarjan SCC)."""
    modules: dict[str, Path] = {}
    for path in sorted(SERVER_APP_DIR.rglob("*.py")):
        rel = path.relative_to(SERVER_APP_DIR.parent).with_suffix("")
        parts = list(rel.parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        modules[".".join(parts)] = path

    def _top_level_deps(path: Path, mod: str) -> set[str]:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        deps: set[str] = set()

        def _visit(node: ast.AST) -> None:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                return
            if isinstance(node, ast.Import):
                for alias in node.names:
                    deps.add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level > 0:
                    pkg = mod.split(".")
                    if path.name != "__init__.py":
                        pkg = pkg[:-1]
                    pkg = pkg[: len(pkg) - (node.level - 1)]
                    base = ".".join(pkg + ([base] if base else []))
                deps.add(base)
                for alias in node.names:
                    if alias.name != "*":
                        deps.add(f"{base}.{alias.name}" if base else alias.name)
            for child in ast.iter_child_nodes(node):
                _visit(child)

        for stmt in tree.body:
            _visit(stmt)
        return {dep for dep in deps if dep in modules and dep != mod}

    graph = {mod: _top_level_deps(path, mod) for mod, path in modules.items()}
    index = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    cycles: list[list[str]] = []

    def _strongconnect(vertex: str) -> None:
        nonlocal index
        indices[vertex] = lowlink[vertex] = index
        index += 1
        stack.append(vertex)
        on_stack.add(vertex)
        for neighbor in sorted(graph.get(vertex, ())):
            if neighbor not in indices:
                _strongconnect(neighbor)
                lowlink[vertex] = min(lowlink[vertex], lowlink[neighbor])
            elif neighbor in on_stack:
                lowlink[vertex] = min(lowlink[vertex], indices[neighbor])
        if lowlink[vertex] == indices[vertex]:
            component: list[str] = []
            while True:
                member = stack.pop()
                on_stack.remove(member)
                component.append(member)
                if member == vertex:
                    break
            if len(component) > 1:
                cycles.append(sorted(component))

    for vertex in sorted(graph):
        if vertex not in indices:
            _strongconnect(vertex)

    assert not cycles, f"Top-level Python import cycles detected: {cycles}"


def test_cross_module_private_imports_only_shrink() -> None:
    """Cap cross-module imports of _private symbols so encapsulation debt never grows."""
    hits: list[str] = []
    for path in sorted(SERVER_APP_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(SERVER_APP_DIR).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("anteroom"):
                for alias in node.names:
                    if alias.name.startswith("_") and not alias.name.startswith("__"):
                        hits.append(f"{rel}:{node.lineno} -> {node.module}.{alias.name}")
    assert len(hits) <= MAX_CROSS_MODULE_PRIVATE_IMPORTS, (
        f"Cross-module _private imports grew ({len(hits)} > {MAX_CROSS_MODULE_PRIVATE_IMPORTS}); "
        "promote shared helpers to public names instead of importing _private symbols:\n"
        + "\n".join(hits[:25])
    )


def test_no_raw_shutil_copy_of_sqlite_database() -> None:
    """Never back up SQLite with shutil.copy*; use VACUUM INTO instead."""
    db_markers = ("DB_PATH", "DATABASE_PATH", "studio.db")
    violations: list[str] = []
    for path in sorted(SERVER_APP_DIR.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        rel = path.relative_to(SERVER_APP_DIR).as_posix()
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "shutil"
                and node.func.attr.startswith("copy")
            ):
                segment = ast.get_source_segment(source, node) or ""
                if any(marker in segment for marker in db_markers):
                    violations.append(f"{rel}:{node.lineno}: {segment}")
    assert not violations, "Back up SQLite with VACUUM INTO, never shutil.copy*:\n" + "\n".join(violations)


def test_dated_compatibility_shims_not_expired() -> None:
    """Flag explicit dated transition shims once their removal date has passed."""
    pattern = re.compile(r"(?:until|after|COMPAT-UNTIL:)\s*(202\d-\d{2}-\d{2})", re.IGNORECASE)
    today = datetime.now(UTC).date()
    expired: list[str] = []
    scan_roots = (
        SERVER_APP_DIR,
        FRONTEND_SRC,
        ROOT / "anteroom-extension",
        ROOT / "webhook-relay" / "src",
        IOS_SOURCES_DIR,
    )
    suffixes = {".py", ".ts", ".tsx", ".js", ".cjs", ".mjs", ".swift"}
    for base in scan_roots:
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.suffix not in suffixes:
                continue
            if any(part in {"node_modules", "dist", "migrations"} for part in path.parts):
                continue
            for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                for match in pattern.finditer(line):
                    cutoff = date.fromisoformat(match.group(1))
                    if cutoff < today:
                        expired.append(f"{path.relative_to(ROOT).as_posix()}:{lineno}: {match.group(0)} ({line.strip()})")
    assert not expired, (
        "Dated compatibility shim transition window has passed; remove the shim or update its dated window:\n"
        + "\n".join(expired)
    )


def test_ios_swift_safety_invariants() -> None:
    """Linux-runnable iOS safety check: zero try!/as!, and shrink-only @unchecked Sendable."""
    assert IOS_SOURCES_DIR.is_dir(), f"Expected iOS sources at {IOS_SOURCES_DIR}"
    try_bang: list[str] = []
    as_bang: list[str] = []
    unchecked_sendable: list[str] = []
    for path in sorted(IOS_SOURCES_DIR.rglob("*.swift")):
        rel = path.relative_to(IOS_SOURCES_DIR).as_posix()
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("//", 1)[0]
            if re.search(r"\btry!", code):
                try_bang.append(f"{rel}:{lineno}")
            if re.search(r"\bas!", code):
                as_bang.append(f"{rel}:{lineno}")
            if "@unchecked Sendable" in code:
                unchecked_sendable.append(f"{rel}:{lineno}")
    assert not try_bang, f"Remove force-try (try!) from iOS sources: {try_bang}"
    assert not as_bang, f"Remove force-cast (as!) from iOS sources: {as_bang}"
    assert len(unchecked_sendable) <= MAX_IOS_UNCHECKED_SENDABLE, (
        f"@unchecked Sendable count grew ({len(unchecked_sendable)} > {MAX_IOS_UNCHECKED_SENDABLE}): "
        f"{unchecked_sendable}"
    )


def test_doc_script_and_workflow_paths_exist() -> None:
    """Backticked script and workflow paths in AGENTS.md, pyproject.toml, and docs/ci.md must exist."""
    path_re = re.compile(r"`([A-Za-z0-9_./-]+\.(?:py|sh|mjs|cjs|js|yml|yaml))`")
    docs = (
        ROOT / "AGENTS.md",
        ANTEROOM_ROOT / "pyproject.toml",
        ROOT / "docs" / "ci.md",
    )
    missing: list[str] = []
    for doc in docs:
        for lineno, line in enumerate(doc.read_text(encoding="utf-8").splitlines(), 1):
            for match in path_re.finditer(line):
                ref = match.group(1)
                if ref.startswith("*.") or "<" in ref:
                    continue
                if "/" in ref:
                    candidates = (
                        ROOT / ref,
                        ANTEROOM_ROOT / ref,
                        SERVER_APP_DIR / ref,
                    )
                    exists = any(candidate.exists() for candidate in candidates)
                else:
                    candidates = (
                        ROOT / ref,
                        ROOT / ".github" / "workflows" / ref,
                        ROOT / ".github" / "scripts" / ref,
                        ANTEROOM_ROOT / "scripts" / ref,
                        SERVER_APP_DIR / ref,
                        ANTEROOM_ROOT / "server" / "tests" / ref,
                        ROOT / "anteroom-extension" / "tests" / ref,
                    )
                    exists = any(candidate.exists() for candidate in candidates) or any(
                        (ROOT / "anteroom-extension" / "tools").rglob(ref)
                    )
                if not exists:
                    missing.append(f"{doc.relative_to(ROOT).as_posix()}:{lineno}: `{ref}`")
    assert not missing, "Fix stale script/workflow references in docs:\n" + "\n".join(missing)


def test_domain_marketplace_record_matches_model_fields() -> None:
    """MarketplaceListingRecord TypedDict stays aligned with MarketplaceListing FIELDS."""
    from anteroom.domain.marketplaces import DIRECT_MARKETPLACES, MARKETPLACE_DISPLAY_NAMES, MarketplaceListingRecord
    from anteroom.models.marketplace_listing import FIELDS

    assert set(MARKETPLACE_DISPLAY_NAMES) == set(DIRECT_MARKETPLACES)
    assert set(MarketplaceListingRecord.__annotations__) == set(FIELDS)


def test_safety_sensitive_feature_flags_default_false() -> None:
    """Every safety-sensitive feature flag in the central registry defaults OFF."""
    from anteroom.services import feature_flags

    unsafe = [
        name
        for name, flag in feature_flags.FLAGS.items()
        if flag.safety_sensitive and (flag.default or flag.rollout_percent > 0 or flag.allow_sellers)
    ]
    assert not unsafe, f"Safety-sensitive feature flags must default off with 0% rollout: {unsafe}"


def test_extension_relay_and_cloud_runner_checks_wired_in_check_sh_and_ci() -> None:
    """Keep extension tsc, webhook-relay lint/typecheck, cloud-runner lint, and domain format wired in both places."""
    check_sh = (ROOT / "check.sh").read_text(encoding="utf-8")
    ci_yml = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    required_checks = (
        "tsc --noEmit -p anteroom-extension/tsconfig.json",
        "lint:cloud-runner",
        "ruff format --check server/anteroom/domain",
        "npm run lint",
        "npm run typecheck",
    )
    for snippet in required_checks:
        assert snippet in check_sh, f"Missing {snippet!r} in check.sh"
        assert snippet in ci_yml, f"Missing {snippet!r} in .github/workflows/ci.yml"


def test_agents_md_stays_within_prompt_budget() -> None:
    """Keep AGENTS.md concise so enforceable rules migrate into deterministic checks instead of prompt bloat."""
    agents_bytes = len((ROOT / "AGENTS.md").read_bytes())
    assert agents_bytes <= 20_000, f"AGENTS.md is {agents_bytes} bytes (budget 20000); move enforceable rules into tests"


def test_inline_lint_and_type_suppressions_never_grow() -> None:
    """Ratchet inline lint/type suppressions so agents cannot copy-paste them across the codebase."""
    noqa_re = re.compile(r"#\s*noqa\b")
    type_ignore_re = re.compile(r"#\s*(?:type|pyright):\s*ignore\b")
    noqa_count = 0
    type_ignore_count = 0
    for path in sorted(SERVER_APP_DIR.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        noqa_count += len(noqa_re.findall(text))
        type_ignore_count += len(type_ignore_re.findall(text))

    assert noqa_count <= 186, (
        f"Python `# noqa` count grew to {noqa_count} (ratchet <= 186). "
        "Fix the underlying lint issue instead of copying `# noqa` suppressions."
    )
    assert type_ignore_count <= 36, (
        f"Python `# type: ignore` / `# pyright: ignore` count grew to {type_ignore_count} (ratchet <= 36). "
        "Narrow types cleanly instead of adding new type-ignore comments."
    )

    js_lint_re = re.compile(r"(?:eslint|oxlint)-disable")
    ts_ignore_re = re.compile(r"@ts-(?:ignore|expect-error)")
    js_lint_count = 0
    ts_ignore_hits: list[str] = []
    for base in (ANTEROOM_ROOT / "src", ROOT / "anteroom-extension"):
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if path.suffix not in {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}:
                continue
            if any(part in {"node_modules", "dist"} for part in path.parts):
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            js_lint_count += len(js_lint_re.findall(text))
            for lineno, line in enumerate(text.splitlines(), 1):
                if ts_ignore_re.search(line):
                    ts_ignore_hits.append(f"{path.relative_to(ROOT).as_posix()}:{lineno}")
    assert js_lint_count <= 10, (
        f"JS/TS lint suppression count grew to {js_lint_count} (ratchet <= 10). "
        "Fix the underlying lint rule instead of copying disable comments."
    )
    assert not ts_ignore_hits, "Do not introduce @ts-ignore / @ts-expect-error suppressions:\n" + "\n".join(
        ts_ignore_hits
    )
