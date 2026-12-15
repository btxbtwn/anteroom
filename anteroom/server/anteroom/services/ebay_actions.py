"""Reviewed eBay writes. Persist hashes and receipts, never private request bodies."""
from __future__ import annotations
from typing import cast as type_cast
from sqlalchemy.engine import CursorResult

import asyncio
import base64
import binascii
import io
import json
import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal
from urllib.parse import urlparse
import xml.etree.ElementTree as ET

from pydantic import BaseModel, ConfigDict, Field
from PIL import Image
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from anteroom.database import claim_in_worker_session, in_worker_session
from anteroom.models.ebay_action import EbayAction
from anteroom.services.ebay_api import dollars, money_cents
from anteroom.services.ebay_client import EbayClient, EbayFailure, NS, assert_identity, digest, identity, segment, trading_xml
from anteroom.services.ebay_workspace import advertising_listings, listing


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Message(Input):
    conversation_id: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=2000)


class MarkRead(Input):
    conversation_id: str = Field(min_length=1, max_length=200)


class Feedback(Input):
    listing_id: str = Field(pattern=r"^\d{6,20}$")
    transaction_id: str = Field(min_length=1, max_length=200)
    line_item_id: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=80)


class Shipment(Input):
    order_id: str = Field(min_length=1, max_length=200)
    carrier: str = Field(pattern=r"^[A-Za-z0-9_-]{1,30}$")
    tracking: str = Field(min_length=1, max_length=100)


class Refund(Input):
    order_id: str = Field(min_length=1, max_length=200)
    amount: str = Field(max_length=20)
    reason: Literal["BUYER_CANCEL", "SELLER_CANCEL", "ITEM_NOT_RECEIVED", "BUYER_RETURN", "ITEM_NOT_AS_DESCRIBED", "OTHER_ADJUSTMENT", "SHIPPING_DISCOUNT"]


class ReturnAddress(Input):
    fullName: str = Field(min_length=1, max_length=100)
    addressLine1: str = Field(min_length=1, max_length=200)
    addressLine2: str = Field(default="", max_length=200)
    city: str = Field(min_length=1, max_length=100)
    stateOrProvince: str = Field(pattern=r"^[A-Z]{2}$")
    postalCode: str = Field(pattern=r"^\d{5}(-\d{4})?$")
    country: Literal["US"] = "US"
    phone: str = Field(pattern=r"^\+?[0-9 ()-]{7,30}$")


class Contest(Input):
    dispute_id: str = Field(min_length=1, max_length=200)
    note: str = Field(min_length=1, max_length=1000)
    return_address: ReturnAddress | None = None


class Evidence(Input):
    dispute_id: str = Field(min_length=1, max_length=200)
    file_id: str = Field(min_length=1, max_length=200)
    evidence_type: Literal["PROOF_OF_DELIVERY", "PROOF_OF_AUTHENTICITY", "PROOF_OF_ITEM_AS_DESCRIBED", "PROOF_OF_CREDIT_NOT_DUE", "PROOF_OF_RETURN_NOT_RECEIVED", "OPTIONAL_SUPPORTING_DOCUMENTS"]


class Promotion(Input):
    name: str = Field(min_length=1, max_length=90)
    listing_ids: list[str] = Field(min_length=1, max_length=50)
    percent: int = Field(strict=True, ge=5, le=80)
    start: datetime
    end: datetime
    quantity: int = Field(default=2, strict=True, ge=2, le=10)
    image_url: str = Field(min_length=1, max_length=2000)


class Campaign(Input):
    name: str = Field(min_length=1, max_length=80)
    bid_percent: str = Field(pattern=r"^\d{1,3}(?:\.\d)?$", max_length=5)
    start: datetime


class Ad(Input):
    campaign_id: str = Field(min_length=1, max_length=200)
    listing_ids: list[Annotated[str, Field(pattern=r"^[0-9]{6,20}$")]] = Field(min_length=1, max_length=50_000)
    bid_percent: str = Field(pattern=r"^\d{1,3}(?:\.\d)?$", max_length=5)


class Control(Input):
    resource_id: str = Field(min_length=1, max_length=200)
    action: Literal["pause", "resume", "end"]


class Email(Input):
    subject: str = Field(min_length=1, max_length=70)
    message: str = Field(min_length=1, max_length=1000)
    audience_codes: list[str] = Field(min_length=1, max_length=20)
    listing_ids: list[str] = Field(min_length=1, max_length=10)
    schedule: datetime


class Revision(Input):
    listing_id: str = Field(pattern=r"^\d{6,20}$")
    title: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=4000)
    price: str = Field(max_length=20)
    quantity: int = Field(strict=True, ge=1, le=10000)


class InventoryRevision(Input):
    offer_id: str = Field(min_length=1, max_length=200)
    price: str = Field(max_length=20)
    quantity: int = Field(strict=True, ge=1, le=10000)


