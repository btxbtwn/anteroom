"""Direct eBay access. Hosts are fixed and tokens never reach UI or logs."""
from __future__ import annotations

import asyncio
import hashlib
import base64
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from anteroom.models.marketplace_connection import MarketplaceConnection
from anteroom.services.marketplace_accounts import SignInRequired, access_token
from anteroom.services.relay_client import relay_request
from anteroom.services.shared_http import http_client
from anteroom.services.marketplace_errors import marketplace_call

from anteroom.services import ebay_hosts

API = ebay_hosts.HOSTS["production"]["api"]
APIZ = ebay_hosts.HOSTS["production"]["apiz"]
# Photo upload is not on api.ebay.com. That host answers 404, with no error body.
APIM = ebay_hosts.HOSTS["production"]["apim"]
NS = {"e": "urn:ebay:apis:eBLBaseComponents"}


def api_host(path: str) -> str:
    """The configured host for one eBay path. Media is separate from the sell API."""
    prod = ebay_hosts.HOSTS["production"]
    if path.startswith("/commerce/media/"):
        return APIM if APIM != prod["apim"] else ebay_hosts.apim_url()
    if path.startswith(("/sell/finances/", "/sell/fulfillment/v1/payment_dispute")):
        return APIZ if APIZ != prod["apiz"] else ebay_hosts.apiz_url()
    return API if API != prod["api"] else ebay_hosts.api_url()


class EbayFailure(RuntimeError):
    """eBay's answer, in plain words, with eBay's own message kept beside it."""

    def __init__(self, message: str, status: int = 502, *, code: str | None = None,
                 marketplace_message: str | None = None, retry_after_s: int | None = None,
                 fields: list[dict] | None = None, http_status: int | None = None,
                 account_limit: bool = False):
        super().__init__(message)
        self.status = status
        self.code = code
        self.marketplace_message = marketplace_message
        self.retry_after_s = retry_after_s
        self.fields = fields
        self.http_status = http_status
        self.account_limit = account_limit


_EBAY_BOILERPLATE_NORM = "a user error has occurred"


def _normalize_error_text(text: str) -> str:
    return re.sub(r"(?:[^a-z0-9.]|(?<!\d)\.|\.(?!\d))+", " ", text.lower()).strip()


def _contains_normalized(haystack_norm: str, needle_norm: str) -> bool:
    return bool(haystack_norm and needle_norm and f" {needle_norm} " in f" {haystack_norm} ")


def _is_bare_echo(value: str, value_norm: str) -> bool:
    return bool(value_norm) and len(value_norm.split()) <= 3 and not re.search(r"[.!?]$", value)


def _dedupe_trading_xml_errors(root: ET.Element) -> str:
    seen: set[tuple[str, str]] = set()
    parts: list[str] = []
    for err in root.findall("e:Errors", NS)[:5]:
        code = (err.findtext("e:ErrorCode", namespaces=NS) or "").strip()
        msg = (err.findtext("e:LongMessage", namespaces=NS)
               or err.findtext("e:ShortMessage", namespaces=NS) or "").strip()
        norm = _normalize_error_text(msg)
        key = (code, norm)
        if norm and key in seen:
            continue
        if norm:
            seen.add(key)
        parts.append(f"{code}: {msg}")
    return " | ".join(parts)


