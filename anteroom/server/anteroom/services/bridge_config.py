"""Server-signed remote config for safe, non-executable Anteroom Bridge parameters.

Only bounded scalar parameters live here (currently Poshmark query version
tokens and emergency marketplace kill-switches). Executable logic, URLs,
headers, selectors, and Mercari GraphQL operation hashes stay packaged in
``anteroom-extension/`` for Chrome Web Store MV3 reviewability.

Signed with a dedicated ECDSA P-256 key (``ANTEROOM_BRIDGE_CONFIG_SIGNING_KEY``),
separate from ``ANTEROOM_BRIDGE_SIGNING_KEY`` so config publishing never carries
command-approval authority. Kept off the Mac; offline or unconfigured Bridges
continue running with their bundled defaults.
"""
from __future__ import annotations

import copy
import functools
import json
import logging
import os
import re
import time
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import load_pem_private_key

logger = logging.getLogger(__name__)

KEY_ENV = "ANTEROOM_BRIDGE_CONFIG_SIGNING_KEY"
CONFIG_ENV = "ANTEROOM_BRIDGE_CONFIG_JSON"
REV_ENV = "ANTEROOM_BRIDGE_CONFIG_REV"
MIN_BRIDGE_ENV = "ANTEROOM_BRIDGE_CONFIG_MIN_BRIDGE"
MAX_BRIDGE_ENV = "ANTEROOM_BRIDGE_CONFIG_MAX_BRIDGE"

TOKEN_TYPE = "anteroom-bridge-config+jwt"  # noqa: S105 - JWT typ header identifier, not a secret
ISSUER = "anteroom"
AUDIENCE = "anteroom-bridge-config"
SCHEMA_VERSION = 1
CONFIG_TTL_S = 7 * 86400

_APP_VERSION_RE = re.compile(r"^\d{1,3}\.\d{1,4}(?:\.\d{1,4})?$")
_PM_VERSION_RE = re.compile(r"^\d{4}\.\d{1,3}\.\d{1,3}$")
_LIKES_PM_VERSION_RE = re.compile(r"^[a-z0-9]{1,12}\.\d{4}\.\d{1,3}\.\d{1,3}$")
_SEMVER_RE = re.compile(r"^\d{1,4}\.\d{1,4}\.\d{1,4}$")
_MARKETPLACES = frozenset({"poshmark", "mercari", "depop"})

DEFAULT_CONFIG: dict[str, Any] = {
    "poshmark": {
        "app_version": "2.55",
        "offer_app_version": "5.04",
        "pm_version": "2026.43.00",
        "likes_pm_version": "vue3.2026.43.00",
    },
    "disabled_marketplaces": [],
}

_POSHMARK_PATTERNS = {
    "app_version": _APP_VERSION_RE,
    "offer_app_version": _APP_VERSION_RE,
    "pm_version": _PM_VERSION_RE,
    "likes_pm_version": _LIKES_PM_VERSION_RE,
}