class Report(Input):
    campaign_id: str = Field(min_length=1, max_length=200)
    start: date
    end: date


class ImageUpload(Input):
    data: str = Field(min_length=1, max_length=11000000)
    mime: Literal["image/jpeg", "image/png"]


class EvidenceUpload(ImageUpload):
    dispute_id: str = Field(min_length=1, max_length=200)


def image_bytes(data: dict, *, maximum: int = 8000000) -> bytes:
    try:
        raw = base64.b64decode(data["data"], validate=True)
        if not 0 < len(raw) <= maximum:
            raise ValueError
        with Image.open(io.BytesIO(raw)) as image:
            if image.format not in ("JPEG", "PNG") or (image.format == "JPEG") != (data["mime"] == "image/jpeg"):
                raise ValueError
            image.verify()
        return raw
    except (ValueError, binascii.Error, OSError, Image.DecompressionBombError) as exc:
        raise EbayFailure(f"Choose a valid JPEG or PNG image of at most {maximum // 1000} KB.", 422) from exc


MODELS = {"message": Message, "mark_read": MarkRead, "feedback": Feedback, "shipment": Shipment, "refund": Refund,
          "contest": Contest, "evidence": Evidence, "markdown": Promotion, "quantity_discount": Promotion,
          "campaign": Campaign, "ad": Ad, "campaign_control": Control, "promotion_control": Control,
          "email": Email, "revise": Revision, "upload_evidence": EvidenceUpload,
          "inventory_revision": InventoryRevision, "ad_report": Report}


def utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise EbayFailure("Choose a date and time with a time zone.", 422)
    return value.astimezone(UTC)


def iso(value: datetime) -> str:
    return utc(value).isoformat().replace("+00:00", "Z")


async def audience_codes(client: EbayClient) -> set[str]:
    codes = set()
    for offset in range(0, 10000, 200):
        body = await client.request("GET", "/sell/marketing/v1/email_campaign/audience",
                                    params={"emailCampaignType": "ITEM_SHOWCASE", "limit": 200, "offset": offset})
        items = body.get("audiences", [])
        codes.update(item["code"] for item in items)
        if not body.get("next") and offset + len(items) >= body.get("total", 0):
            return codes
    raise EbayFailure("The store has too many audiences to validate safely.", 422)


def ad_rate(value: str) -> Decimal:
    rate = Decimal(value)
    if not rate.is_finite() or not 2 <= rate <= 100 or rate * 10 != (rate * 10).to_integral_value():
        raise EbayFailure("Choose an ad rate between 2% and 100%, with at most one decimal place.", 422)
    return rate


def ad_creation(path: str, listing_ids: list[str], rate: Decimal) -> dict:
    return {"method": "POST", "path": f"{path}/bulk_create_ads_by_listing_id", "body": {"requests": [
        {"listingId": identifier, "bidPercentage": str(rate)} for identifier in listing_ids
    ]}}


async def campaign_ads(client: EbayClient, target: str, *, listing_id: str = "") -> list[dict]:
    ads = []
    for offset in range(0, 10000, 200):
        params: dict = {"limit": 200, "offset": offset}
        if listing_id:
            params["listing_ids"] = listing_id
        body = await client.request("GET", f"/sell/marketing/v1/ad_campaign/{target}/ad", params=params)
        items = body.get("ads", [])
        ads.extend(items)
        if not body.get("next") and offset + len(items) >= body.get("total", 0):
            return sorted(ads, key=lambda ad: str(ad.get("adId", "")))
    raise EbayFailure("This campaign is too large to review here. Manage it in Seller Hub.", 422)


def refunded_cents(order: dict) -> int:
    # A line-level refund may share its refundId across multiple purchased
    # items. Sum those allocations, but count an order-level representation of
    # the same refund only once. Missing IDs cannot safely be treated as equal.
    orders, lines = {}, {}
    for index, refund in enumerate(order.get("paymentSummary", {}).get("refunds", [])):
        if refund.get("refundStatus") == "FAILED":
            continue
        if refund.get("amount", {}).get("currency") != "USD":
            raise EbayFailure("The refundable balance could not be verified in USD.", 409)
        key = refund.get("refundId") or f"order-missing-{index}"
        orders[key] = max(orders.get(key, 0), money_cents(refund["amount"]["value"]))
    for item_index, item in enumerate(order.get("lineItems", [])):
        allocations = {}
        for index, refund in enumerate(item.get("refunds", [])):
            if refund.get("refundStatus") == "FAILED":
                continue
            if refund.get("amount", {}).get("currency") != "USD":
                raise EbayFailure("The refundable balance could not be verified in USD.", 409)
            key = refund.get("refundId") or f"line-missing-{item_index}-{index}"
            allocations[key] = max(allocations.get(key, 0), money_cents(refund["amount"]["value"]))
        for key, cents in allocations.items():
            lines[key] = lines.get(key, 0) + cents
    return sum(max(orders.get(key, 0), lines.get(key, 0)) for key in orders.keys() | lines.keys())