def ebay_message(response) -> str | None:
    """eBay's own error text: each distinct error message and non-redundant parameters."""
    from anteroom.services.listing_result import scrub

    try:
        errors = response.json().get("errors") or []
    except (ValueError, AttributeError):
        errors = []
    parts: list[str] = []
    seen_parts: set[str] = set()
    for error in errors[:5] if isinstance(errors, list) else []:
        if not isinstance(error, dict):
            continue
        raw_msg = str(error.get("message") or "").strip()
        raw_long = str(error.get("longMessage") or "").strip()
        if raw_msg and raw_long:
            msg_norm = _normalize_error_text(raw_msg)
            long_norm = _normalize_error_text(raw_long)
            if msg_norm == _EBAY_BOILERPLATE_NORM:
                text = raw_long
            elif _contains_normalized(long_norm, msg_norm):
                text = raw_msg if msg_norm == long_norm and len(raw_msg) > len(raw_long) else raw_long
            elif _contains_normalized(msg_norm, long_norm):
                text = raw_msg
            else:
                text = f"{raw_msg} {raw_long}"
        else:
            text = raw_long or raw_msg

        text_norm = _normalize_error_text(text)
        meaningful_text_norm = "" if text_norm == _EBAY_BOILERPLATE_NORM else text_norm
        kept_param_norms: list[str] = []
        kept_named_keys: set[tuple[str, str]] = set()
        params: list[str] = []
        for p in error.get("parameters") or []:
            if not isinstance(p, dict):
                continue
            val = str(p.get("value") or "").strip()
            if not val:
                continue
            val_norm = _normalize_error_text(val)
            raw_name = p.get("name")
            name_str = "" if raw_name is None else str(raw_name).strip()
            positional = not name_str or name_str.isdigit()
            if positional:
                if val_norm:
                    if meaningful_text_norm and _contains_normalized(meaningful_text_norm, val_norm):
                        continue
                    if any(prev == val_norm for prev in kept_param_norms):
                        continue
                    if _is_bare_echo(val, val_norm) and any(_contains_normalized(prev, val_norm) for prev in kept_param_norms):
                        continue
            else:
                name_norm = _normalize_error_text(name_str)
                named_key = (name_norm, val_norm)
                if named_key in kept_named_keys:
                    continue
                if meaningful_text_norm and val_norm and _contains_normalized(meaningful_text_norm, val_norm):
                    if _contains_normalized(meaningful_text_norm, name_norm) or val_norm == meaningful_text_norm:
                        continue
                kept_named_keys.add(named_key)
            params.append(f"{name_str}={val}" if name_str else val)
            if val_norm:
                kept_param_norms.append(val_norm)

        body = text + (f" ({'; '.join(params)})" if params else "")
        body_norm = _normalize_error_text(body)
        if not body_norm or body_norm in seen_parts:
            continue
        seen_parts.add(body_norm)
        prefix = f"{error['errorId']}: " if error.get("errorId") else ""
        parts.append(prefix + body)
    if not parts:
        reason = getattr(response, "reason_phrase", "") or ""
        return scrub(f"HTTP {response.status_code} {reason}".strip())
    return scrub(" | ".join(parts))


# What an eBay outage says, so a caller can tell it from a failure raised by hand.
EBAY_DOWN = "eBay is having trouble right now. Try again in a few minutes."
EBAY_SELLING_LIMIT_ERROR = (
    "This listing exceeds your eBay monthly selling limit. Lower the price, end other listings, "
    "or request a higher limit in eBay Seller Hub."
)
EBAY_MIN_SELLING_REQUIREMENTS_ERROR = (
    "eBay is limiting how many items you can list because your account doesn't meet eBay's "
    "minimum selling requirements. Check your eBay Messages for details."
)
EBAY_ACCOUNT_LIMIT_ERRORS = frozenset({
    EBAY_SELLING_LIMIT_ERROR,
    EBAY_MIN_SELLING_REQUIREMENTS_ERROR,
})

_EBAY_SELLING_LIMIT_RE = re.compile(
    r"(?:exceed|reached)\s+the\s+(?:amount|number of items)(?:\s*\([^)]*\))?"
    r"(?:\s+and\s+(?:amount|number of items)(?:\s*\([^)]*\))?)?\s+you can list"
    r"|(?:monthly\s+)?selling\s+limit",
    re.I,
)
_EBAY_MIN_SELLING_REQUIREMENTS_RE = re.compile(
    r"minimum selling requirements|Below_STD_GMV_Block",
    re.I,
)
_EBAY_POLICY_VIOLATION_RE = re.compile(
    r"in violation of eBay policy|may contain improper words",
    re.I,
)


def is_ebay_account_limit_error(message: str | None) -> bool:
    """Whether an error message represents an expected eBay seller account selling limit.

    A failed native job keeps eBay's own message after the plain-English one, so match
    the known sentence as a prefix as well as on its own.
    """
    text = str(message or "").strip()
    return any(text == base or text.startswith(base + " ") for base in EBAY_ACCOUNT_LIMIT_ERRORS)


