"""Signed remote config for safe non-executable Anteroom Bridge parameters (#2697)."""
import base64
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from test_hosted_drafts import cloud  # noqa: F401
from test_seller_ownership import migration_engine  # noqa: F401
from test_seller_sessions import jwks, signing_keys  # noqa: F401
from anteroom.services import bridge_config

EXTENSION = Path(__file__).resolve().parents[3] / "anteroom-extension"


@pytest.fixture
def config_key(monkeypatch):
    """A dedicated P-256 key made for this test, never shared with command approvals."""
    private = ec.generate_private_key(ec.SECP256R1())
    pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    monkeypatch.setenv(bridge_config.KEY_ENV, pem)
    monkeypatch.delenv(bridge_config.CONFIG_ENV, raising=False)
    monkeypatch.delenv(bridge_config.REV_ENV, raising=False)
    monkeypatch.delenv(bridge_config.MIN_BRIDGE_ENV, raising=False)
    monkeypatch.delenv(bridge_config.MAX_BRIDGE_ENV, raising=False)
    spki = private.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return SimpleNamespace(private=private, public=private.public_key(), spki=base64.b64encode(spki).decode())


def test_signed_token_carries_dedicated_header_and_default_config(config_key):
    token = bridge_config.signed_token()
    assert token is not None
    header = jwt.get_unverified_header(token)
    assert header["alg"] == "ES256"
    assert header["typ"] == bridge_config.TOKEN_TYPE == "anteroom-bridge-config+jwt"
    claims = jwt.decode(
        token,
        config_key.public,
        algorithms=["ES256"],
        audience=bridge_config.AUDIENCE,
        issuer=bridge_config.ISSUER,
    )
    assert claims["schema"] == 1
    assert claims["rev"] == 1
    assert claims["exp"] - claims["iat"] == bridge_config.CONFIG_TTL_S
    assert claims["cfg"] == bridge_config.DEFAULT_CONFIG


def test_without_key_returns_none_and_non_p256_is_refused(monkeypatch):
    monkeypatch.delenv(bridge_config.KEY_ENV, raising=False)
    assert bridge_config.signed_token() is None

    rsa_pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    monkeypatch.setenv(bridge_config.KEY_ENV, rsa_pem)
    with pytest.raises(ValueError, match="P-256"):
        bridge_config.signing_key()


def test_validate_config_rejects_unknown_fields_and_unsafe_values():
    valid = bridge_config.validate_config({
        "poshmark": {
            "app_version": "2.60",
            "offer_app_version": "5.10",
            "pm_version": "2026.44.01",
            "likes_pm_version": "vue3.2026.44.01",
        },
        "disabled_marketplaces": ["depop"],
    })
    assert valid["poshmark"]["pm_version"] == "2026.44.01"
    assert valid["disabled_marketplaces"] == ["depop"]

    for bad in [
        {"unknown_key": True},
        {"poshmark": {"app_version": "2.55&evil=1"}},
        {"poshmark": {"pm_version": "not-a-version"}},
        {"poshmark": {"extra": "1.0"}},
        {"disabled_marketplaces": ["ebay"]},
        {"disabled_marketplaces": ["poshmark", "poshmark"]},
        {"mercari_hashes": {"add": "0" * 64}},
    ]:
        with pytest.raises(ValueError):
            bridge_config.validate_config(bad)


def test_override_without_rev_above_default_is_refused(config_key, monkeypatch):
    """A rev-1 override would be dropped by Bridges as a downgrade, so refuse it loudly."""
    monkeypatch.setenv(bridge_config.CONFIG_ENV, json.dumps({"disabled_marketplaces": ["mercari"]}))
    with pytest.raises(ValueError, match="rev above the default"):
        bridge_config.signed_token()

    monkeypatch.setenv(bridge_config.CONFIG_ENV, json.dumps({"rev": 1, "cfg": {"disabled_marketplaces": ["mercari"]}}))
    with pytest.raises(ValueError, match="rev above the default"):
        bridge_config.signed_token()

    monkeypatch.setenv(bridge_config.CONFIG_ENV, json.dumps({"cfg": {"disabled_marketplaces": ["mercari"]}}))
    with pytest.raises(ValueError, match="rev above the default"):
        bridge_config.signed_token()

    monkeypatch.setenv(bridge_config.REV_ENV, "2")
    token = bridge_config.signed_token()
    claims = jwt.decode(token, config_key.public, algorithms=["ES256"], audience=bridge_config.AUDIENCE)
    assert claims["rev"] == 2
    assert claims["cfg"]["disabled_marketplaces"] == ["mercari"]


def test_python_signed_config_verifies_in_extension(config_key, monkeypatch):
    monkeypatch.setenv(
        bridge_config.CONFIG_ENV,
        json.dumps({
            "rev": 7,
            "min_bridge": "0.2.100",
            "max_bridge": "0.9.0",
            "cfg": {
                "poshmark": {
                    "app_version": "2.61",
                    "offer_app_version": "5.12",
                    "pm_version": "2026.45.00",
                    "likes_pm_version": "vue3.2026.45.00",
                },
                "disabled_marketplaces": ["mercari"],
            },
        }),
    )
    token = bridge_config.signed_token()
    assert token is not None
    script = """
    const { createBridgeConfigStore } = require(process.argv[1]);
    const [token, publicKey] = [process.argv[2], process.argv[3]];
    const stored = {};
    const api = {
      runtime: { getManifest: () => ({ version: '0.2.112' }) },
      storage: {
        local: {
          get: async key => ({ [key]: stored[key] }),
          set: async obj => Object.assign(stored, obj),
        },
      },
    };
    (async () => {
      const store = createBridgeConfigStore(api, { publicKey });
      const res = await store.apply(token);
      if (!res.ok) throw new Error(res.reason || 'apply failed');
      const snap = store.snapshot();
      console.log(JSON.stringify({ rev: res.rev, cfg: snap }));
    })().catch(err => { console.error(err); process.exit(1); });
    """
    proc = subprocess.run(
        ["node", "-e", script, str(EXTENSION / "background/bridge-config.js"), token, config_key.spki],
        check=True,
        capture_output=True,
        text=True,
    )
    out = json.loads(proc.stdout)
    assert out["rev"] == 7
    assert out["cfg"]["poshmark"]["pm_version"] == "2026.45.00"
    assert out["cfg"]["disabled_marketplaces"] == ["mercari"]


def test_hosted_bridge_config_route_is_public_and_cacheable(cloud, config_key):  # noqa: F811
    client, _ = cloud
    response = client.get("/api/bridge-config")
    assert response.status_code == 200
    assert "max-age=300" in response.headers.get("cache-control", "")
    body = response.json()
    assert isinstance(body["token"], str)
    claims = jwt.decode(
        body["token"],
        config_key.public,
        algorithms=["ES256"],
        audience=bridge_config.AUDIENCE,
        issuer=bridge_config.ISSUER,
    )
    assert claims["cfg"] == bridge_config.DEFAULT_CONFIG