async def owned_listing(client: EbayClient, listing_id: str) -> dict:
    info = await listing(client, listing_id)
    from anteroom.services.keychain import get_marketplace_accounts
    account = get_marketplace_accounts().get("ebay") or {}
    if not account.get("label") or info["seller"].casefold() != str(account["label"]).casefold():
        raise EbayFailure("This listing does not belong to the connected seller.", 409)
    if info["status"] != "Active" or info["site"] != "US" or not info["price"] or info["variations"]:
        raise EbayFailure("Choose an active US listing in USD without variations.", 409)
    return info


async def prepare(client: EbayClient, kind: str, payload: dict) -> dict:
    if kind not in MODELS:
        raise EbayFailure("Unknown eBay action.", 422)
    # Installed iPhone clients send listing_id. Remove this transition on
    # 2027-02-21; updated clients send a one-element listing_ids array.
    if kind == "ad" and "listing_id" in payload and "listing_ids" not in payload:
        payload = payload.copy()
        payload["listing_ids"] = [payload.pop("listing_id")]
    data = MODELS[kind].model_validate(payload).model_dump(mode="json")
    plan = {"kind": kind, "target": "", "summary": [], "operations": [], "context": {}, "grant": client.seller}

    def operation(method, path, body=None, **extra):
        plan["operations"].append({"method": method, "path": path, "body": body, **extra})

    if kind == "ad_report":
        start, end = date.fromisoformat(data["start"]), date.fromisoformat(data["end"])
        if start > end or (end - start).days > 90 or end >= datetime.now(UTC).date():
            raise EbayFailure("Choose up to 90 completed days, ending yesterday or earlier.", 422)
        campaign = await client.request("GET", f"/sell/marketing/v1/ad_campaign/{segment(data['campaign_id'])}")
        metadata = await client.request("GET", "/sell/marketing/v1/ad_report_metadata/CAMPAIGN_PERFORMANCE_SUMMARY_REPORT", app=True)
        dimensions = metadata.get("dimensionMetadata", [])
        metrics = [m["metricKey"] for m in metadata.get("metricMetadata", [])
                   if any(key in m["metricKey"] for key in ("impression", "click", "sale", "fee", "roas"))]
        if not dimensions or not metrics:
            raise EbayFailure("eBay did not return the metadata needed to generate this report.")
        maximum = metadata.get("maxNumberOfMetricsToRequest") or len(metrics)
        operation("POST", "/sell/marketing/v1/ad_report_task", {"marketplaceId": "EBAY_US", "campaignIds": [data["campaign_id"]],
                  "reportType": "CAMPAIGN_PERFORMANCE_SUMMARY_REPORT", "reportFormat": "TSV_GZIP",
                  "dateFrom": f"{start}T00:00:00.000Z", "dateTo": f"{end}T23:59:59.999Z",
                  "dimensions": [{"dimensionKey": dimensions[0]["dimensionKey"]}], "metricKeys": metrics[:maximum]})
        plan["target"] = data["campaign_id"]
        plan["summary"] = [f"Generate an ad report for {campaign.get('campaignName', data['campaign_id'])}", f"{start} to {end}"]
    elif kind == "inventory_revision":
        offer = await client.request("GET", f"/sell/inventory/v1/offer/{segment(data['offer_id'])}")
        if offer.get("marketplaceId") != "EBAY_US":
            raise EbayFailure("Choose an eBay US offer.", 422)
        cents = money_cents(data["price"])
        operation("POST", "/sell/inventory/v1/bulk_update_price_quantity", {"requests": [{"sku": offer["sku"],
                  "shipToLocationAvailability": {"quantity": data["quantity"]},
                  "offers": [{"offerId": data["offer_id"], "availableQuantity": data["quantity"],
                              "price": {"value": dollars(cents), "currency": "USD"}}]}]})
        plan["context"] = offer
        plan["target"] = data["offer_id"]
        plan["summary"] = [f"Update inventory SKU {offer['sku']}", f"Price ${dollars(cents)} · available quantity {data['quantity']}"]
    elif kind == "upload_evidence":
        raw = image_bytes(data, maximum=1500000)
        target = segment(data["dispute_id"])
        await client.request("GET", f"/sell/fulfillment/v1/payment_dispute/{target}")
        operation("POST", f"/sell/fulfillment/v1/payment_dispute/{target}/upload_evidence_file",
                  upload={"field": "file", "data": data["data"], "mime": data["mime"]})
        plan["target"] = data["dispute_id"]
        plan["summary"] = [f"Upload this {len(raw) // 1000} KB image to eBay.",
                           "Attach the returned file ID to the dispute's evidence separately."]
    elif kind in ("message", "mark_read"):
        target = segment(data["conversation_id"])
        conversation = await client.request("GET", f"/commerce/message/v1/conversation/{target}",
                                            params={"conversation_type": "FROM_MEMBERS", "limit": 1})
        plan["context"] = conversation
        plan["target"] = data["conversation_id"]
        plan["summary"] = [f"Conversation: {conversation.get('conversationTitle', target)}"]
        if kind == "message":
            operation("POST", "/commerce/message/v1/send_message", {"conversationId": data["conversation_id"], "messageText": data["text"]})
            plan["summary"].append(data["text"])
        else:
            operation("POST", "/commerce/message/v1/update_conversation", {"conversationId": data["conversation_id"],
                      "conversationType": "FROM_MEMBERS", "read": True})
            plan["summary"].append("Mark this conversation as read.")
    elif kind == "feedback":
        body = await client.request("GET", "/commerce/feedback/v1/awaiting_feedback", params={"filter": f"listingId:{data['listing_id']},userRole:SELLER", "limit": 100})
        match = next((i for i in body.get("lineItems", []) if i["orderLineItemId"] == data["line_item_id"]
                      and i["transactionId"] == data["transaction_id"]), None)
        if not match:
            raise EbayFailure("This sale is no longer awaiting your feedback.", 409)
        plan["target"] = data["line_item_id"]
        plan["summary"] = [f"Positive feedback for {match.get('listingTitle', data['listing_id'])}", data["text"]]
        operation("POST", "/commerce/feedback/v1/feedback", {"commentText": data["text"], "commentType": "POSITIVE",
                  "listingId": data["listing_id"], "transactionId": data["transaction_id"],
                  "orderLineItemId": data["line_item_id"], "sellerRatings": []})
    elif kind in ("shipment", "refund"):
        target = segment(data["order_id"])
        order = await client.request("GET", f"/sell/fulfillment/v1/order/{target}")
        if order.get("orderPaymentStatus") not in ("PAID", "PARTIALLY_REFUNDED"):
            raise EbayFailure("Only paid orders can be shipped or refunded here.", 409)
        plan["target"] = data["order_id"]
        plan["context"] = {"payment": order.get("paymentSummary"), "status": order.get("orderFulfillmentStatus")}
        if kind == "shipment":
            fulfilled = await client.request("GET", f"/sell/fulfillment/v1/order/{target}/shipping_fulfillment")
            quantities = {}
            for shipment in fulfilled.get("fulfillments", []):
                for item in shipment.get("lineItems", []):
                    quantities[item["lineItemId"]] = quantities.get(item["lineItemId"], 0) + int(item.get("quantity", 0))
            items = [{"lineItemId": i["lineItemId"], "quantity": int(i["quantity"]) - quantities.get(i["lineItemId"], 0)}
                     for i in order.get("lineItems", []) if int(i["quantity"]) > quantities.get(i["lineItemId"], 0)]
            if not items:
                raise EbayFailure("This order has no unshipped items.", 409)
            operation("POST", f"/sell/fulfillment/v1/order/{target}/shipping_fulfillment", {
                "lineItems": items, "shippingCarrierCode": data["carrier"], "trackingNumber": data["tracking"],
            })
            plan["summary"] = [f"Ship all remaining items in order {target}", f"{data['carrier']} · {data['tracking']}"]
        else:
            total = order.get("pricingSummary", {}).get("total", {})
            if total.get("currency") != "USD":
                raise EbayFailure("Refunds here support USD orders only.", 422)
            refunded = refunded_cents(order)
            plan["context"]["refundedCents"] = refunded
            cents = money_cents(data["amount"])
            if cents > money_cents(total["value"]) - refunded:
                raise EbayFailure("The refund exceeds the order's remaining total.", 409)
            operation("POST", f"/sell/fulfillment/v1/order/{target}/issue_refund", {"reasonForRefund": data["reason"],
                      "orderLevelRefundAmount": {"value": dollars(cents), "currency": "USD"}})
            plan["summary"] = [f"Refund ${dollars(cents)} to the buyer for order {target}", data["reason"]]
    elif kind in ("contest", "evidence"):
        target = segment(data["dispute_id"])
        dispute = await client.request("GET", f"/sell/fulfillment/v1/payment_dispute/{target}")
        plan["target"] = data["dispute_id"]
        plan["context"] = {"revision": dispute.get("revision"), "status": dispute.get("paymentDisputeStatus"), "reason": dispute.get("reason")}
        if kind == "contest":
            address = data["return_address"]
            if dispute.get("reason") == "SIGNIFICANTLY_NOT_AS_DESCRIBED" and not address:
                raise EbayFailure("This dispute requires a return address. Enter your US return address and phone before reviewing.", 422)
            if address:
                phone = re.sub(r"\D", "", address["phone"])
                if len(phone) not in (10, 11) or (len(phone) == 11 and not phone.startswith("1")):
                    raise EbayFailure("Enter a US return phone number with area code.", 422)
                address = {**address, "primaryPhone": {"countryCode": "US", "number": phone}}
                del address["phone"]
            operation("POST", f"/sell/fulfillment/v1/payment_dispute/{target}/contest", {"revision": dispute["revision"], "note": data["note"],
                      **({"returnAddress": address} if address else {})})
            plan["summary"] = [f"Contest payment dispute {target}", data["note"]]
            if address:
                plan["summary"].append("Return address: " + json.dumps(address))
        else:
            operation("POST", f"/sell/fulfillment/v1/payment_dispute/{target}/add_evidence", {
                "evidenceType": data["evidence_type"], "files": [{"fileId": data["file_id"]}],
                "lineItems": [{"itemId": i["itemId"], "lineItemId": i["lineItemId"]} for i in dispute.get("lineItems", [])],
            })
            plan["summary"] = [f"Attach evidence file {data['file_id']} to dispute {target}", data["evidence_type"]]
    elif kind in ("markdown", "quantity_discount", "email"):
        ids = data["listing_ids"]
        live = [await owned_listing(client, identifier) for identifier in dict.fromkeys(ids)]
        plan["context"] = live
        plan["target"] = ",".join(item["id"] for item in live)
        if kind in ("markdown", "quantity_discount"):
            image = urlparse(data["image_url"])
            if image.scheme != "https" or not image.hostname or image.username:
                raise EbayFailure("Provide an HTTPS promotion image: JPEG or PNG, at least 500×500 pixels, at most 12 MB.", 422)
            plan["images"] = [data["image_url"]]
            start, end = datetime.fromisoformat(data["start"]), datetime.fromisoformat(data["end"])
            if utc(start) <= datetime.now(UTC) or utc(end) <= utc(start) or utc(end) - utc(start) > timedelta(days=90):
                raise EbayFailure("Schedule a future start and an end within 90 days.", 422)
            if kind == "markdown" and not timedelta(days=1) <= utc(end) - utc(start) <= timedelta(days=45):
                raise EbayFailure("US markdown sales must last between 24 hours and 45 days.", 422)
            common = {"name": data["name"], "description": data["name"][:50], "marketplaceId": "EBAY_US", "promotionImageUrl": data["image_url"],
                      "startDate": iso(start), "endDate": iso(end), "promotionStatus": "SCHEDULED"}
            criterion = {"inventoryCriterionType": "INVENTORY_BY_VALUE", "listingIds": ids}
            if kind == "markdown":
                operation("POST", "/sell/marketing/v1/item_price_markdown", {**common, "autoSelectFutureInventory": False,
                          "selectedInventoryDiscounts": [{"discountBenefit": {"percentageOffItem": str(data["percent"])},
                                                         "inventoryCriterion": criterion}]})
            else:
                operation("POST", "/sell/marketing/v1/item_promotion", {**common, "promotionType": "ORDER_DISCOUNT",
                          "inventoryCriterion": criterion, "discountRules": [{"discountBenefit": {"percentageOffOrder": str(data["percent"])},
                          "discountSpecification": {"minQuantity": data["quantity"]}, "ruleOrder": 1}]})
            plan["summary"] = [f"{data['percent']}% off {len(ids)} selected listings", f"{iso(start)} to {iso(end)}", f"Promotion image: {data['image_url']}"]
            if kind == "quantity_discount":
                plan["summary"].append(f"Buyer must purchase at least {data['quantity']} items.")
        else:
            schedule = datetime.fromisoformat(data["schedule"])
            if utc(schedule) <= datetime.now(UTC) + timedelta(minutes=5):
                raise EbayFailure("Schedule the email at least five minutes in the future.", 422)
            codes = await audience_codes(client)
            if not set(data["audience_codes"]).issubset(codes):
                raise EbayFailure("Choose an audience available to your store.", 422)
            operation("POST", "/sell/marketing/v1/email_campaign", {"audienceCodes": data["audience_codes"],
                      "emailCampaignType": "ITEM_SHOWCASE", "itemSelectMode": "MANUAL", "itemIds": ids,
                      "personalizedMessage": data["message"], "subject": data["subject"], "scheduleDate": iso(schedule)})
            plan["summary"] = [f"Email your selected store audiences at {iso(schedule)}", data["subject"], data["message"]]
    elif kind == "ad":
        rate = ad_rate(data["bid_percent"])
        ids = sorted(set(data["listing_ids"]))
        path = f"/sell/marketing/v1/ad_campaign/{segment(data['campaign_id'])}"
        campaign = await client.request("GET", path)
        if (campaign.get("fundingStrategy", {}).get("fundingModel") != "COST_PER_SALE"
                or campaign.get("marketplaceId") != "EBAY_US" or campaign.get("campaignCriterion")
                or campaign.get("campaignStatus") == "ENDED"):
            raise EbayFailure("Choose a US General campaign with manually selected listings that has not ended.", 409)
        active = await advertising_listings(client)
        if not set(ids).issubset(active):
            raise EbayFailure("Some selected listings are no longer active US fixed-price listings. Refresh the selection.", 409)
        plan["target"] = data["campaign_id"]
        plan["context"] = {key: campaign.get(key) for key in ("campaignName", "campaignStatus", "startDate", "endDate", "fundingStrategy")}
        # The Marketing API accepts 500 listing IDs per request.
        for offset in range(0, len(ids), 500):
            plan["operations"].append(ad_creation(path, ids[offset:offset + 500], rate))
        plan["summary"] = [
            f"Promote {len(ids)} selected listings in {campaign.get('campaignName') or data['campaign_id']}",
            f"Ad rate: {rate}% of attributed sales",
            f"Campaign status: {campaign.get('campaignStatus') or 'Unknown'}",
            *[f"{active[identifier]} ({identifier})" for identifier in ids],
        ]
    elif kind == "campaign":
        rate = ad_rate(data["bid_percent"])
        start = datetime.fromisoformat(data["start"])
        if utc(start) <= datetime.now(UTC):
            raise EbayFailure("Choose a future campaign start time.", 422)
        plan["target"] = "new-campaign"
        operation("POST", "/sell/marketing/v1/ad_campaign", {"campaignName": data["name"], "marketplaceId": "EBAY_US",
                  "startDate": iso(start),
                  "fundingStrategy": {"fundingModel": "COST_PER_SALE", "bidPercentage": str(rate)}})
        plan["summary"] = [f"Create general ad campaign {data['name']}", f"Default ad rate: {rate}%. Add listings separately."]
    elif kind in ("campaign_control", "promotion_control"):
        target = segment(data["resource_id"])
        resource = "ad_campaign" if kind == "campaign_control" else "promotion"
        if resource == "promotion" and data["action"] == "end":
            raise EbayFailure("Use pause to stop a discount.", 422)
        if resource == "ad_campaign":
            current = await client.request("GET", f"/sell/marketing/v1/{resource}/{target}")
            if current.get("fundingStrategy", {}).get("fundingModel") != "COST_PER_SALE":
                raise EbayFailure("Only general campaigns charged per sale can be controlled here.", 422)
            details = {"Funding": current.get("fundingStrategy"), "Status": current.get("campaignStatus"),
                       "Starts": current.get("startDate"), "Ends": current.get("endDate"),
                       "Inventory selection rules": current.get("campaignCriterion")}
            if (current.get("campaignCriterion") or {}).get("autoSelectFutureInventory"):
                details["Ongoing scope"] = "Future matching listings will automatically be advertised and incur fees at the campaign's rates. Resuming also re-enables this continuing selection."
            ads = await campaign_ads(client, target)
            current = {**current, "ads": ads}
            details["Advertised listings and effective rates"] = [{
                "listing": ad.get("listingId") or ad.get("inventoryReferenceId") or ad.get("adId"),
                "rate (%)": ad.get("bidPercentage") or current["fundingStrategy"].get("bidPercentage"),
                "status": ad.get("adStatus"),
            } for ad in ads]
        else:
            if "@" in data["resource_id"] and not data["resource_id"].endswith("@EBAY_US"):
                raise EbayFailure("Choose an eBay US promotion.", 422)
            target = segment(data["resource_id"] if "@" in data["resource_id"] else data["resource_id"] + "@EBAY_US")
            try:
                current = await client.request("GET", f"/sell/marketing/v1/item_price_markdown/{target}")
            except EbayFailure as exc:
                if exc.status != 404:
                    raise
                current = await client.request("GET", f"/sell/marketing/v1/item_promotion/{target}")
            details = {key: current.get(key) for key in ("promotionStatus", "promotionType", "startDate", "endDate",
                       "budget", "discountRules", "inventoryCriterion", "selectedInventoryDiscounts", "autoSelectFutureInventory")}
        plan["context"] = current
        operation("POST", f"/sell/marketing/v1/{resource}/{target}/{data['action']}", {})
        plan["target"] = data["resource_id"]
        plan["summary"] = [f"{data['action'].capitalize()} {current.get('campaignName') or current.get('name') or target}",
                           *[f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in details.items() if value is not None]]
    elif kind == "revise":
        before = await owned_listing(client, data["listing_id"])
        if before["type"] != "FixedPriceItem":
            raise EbayFailure("Only fixed-price listings can be revised here.", 422)
        if data["quantity"] < int(before["soldQuantity"] or 0):
            raise EbayFailure("Quantity cannot be lower than the quantity already sold.", 422)
        root = ET.Element("ReviseFixedPriceItemRequest", xmlns=NS["e"])
        item = ET.SubElement(root, "Item")
        for name, value in {"ItemID": data["listing_id"], "Title": data["title"], "Description": data["description"],
                            "StartPrice": dollars(money_cents(data["price"])), "Quantity": str(data["quantity"])}.items():
            ET.SubElement(item, name).text = value
        operation("POST", "/ws/api.dll", xml=trading_xml(root), call="ReviseFixedPriceItem")
        plan["context"] = before
        plan["target"] = data["listing_id"]
        plan["summary"] = [f"Update live listing {before['title']}", f"New title: {data['title']}",
                           f"${data['price']} · total quantity {data['quantity']}", data["description"]]
    return plan