_EBAY_FIELD_RULES: tuple[tuple[re.Pattern[str], str, str, str], ...] = (
    (re.compile(r"merchantLocationKey|inventory location|item location", re.I),
     "eBay needs an inventory location. Set your Ships From ZIP in Settings.",
     "missing_fields", "settings.ebay.merchant_location_key"),
    (re.compile(r"fulfillmentPolicyId|paymentPolicyId|returnPolicyId|business polic|listingPolicies", re.I),
     "eBay needs valid shipping, payment, and return policies. Check your eBay settings in Settings → Connections.",
     "rejected", "settings.ebay.policies"),
    (re.compile(r"\bcategoryId\b|leaf category|invalid category|primary category", re.I),
     "eBay needs a specific leaf category for this item.",
     "missing_fields", "direct_category_ids.ebay"),
    (re.compile(r"\bcondition\b.*(?:invalid|not supported|not allowed|required|missing)", re.I),
     "eBay doesn't accept this condition for the chosen category. Choose another condition.",
     "missing_fields", "ebay_specifics.condition"),
    (re.compile(r"\btitle\b.*(?:required|missing|too long|exceed|invalid|character)", re.I),
     "eBay didn't accept the title. Shorten or adjust the title and try again.",
     "missing_fields", "ebay_specifics.title"),
    (re.compile(r"\bdescription\b.*(?:required|missing|invalid|too long)", re.I),
     "eBay didn't accept the description. Review the description and try again.",
     "missing_fields", "ebay_specifics.description"),
    (re.compile(r"\b(?:price|pricingSummary)\b.*(?:required|missing|invalid|positive|minimum|greater than)", re.I),
     "eBay didn't accept the price. Check the price and try again.",
     "missing_fields", "price"),
    (re.compile(r"\b(?:imageUrls|picture|photo)\b.*(?:required|missing|invalid|at least|minimum)", re.I),
     "eBay didn't accept the listing photos. Check your photos and try again.",
     "missing_fields", "photos"),
    (re.compile(r"\bsku\b.*(?:already exists|duplicate|in use)", re.I),
     "eBay already has a listing with this SKU. Change the SKU and try again.",
     "missing_fields", "sku"),
    (re.compile(r"packageWeightAndSize|package weight|shipping weight", re.I),
     "eBay needs valid package weight and dimensions for shipping.",
     "missing_fields", "weight_oz"),
    (re.compile(r"\bUPC\b.*(?:invalid|not valid|required|missing)", re.I),
     "eBay didn't accept the UPC. Enter a valid UPC or leave it blank.",
     "missing_fields", "ebay_specifics.upc"),
    (re.compile(r"\bEAN\b.*(?:invalid|not valid|required|missing)", re.I),
     "eBay didn't accept the EAN. Enter a valid EAN or leave it blank.",
     "missing_fields", "ebay_specifics.ean"),
    (re.compile(r"\bISBN\b.*(?:invalid|not valid|required|missing)", re.I),
     "eBay didn't accept the ISBN. Enter a valid ISBN or leave it blank.",
     "missing_fields", "ebay_specifics.isbn"),
)


def _classify_ebay_400(message: str | None) -> tuple[str, str, list[dict] | None, bool]:
    """Turn a 400 eBay error body into plain English, editable field targets, and account-limit flag."""
    text = message or ""
    aspects: list[str] = []
    for match in re.finditer(r"(?:The\s+)?[Ii]tem specific\s+([A-Za-z0-9 /&-]{2,40}?)\s+is missing", text):
        aspect = match.group(1).strip()
        if aspect and aspect not in aspects:
            aspects.append(aspect)
    if aspects:
        summary = f"eBay needs {', '.join(aspects)}."
        return summary, "missing_fields", [
            {"field": f"ebay_specifics.category_specifics.{aspect}", "message": f"eBay needs {aspect}."}
            for aspect in aspects
        ], False
    if _EBAY_SELLING_LIMIT_RE.search(text):
        return EBAY_SELLING_LIMIT_ERROR, "rejected", None, True
    if _EBAY_MIN_SELLING_REQUIREMENTS_RE.search(text):
        return EBAY_MIN_SELLING_REQUIREMENTS_ERROR, "rejected", None, True
    if _EBAY_POLICY_VIOLATION_RE.search(text):
        return (
            "eBay blocked this listing under eBay policy. Review the title, description, and your eBay Messages for details.",
            "rejected",
            None,
            False,
        )
    for pattern, plain, code, field in _EBAY_FIELD_RULES:
        if pattern.search(text):
            return plain, code, [{"field": field, "message": plain}], False
    return "eBay did not accept some of this listing's details.", "rejected", None, False


