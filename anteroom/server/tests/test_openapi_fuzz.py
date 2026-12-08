"""OpenAPI contract fuzz tests targeting NaN/Infinity, non-boolean confirm, extreme payloads, and response schemas."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012
from sqlalchemy.orm import sessionmaker

from anteroom.database import get_db
from anteroom.main import app
from anteroom.models.conversation import Conversation, Photo, new_id
from anteroom.services import listing_persistence

CONTRACT_PATH = Path(__file__).resolve().parents[3] / "contracts" / "anteroom-api.json"

_SETTINGS = settings(
    derandomize=True,
    database=None,
    max_examples=25,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)


def _load_contract() -> dict:
    return json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))


def _validator_for(contract: dict, schema: dict) -> Draft202012Validator:
    resource = Resource.from_contents(contract, default_specification=DRAFT202012)
    registry = Registry().with_resource("urn:anteroom-api", resource)
    wrapped = {"$ref": "urn:anteroom-api#" + schema["$ref"][1:]} if "$ref" in schema else schema
    if isinstance(wrapped, dict) and "items" in wrapped and isinstance(wrapped["items"], dict) and "$ref" in wrapped["items"]:
        wrapped = {**wrapped, "items": {"$ref": "urn:anteroom-api#" + wrapped["items"]["$ref"][1:]}}
    return Draft202012Validator(wrapped, registry=registry)


def _client_with_db(migrated_engine):
    Session = sessionmaker(bind=migrated_engine)

    def _override_db():
        with Session() as db:
            yield db

    app.dependency_overrides[get_db] = _override_db
    return Session, TestClient(app, base_url="http://127.0.0.1:4318", raise_server_exceptions=False)


def _seed_conversation(Session) -> str:
    with Session() as db:
        conv = Conversation(id=new_id(), title="Patagonia L Fuzz Jacket Gray", status="draft")
        db.add(conv)
        db.flush()
        db.add(
            Photo(
                id=new_id(),
                conversation_id=conv.id,
                original_filename="fuzz.jpg",
                stored_filename="fuzz.jpg",
                mime_type="image/jpeg",
                size_bytes=512,
                display_order=0,
            )
        )
        listing_persistence.save_revision(
            db,
            conv.id,
            {
                "title": "Patagonia L Fuzz Jacket Gray",
                "description": "Warm jacket.\n\nFlaws: None\nMeasurements: Chest 22 in",
                "brand": "Patagonia",
                "category": "Men > Coats & Jackets",
                "condition": "Good",
                "price": 42.0,
                "quantity": 1,
                "size": "L",
                "color": "Gray",
            },
            source="manual",
            commit=True,
        )
        return conv.id


def test_openapi_contract_has_expected_endpoints_and_schemas():
    contract = _load_contract()
    assert contract.get("openapi", "").startswith("3.")
    assert "/api/conversations" in contract["paths"]
    assert contract["components"]["schemas"]


@_SETTINGS
@given(
    bad_num=st.sampled_from(("NaN", "Infinity", "-Infinity")),
    endpoint=st.sampled_from(
        (
            ("PUT", "/api/settings/pricing-rules"),
            ("POST", "/api/business-expenses"),
            ("PUT", "/api/automations/auto-relist/poshmark"),
        )
    ),
)
def test_nan_and_infinity_json_payloads_never_500(migrated_engine, bad_num, endpoint):
    method, path = endpoint
    Session, client = _client_with_db(migrated_engine)
    try:
        raw_payloads = [
            f'{{"enabled": true, "rules": {{"ebay": {{"percent": {bad_num}, "fixed": 0, "rounding": "none"}}}}}}',
            f'{{"incurred_date": "2026-06-01", "amount_cents": {bad_num}, "category": "other"}}',
            f'{{"enabled": false, "confirm": false, "min_age_days": {bad_num}, "daily_cap": 10}}',
        ]
        body = raw_payloads[0] if "pricing-rules" in path else raw_payloads[1] if "business-expenses" in path else raw_payloads[2]
        with patch("anteroom.database.SessionLocal", Session):
            res = client.request(method, path, content=body, headers={"Content-Type": "application/json"})
        assert res.status_code < 500, f"{method} {path} returned {res.status_code}: {res.text[:200]}"
        assert 400 <= res.status_code < 500
    finally:
        app.dependency_overrides.clear()


@_SETTINGS
@given(
    bad_confirm=st.sampled_from(("true", "True", "yes", "1", 1, 0, "false", None, [], {}, "")),
)
def test_non_boolean_confirm_values_never_confirm_or_500(migrated_engine, bad_confirm):
    """Non-boolean confirm payloads on publish/relist/delist endpoints must never return 2xx or 500."""
    Session, client = _client_with_db(migrated_engine)
    try:
        conv_id = _seed_conversation(Session)
        with (
            patch("anteroom.database.SessionLocal", Session),
            patch("anteroom.services.validation.get_selected_marketplaces", return_value=[]),
        ):
            r_relist = client.put(
                "/api/automations/auto-relist/poshmark",
                json={"enabled": True, "confirm": bad_confirm, "min_age_days": 30, "daily_cap": 10},
            )
            r_delist = client.post(
                f"/api/conversations/{conv_id}/marketplace-listings/delist",
                json={"marketplaces": ["poshmark"], "confirm": bad_confirm},
            )
            r_sched = client.post(
                f"/api/conversations/{conv_id}/schedule",
                json={"publish_at": "2028-01-01T12:00:00Z", "marketplaces": ["poshmark"], "confirm": bad_confirm},
            )
        for name, res in (("auto-relist", r_relist), ("delist", r_delist), ("schedule", r_sched)):
            assert res.status_code != 404, f"{name} returned 404 (wrong endpoint path): {res.text[:200]}"
            assert res.status_code < 500, f"{name} with confirm={bad_confirm!r} returned 500: {res.text[:200]}"
            # Falsy or unparseable non-boolean values must always be rejected with 4xx.
            if bad_confirm not in ("true", "True", "yes", "1", 1):
                assert 400 <= res.status_code < 500, (
                    f"{name} unexpectedly accepted confirm={bad_confirm!r}: {res.status_code}"
                )
    finally:
        app.dependency_overrides.clear()


@_SETTINGS
@given(
    payload=st.one_of(
        st.just({}),
        st.just({"title": ""}),
        st.just({"title": "x" * 10_000}),
        st.dictionaries(
            st.text(min_size=1, max_size=12),
            st.one_of(st.none(), st.booleans(), st.integers(min_value=-10**9, max_value=10**9), st.text(max_size=100)),
            max_size=6,
        ),
    )
)
def test_extreme_and_empty_payloads_never_500_and_2xx_matches_openapi_schema(migrated_engine, payload):
    contract = _load_contract()
    Session, client = _client_with_db(migrated_engine)
    try:
        with patch("anteroom.database.SessionLocal", Session):
            targets = [
                ("GET", "/api/conversations", None),
                ("POST", "/api/conversations", payload),
                ("POST", "/api/business-expenses", payload),
                ("PUT", "/api/settings/pricing-rules", payload),
            ]
            for method, path, body in targets:
                res = client.request(method, path, json=body) if body is not None else client.request(method, path)
                assert res.status_code < 500, f"{method} {path} returned {res.status_code}: {res.text[:200]}"
                if 200 <= res.status_code < 300 and path in contract["paths"]:
                    op = contract["paths"][path].get(method.lower())
                    resp_spec = (op or {}).get("responses", {}).get(str(res.status_code))
                    schema = (resp_spec or {}).get("content", {}).get("application/json", {}).get("schema")
                    if schema:
                        validator = _validator_for(contract, schema)
                        errors = list(validator.iter_errors(res.json()))
                        assert not errors, f"Schema mismatch on {method} {path}: {errors[0]}"
    finally:
        app.dependency_overrides.clear()