def clock():
    return datetime.now(UTC).replace(tzinfo=None)


def _repeatable(kind: str) -> tuple[str, ...]:
    return ("sending", "unknown") if kind in ("campaign_control", "promotion_control", "mark_read") else ("sending", "unknown", "sent")


async def review(kind: str, payload: dict) -> dict:
    client = await EbayClient.connect()
    plan = await prepare(client, kind, payload)
    # eBay has answered; record the review with a short session of its own.
    return await in_worker_session(_open_review, client.seller[0], kind, plan, digest(plan))


def _ad_listing_ids(operations: list[dict]) -> set[str]:
    return {item["listingId"] for operation in operations for item in operation["body"]["requests"]}


def _has_unresolved_action(db: Session, account_id: str, plan: dict, action_id: str | None = None) -> bool:
    query = db.query(EbayAction.resource_id, EbayAction.ad_listing_ids).filter_by(account_id=account_id, kind=plan["kind"]).filter(
        EbayAction.state.in_(("sending", "unknown")),
    )
    if action_id is not None:
        query = query.filter(EbayAction.id != action_id)
    listing_ids = _ad_listing_ids(plan["operations"]) if plan["kind"] == "ad" else set()
    # Older ad rows were keyed by listing ID; bulk rows retain campaign and membership.
    return any(resource_id == plan["target"] or (prior_ids is None and resource_id in listing_ids)
               or not listing_ids.isdisjoint(prior_ids or ()) for resource_id, prior_ids in query)