def _failure_for(response) -> EbayFailure:
    from anteroom.services.listing_result import retry_after_seconds

    status = response.status_code
    http_status = status if type(status) is int and 100 <= status <= 599 else None
    message = ebay_message(response)
    if status == 401:
        return EbayFailure("eBay signed Anteroom out. Reconnect eBay in Settings → Connections.", 401,
                           code="signed_out", marketplace_message=message, http_status=http_status)
    if status == 403:
        return EbayFailure("eBay denied access. Grant permission for this feature, or check your seller eligibility.", 403,
                           code="rejected", marketplace_message=message, http_status=http_status)
    if status == 429:
        return EbayFailure("eBay is limiting requests right now. Try again in a little while.", 429, code="rate_limited",
                           marketplace_message=message, retry_after_s=retry_after_seconds(response.headers.get("retry-after")),
                           http_status=http_status)
    if status in (408, 409):
        # eBay timed out or hit a conflict while handling the call, and may
        # already have run it: uncertain, never a definite refusal. Etsy writes
        # read these two the same way.
        return EbayFailure("eBay did not confirm the request. Check eBay before trying again.", status,
                           marketplace_message=message, http_status=http_status)
    # Plain words for the seller; eBay's own reason, codes included, goes beside them.
    if status >= 500:
        return EbayFailure(EBAY_DOWN, status, marketplace_message=message, http_status=http_status)
    if status == 404:
        return EbayFailure("eBay could not find this listing. It may have ended or been removed in eBay.", 404,
                           code="rejected", marketplace_message=message, http_status=http_status)
    if 400 <= status < 500:
        text, code, fields, account_limit = _classify_ebay_400(message)
        return EbayFailure(text, status, code=code, marketplace_message=message, fields=fields,
                           http_status=http_status, account_limit=account_limit)
    return EbayFailure("eBay did not accept some of this listing's details.", status, code=None,
                       marketplace_message=message, http_status=http_status)


def segment(value: str) -> str:
    if not value or len(value) > 200 or value in (".", "..") or any(char in value for char in "/\\?#\x00"):
        raise EbayFailure("Invalid eBay identifier.", 422)
    return quote(value, safe="")


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


# Without this declaration, eBay's parser treats the body as a SOAP envelope
# and rejects it with error 5 before it reads the call. That is what made
# Delist report eBay as not delisted.
TRADING_XML_DECLARATION = '<?xml version="1.0" encoding="utf-8"?>'


def trading_xml(root: ET.Element) -> str:
    """Serialize a Trading API request eBay will parse."""
    return TRADING_XML_DECLARATION + ET.tostring(root, encoding="unicode")


def _resolve_connection(
    *,
    connection: MarketplaceConnection | None = None,
    connection_id: str | None = None,
) -> tuple[MarketplaceConnection, dict]:
    from anteroom.database import SessionLocal
    from anteroom.services import marketplace_connections

    with SessionLocal() as db:
        conn = marketplace_connections.resolve_connection(
            db, "ebay", connection=connection, connection_id=connection_id,
        )
    if conn is None:
        raise SignInRequired("Connect eBay to use this workspace.")
    account = marketplace_connections.load_connection_tokens(conn)
    if not account.get("accessToken"):
        raise SignInRequired("Connect eBay to use this workspace.")
    return conn, account


def identity(
    *,
    connection: MarketplaceConnection | None = None,
    connection_id: str | None = None,
) -> tuple[str, str]:
    conn, account = _resolve_connection(connection=connection, connection_id=connection_id)
    # Reconnecting, including to the same seller, invalidates outstanding reviews.
    return str(conn.account_id), str(account.get("connectedAt", ""))


def assert_identity(
    expected: tuple[str, str],
    *,
    connection_id: str | None = None,
    expected_connected_at=None,
) -> None:
    try:
        conn, account = _resolve_connection(connection_id=connection_id)
    except SignInRequired as exc:
        raise EbayFailure("The eBay connection changed. Review the action again.", 409, code="rejected") from exc
    if (str(conn.account_id), str(account.get("connectedAt", ""))) != expected:
        raise EbayFailure("The eBay connection changed. Review the action again.", 409, code="rejected")
    from anteroom.database import SessionLocal
    from anteroom.services import marketplace_connections

    with SessionLocal() as db:
        if not marketplace_connections.verify_connection(
            db, conn.id, "ebay", expected[0], expected_connected_at=expected_connected_at,
        ):
            raise EbayFailure("The eBay connection changed. Review the action again.", 409, code="rejected")