@functools.lru_cache(maxsize=4)
def _key(pem: str) -> ec.EllipticCurvePrivateKey:
    key = load_pem_private_key(pem.encode(), password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
        raise ValueError(f"{KEY_ENV} must be an ECDSA P-256 private key.")
    return key


def signing_key() -> ec.EllipticCurvePrivateKey | None:
    pem = os.environ.get(KEY_ENV, "").strip()
    return _key(pem) if pem else None


def validate_config(raw: Any) -> dict[str, Any]:
    """Validate and normalize a Bridge config object, rejecting unknown or unsafe fields."""
    if not isinstance(raw, dict):
        raise ValueError("Bridge config must be an object.")
    unknown_top = set(raw) - {"poshmark", "disabled_marketplaces"}
    if unknown_top:
        raise ValueError(f"Unknown Bridge config keys: {sorted(unknown_top)}")

    out = copy.deepcopy(DEFAULT_CONFIG)
    if "poshmark" in raw:
        poshmark = raw["poshmark"]
        if not isinstance(poshmark, dict):
            raise ValueError("Bridge config poshmark must be an object.")
        unknown_posh = set(poshmark) - set(_POSHMARK_PATTERNS)
        if unknown_posh:
            raise ValueError(f"Unknown Poshmark config keys: {sorted(unknown_posh)}")
        for field, pattern in _POSHMARK_PATTERNS.items():
            if field in poshmark:
                val = poshmark[field]
                if not isinstance(val, str) or not pattern.fullmatch(val):
                    raise ValueError(f"Invalid Poshmark config value for {field}.")
                out["poshmark"][field] = val

    if "disabled_marketplaces" in raw:
        disabled = raw["disabled_marketplaces"]
        if not isinstance(disabled, list) or len(disabled) > len(_MARKETPLACES):
            raise ValueError("disabled_marketplaces must be a bounded list.")
        seen: set[str] = set()
        normalized: list[str] = []
        for item in disabled:
            if not isinstance(item, str) or item not in _MARKETPLACES or item in seen:
                raise ValueError("disabled_marketplaces entries must be unique supported marketplaces.")
            seen.add(item)
            normalized.append(item)
        out["disabled_marketplaces"] = normalized

    return out


def _validate_semver(value: Any, label: str) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not _SEMVER_RE.fullmatch(value.strip()):
        raise ValueError(f"Invalid {label} semver.")
    return value.strip()


def _load_envelope() -> tuple[int, dict[str, Any], str | None, str | None]:
    raw_json = os.environ.get(CONFIG_ENV, "").strip()
    rev: Any = 1
    explicit_rev = False
    min_bridge = _validate_semver(os.environ.get(MIN_BRIDGE_ENV), "min_bridge")
    max_bridge = _validate_semver(os.environ.get(MAX_BRIDGE_ENV), "max_bridge")
    cfg = copy.deepcopy(DEFAULT_CONFIG)

    if raw_json:
        parsed = json.loads(raw_json)
        if not isinstance(parsed, dict):
            raise ValueError(f"{CONFIG_ENV} must decode to a JSON object.")
        if "cfg" in parsed:
            unknown = set(parsed) - {"rev", "min_bridge", "max_bridge", "cfg"}
            if unknown:
                raise ValueError(f"Unknown {CONFIG_ENV} envelope keys: {sorted(unknown)}")
            cfg = validate_config(parsed["cfg"])
            if "rev" in parsed:
                rev = parsed["rev"]
                explicit_rev = True
            if "min_bridge" in parsed:
                min_bridge = _validate_semver(parsed["min_bridge"], "min_bridge")
            if "max_bridge" in parsed:
                max_bridge = _validate_semver(parsed["max_bridge"], "max_bridge")
        else:
            cfg = validate_config(parsed)

    if rev_env := os.environ.get(REV_ENV, "").strip():
        rev = int(rev_env)
        explicit_rev = True
    if not isinstance(rev, int) or isinstance(rev, bool) or rev < 1:
        raise ValueError("Bridge config revision must be a positive integer.")
    # Rev 1 is the unconfigured default Bridges already hold; an override at rev 1
    # would be refused by them as a downgrade, so the kill-switch would never apply.
    if raw_json and (not explicit_rev or rev < 2):
        raise ValueError(
            f"{CONFIG_ENV} requires a monotonic rev above the default (>= 2), "
            f"set in its envelope or {REV_ENV}."
        )
    return rev, cfg, min_bridge, max_bridge


def signed_token() -> str | None:
    """Return a signed ES256 Bridge config token, or None when no config key is set."""
    key = signing_key()
    if key is None:
        return None
    rev, cfg, min_bridge, max_bridge = _load_envelope()
    issued = int(time.time())
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "schema": SCHEMA_VERSION,
        "rev": rev,
        "iat": issued,
        "exp": issued + CONFIG_TTL_S,
        "cfg": cfg,
    }
    if min_bridge is not None:
        claims["min_bridge"] = min_bridge
    if max_bridge is not None:
        claims["max_bridge"] = max_bridge
    return jwt.encode(claims, key, algorithm="ES256", headers={"typ": TOKEN_TYPE})