def _open_review(db: Session, account_id: str, kind: str, plan: dict, fingerprint: str) -> dict:
    if _has_unresolved_action(db, account_id, plan):
        raise EbayFailure("An earlier action for this item has an uncertain result. Check eBay and mark it checked in Activity first.", 409)
    if db.query(EbayAction.id).filter_by(account_id=account_id, fingerprint=fingerprint).filter(
        EbayAction.state.in_(_repeatable(kind)),
    ).first():
        raise EbayFailure("This action was already sent or has an uncertain result. Check eBay before repeating it.", 409)
    action = EbayAction(account_id=account_id, kind=kind, resource_id=plan["target"], fingerprint=fingerprint,
                        expires_at=clock() + timedelta(minutes=10), state="preview")
    db.add(action)
    db.commit()
    return {"id": action.id, "summary": plan["summary"], "images": plan.get("images", []), "expiresAt": action.expires_at.isoformat() + "Z"}


def _ad_result(operations: list[dict], results: list[dict]) -> tuple[str, str]:
    requested = _ad_listing_ids(operations)
    responses = {item["listingId"]: item for result in results
                 for item in result.get("responses", []) if item.get("listingId") in requested}
    accepted = {identifier for identifier, item in responses.items()
                if item.get("statusCode") in (200, 201) and not item.get("errors")}
    rejected = {identifier for identifier, item in responses.items()
                if isinstance(item.get("statusCode"), int) and 400 <= item["statusCode"] < 500}
    missing = requested - accepted - rejected
    message = f"eBay added {len(accepted)} of {len(requested)} listings to the campaign."
    if rejected:
        message += " eBay declined these listing IDs: " + ", ".join(sorted(rejected)) + "."
    if missing:
        message += " eBay did not confirm these listing IDs: " + ", ".join(sorted(missing)) + ". Check eBay before trying again."
    return ("unknown" if missing else "sent" if accepted else "failed"), message