class EbayClient:
    def __init__(
        self,
        token: str,
        seller: tuple[str, str],
        *,
        connection_id: str | None = None,
        connected_at=None,
    ):
        self.token = token
        self.seller = seller
        self.connection_id = connection_id
        self.connected_at = connected_at

    @classmethod
    @marketplace_call("ebay")
    async def connect(
        cls,
        *,
        connection: MarketplaceConnection | None = None,
        connection_id: str | None = None,
    ):
        # On the web the account is a Vault read on a pooled connection. Waiting
        # for one on the request loop froze every request and then answered 503.
        # This first read fills the request's cache, so later identity checks are free.
        conn, account = await asyncio.to_thread(
            _resolve_connection, connection=connection, connection_id=connection_id,
        )
        seller = (str(conn.account_id), str(account.get("connectedAt", "")))
        token = await access_token("ebay", connection_id=conn.id)
        await asyncio.to_thread(
            assert_identity, seller, connection_id=conn.id, expected_connected_at=conn.connected_at,
        )
        return cls(token, seller, connection_id=conn.id, connected_at=conn.connected_at)

    def _assert_current_identity(self) -> None:
        if self.connection_id is None:
            assert_identity(self.seller)
        else:
            assert_identity(
                self.seller,
                connection_id=self.connection_id,
                expected_connected_at=self.connected_at,
            )

    @marketplace_call("ebay")
    async def request(self, method: str, path: str, *, params: dict | None = None, body: dict | None = None,
                      app: bool = False, xml: str | None = None, call: str | None = None, upload: dict | None = None,
                      raw: bool = False, binary: bytes | Path | None = None) -> dict:
        if not path.startswith(("/sell/", "/commerce/", "/buy/", "/ws/")) or ".." in path:
            raise EbayFailure("Invalid eBay operation.", 422)
        await asyncio.to_thread(self._assert_current_identity)
        token = self.token
        response: httpx.Response | None = None
        if app:
            operations = {
                ("GET", "/commerce/taxonomy/v1/category_tree/0/get_category_suggestions"): "categories",
                ("GET", "/commerce/taxonomy/v1/category_tree/0/get_item_aspects_for_category"): "aspects",
                ("GET", "/buy/browse/v1/item_summary/search"): "search",
                ("POST", "/buy/browse/v1/item_summary/search_by_image"): "image",
                ("GET", "/sell/marketing/v1/ad_report_metadata/CAMPAIGN_PERFORMANCE_SUMMARY_REPORT"): "ad_metadata",
            }
            operation = operations.get((method, path))
            research_params = dict(params or {})
            site = research_params.get("marketplace_id")
            regional: dict[str, str] = {}
            if site in {"EBAY_CA", "EBAY_GB", "EBAY_AU"} and method == "GET":
                if path == "/commerce/taxonomy/v1/get_default_category_tree_id":
                    operation = "category_tree"
                elif match := re.fullmatch(
                    r"/commerce/taxonomy/v1/category_tree/([0-9]{1,10})/(get_category_suggestions|get_item_aspects_for_category)",
                    path,
                ):
                    operation = "regional_categories" if match[2] == "get_category_suggestions" else "regional_aspects"
                    regional = {"marketplace_id": str(research_params.pop("marketplace_id")), "tree_id": match[1]}
            if not operation:
                raise EbayFailure("Invalid eBay research operation.", 422)
            if operation == "image" and (body is None or "image" not in body):
                raise EbayFailure("Choose an image for image search.", 422)
            response = await relay_request("POST", "/studio/ebay/research", json_body={
                "operation": operation, "params": research_params, **regional, **({"image": body["image"]} if operation == "image" and body is not None else {}),
            })
            await asyncio.to_thread(self._assert_current_identity)
        host = api_host(path)

        async def _stream_file(file_path: Path, chunk_size: int = 1024 * 1024):
            with file_path.open("rb") as handle:
                while chunk := await asyncio.to_thread(handle.read, chunk_size):
                    yield chunk

        async def send(token: str):
            headers = {"Authorization": f"Bearer {token}", "X-EBAY-C-MARKETPLACE-ID": "EBAY_US",
                       "Content-Language": "en-US"}
            if path.startswith("/sell/inventory/") and xml is None:
                from anteroom.services.seller_region import seller_region

                region = await asyncio.to_thread(seller_region)
                headers["X-EBAY-C-MARKETPLACE-ID"] = region.ebay_marketplace
                headers["Content-Language"] = f"en-{region.country}"
            if metadata := re.match(r"/sell/metadata/v1/marketplace/EBAY_(US|CA|GB|AU)/", path):
                headers["X-EBAY-C-MARKETPLACE-ID"] = f"EBAY_{metadata[1]}"
                headers["Accept-Language"] = f"en-{metadata[1]}"
            if xml is not None:
                headers = {"X-EBAY-API-IAF-TOKEN": token, "X-EBAY-API-CALL-NAME": call,
                           "X-EBAY-API-SITEID": "0", "X-EBAY-API-COMPATIBILITY-LEVEL": "1487",
                           "Content-Type": "text/xml"}
            content: Any = xml
            if binary is not None:
                # The Media API's video upload takes the file itself as the body.
                headers["Content-Type"] = "application/octet-stream"
                if isinstance(binary, Path):
                    headers["Content-Length"] = str((await asyncio.to_thread(binary.stat)).st_size)
                    content = _stream_file(binary)
                else:
                    content = binary
            async with http_client() as client:
                files = {upload["field"]: ("image.jpg" if upload["mime"] == "image/jpeg" else "image.png",
                                          base64.b64decode(upload["data"], validate=True), upload["mime"])} if upload else None
                return await client.request(method, host + path, headers=headers, params=params,
                                            json=body if xml is None and not files and binary is None else None,
                                            content=content, files=files,
                                            timeout=300 if binary is not None else 30, follow_redirects=False)

        if not app:
            response = await send(token)
            if response.status_code == 401:
                # eBay refused the token before running the call: refresh and send it once more.
                if self.connection_id is None:
                    self.token = await access_token("ebay", rejected=token)
                else:
                    self.token = await access_token("ebay", rejected=token, connection_id=self.connection_id)
                await asyncio.to_thread(self._assert_current_identity)
                response = await send(self.token)
        assert response is not None
        # Never put response bodies in our own words: eBay errors can echo private
        # input. eBay's message goes beside them, scrubbed.
        if app and response.status_code in (401, 403):
            raise EbayFailure(
                "eBay denied access. Grant permission for this feature, or check your seller eligibility.",
                403,
                http_status=response.status_code,
            )
        if not response.is_success:
            raise _failure_for(response)
        try:
            await asyncio.to_thread(self._assert_current_identity)
        except (SignInRequired, EbayFailure) as exc:
            # A successful HTTP write may already have taken effect. A changed
            # connection after its response is uncertain, never a safe failure.
            raise EbayFailure("The eBay connection changed after the request. Check its result in eBay.") from exc
        if raw:
            if len(response.content) > 20000000:
                raise EbayFailure("This eBay report is too large to display. Request a smaller date range.")
            return {"content": response.content}
        if xml is not None:
            root = ET.fromstring(response.content)
            if root.findtext("e:Ack", namespaces=NS) not in ("Success", "Warning"):
                from anteroom.services.listing_result import scrub

                short = ""
                for err in root.findall("e:Errors", NS):
                    text = " ".join((err.findtext("e:ShortMessage", namespaces=NS) or "").split())
                    if text and "<" not in text and len(text) <= 160:
                        short = text
                        break
                detail = f" {short}" if short else ""
                said = _dedupe_trading_xml_errors(root)
                raise EbayFailure(f"eBay rejected the listing request.{detail}",
                                  code="rejected", marketplace_message=scrub(said))
            return {"xml": root}
        result = response.json() if response.content else {}
        # Location is used only as a receipt ID, never followed as a URL.
        location = response.headers.get("location", "").rstrip("/").rsplit("/", 1)[-1]
        if location and re.fullmatch(r"[A-Za-z0-9._:-]{1,200}", location):
            result["receiptId"] = location
        return result

    async def trading(self, call: str, fields: dict[str, str]) -> dict:
        root = ET.Element(f"{call}Request", xmlns=NS["e"])
        for key, value in fields.items():
            ET.SubElement(root, key).text = value
        return await self.request("POST", "/ws/api.dll", xml=trading_xml(root), call=call)