async def create_listing_ad(client: EbayClient, path: str, listing_id: str, rate: Decimal) -> None:
    operation = ad_creation(path, [listing_id], rate)
    response = await client.request(operation["method"], operation["path"], body=operation["body"])
    state, message = _ad_result([operation], [response])
    if state != "sent":
        raise EbayFailure(message, 409)


async def execute(action_id: str, kind: str, payload: dict) -> dict:
    """Send one reviewed action. No database connection is held while eBay answers."""
    client = await EbayClient.connect()
    account_id, fingerprint = await in_worker_session(_reviewed, action_id, client.seller[0], kind)
    plan = await prepare(client, kind, payload)
    if digest(plan) != fingerprint:
        raise EbayFailure("The input, listing, order, or account changed. Review the action again.", 409)
    await asyncio.to_thread(assert_identity, client.seller)
    # Nothing has reached eBay if the request drops while claiming, so the claim ends as failed.
    await claim_in_worker_session(_claim, lambda _claimed: in_worker_session(_settle, action_id, "failed", None),
                                  action_id, account_id, fingerprint, plan)
    completed = 0
    result = {}
    ad_results: list[dict] = []
    try:
        for operation in plan["operations"]:
            try:
                result = await client.request(**operation)
            except Exception:
                if kind != "ad" or not ad_results:
                    raise
                # Report earlier replies and leave the remaining IDs unconfirmed.
                break
            if kind == "refund" and result.get("refundStatus") == "FAILED":
                raise EbayFailure("eBay rejected this refund. No refund was issued.", 422)
            if kind == "ad":
                ad_results.append(result)
                completed += 1
                continue
            # Bulk Inventory calls can return HTTP 200 with individual failures.
            if any(r.get("statusCode", 200) >= 400 or r.get("errors") for r in result.get("responses", [])):
                raise EbayFailure("eBay rejected one or more inventory updates. Check the live listing before trying again.")
            completed += 1
        if kind == "ad":
            state, message = _ad_result(plan["operations"], ad_results)
            await asyncio.shield(in_worker_session(_settle, action_id, state, None))
            return {"state": state, "id": action_id, "message": message}
    except BaseException as exc:
        # Remote HTTP 409 may mean eBay already ran the write; only a deliberate
        # pre-send conflict (e.g. connection changed, code="rejected") is definite.
        definite = (isinstance(exc, EbayFailure) and completed == 0
                    and (exc.status in (400, 401, 403, 404, 422, 429)
                         or (exc.status == 409 and exc.code == "rejected")))
        # Shielded: a dropped request must not leave the action marked as sending.
        await asyncio.shield(in_worker_session(_settle, action_id, "failed" if definite else "unknown", None))
        if isinstance(exc, asyncio.CancelledError):
            raise
        if definite:
            raise
        return {"state": "unknown", "id": action_id, "message": "The result is uncertain or only part finished. Check eBay before repeating. Nothing will retry automatically."}
    receipt_id = str(result.get("receiptId") or result.get("offerId") or result.get("listingId") or result.get("emailCampaignId") or result.get("refundId") or result.get("fileId") or "")[:200]
    await asyncio.shield(in_worker_session(_settle, action_id, "sent", receipt_id))
    return {"state": "sent", "id": action_id, "receiptId": receipt_id,
            "message": "eBay accepted the refund; payment is pending. Check the order for its final status." if kind == "refund" and result.get("refundStatus") == "PENDING" else "eBay confirmed the action."}


def _reviewed(db: Session, action_id: str, account_id: str, kind: str) -> tuple[str, str]:
    action = db.get(EbayAction, action_id)
    if not action or action.account_id != account_id or action.kind != kind or action.state != "preview" or action.expires_at < clock():
        raise EbayFailure("This review expired or was already used. Review the action again.", 409)
    return action.account_id, action.fingerprint


def _claim(db: Session, action_id: str, account_id: str, fingerprint: str, plan: dict) -> None:
    kind = plan["kind"]
    if db.query(EbayAction.id).filter(EbayAction.account_id == account_id, EbayAction.fingerprint == fingerprint,
                                     EbayAction.state.in_(_repeatable(kind)), EbayAction.id != action_id).first():
        raise EbayFailure("This action was already sent or has an uncertain result.", 409)
    try:
        listing_ids = sorted(_ad_listing_ids(plan["operations"])) if kind == "ad" else None
        claimed = db.execute(update(EbayAction).where(EbayAction.id == action_id, EbayAction.state == "preview")
                             .values(state="sending", ad_listing_ids=listing_ids))
        if type_cast(CursorResult, claimed).rowcount != 1:
            raise EbayFailure("This action already started.", 409)
        # Check after taking the sending slot: a competing action may have just settled as unknown.
        if _has_unresolved_action(db, account_id, plan, action_id):
            db.rollback()
            raise EbayFailure("An earlier action for this item needs a result check in Activity.", 409)
        db.execute(update(EbayAction).where(EbayAction.account_id == account_id, EbayAction.fingerprint == fingerprint,
                                           EbayAction.state == "preview", EbayAction.id != action_id).values(state="superseded"))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise EbayFailure("Another eBay action is running. Wait for its result.", 409) from exc


def _settle(db: Session, action_id: str, state: str, receipt_id: str | None) -> None:
    values: dict = {"state": state}
    if state != "unknown":
        values["ad_listing_ids"] = None
    if receipt_id is not None:
        values["receipt_id"] = receipt_id
    db.execute(update(EbayAction).where(EbayAction.id == action_id).values(**values))
    db.commit()


def activity(db: Session) -> dict:
    seller = identity()[0]
    rows = db.query(EbayAction).filter_by(account_id=seller).filter(EbayAction.state != "preview").order_by(EbayAction.created_at.desc()).limit(100).all()
    return {"rows": [{"id": a.id, "title": a.kind.replace("_", " "), "subtitle": a.resource_id,
                      "status": a.state, "amount": None, "fields": {"Receipt": a.receipt_id, "Date": a.created_at.isoformat() + "Z"}, "children": []} for a in rows]}


def recover(db: Session) -> None:
    db.query(EbayAction).filter_by(state="sending").update({"state": "unknown"})
    db.commit()
