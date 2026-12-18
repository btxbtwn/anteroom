"""Official eBay reads for the buyer inbox: messages and incoming Best Offers."""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
import xml.etree.ElementTree as ET

from anteroom.services.ebay_client import EbayClient, EbayFailure, NS, trading_xml

MAX_CONVERSATIONS = 100
MAX_MESSAGES = 100
MAX_OFFERS = 200
MESSAGE_PAGE_SIZE = 50


def _iso(value: object) -> str:
    if isinstance(value, str) and value.strip():
        return value
    return datetime.now(UTC).isoformat()


def _offer_cents(value: object) -> int | None:
    text = str(value or "").strip().replace(",", "")
    if not text:
        return None
    try:
        amount = Decimal(text)
    except InvalidOperation:
        return None
    if not amount.is_finite() or amount <= 0 or amount > Decimal("1000000"):
        return None
    return int((amount * 100).quantize(Decimal("1")))


def _conversation_messages(conversation: dict, detail: dict) -> list[dict]:
    buyer = str(
        conversation.get("otherPartyUsername") or conversation.get("buyerUsername")
        or conversation.get("conversationTitle") or "Buyer"
    )[:200]
    raw = detail.get("messages")
    raw_messages: list[object] = raw if isinstance(raw, list) else []
    messages: list[dict] = []
    for entry in raw_messages:
        if not isinstance(entry, dict):
            continue
        message_id = entry.get("messageId")
        sender = entry.get("senderUsername")
        body = entry.get("messageBody")
        if not isinstance(message_id, str) or not message_id or not isinstance(body, str):
            continue
        buyer_message = not isinstance(sender, str) or not sender or sender == buyer
        messages.append({
            "id": message_id,
            "from_buyer": buyer_message,
            "kind": "message",
            "body": body,
            "unread": False,
            "created_at": _iso(entry.get("createdDate")),
        })
    messages.sort(key=lambda row: row["created_at"])
    unread = conversation.get("unreadCount")
    unread = unread if type(unread) is int and unread > 0 else 0
    for row in reversed([item for item in messages if item["from_buyer"]]):
        if unread <= 0:
            break
        row["unread"] = True
        unread -= 1
    return messages[-MAX_MESSAGES:]


async def _conversations(client: EbayClient) -> list[dict]:
    rows: list[dict] = []
    for page in range(4):
        offset = page * 25
        body = await client.request(
            "GET", "/commerce/message/v1/conversation",
            params={"limit": 25, "offset": offset, "conversation_type": "FROM_MEMBERS"},
        )
        batch = body.get("conversations") if isinstance(body, dict) else None
        if not isinstance(batch, list):
            raise ValueError("unreadable eBay conversations")
        rows.extend(row for row in batch if isinstance(row, dict))
        if len(batch) < 25 or len(rows) >= MAX_CONVERSATIONS:
            break
    return rows[:MAX_CONVERSATIONS]


async def _conversation_detail(client: EbayClient, conversation_id: str) -> dict:
    from anteroom.services.ebay_client import segment

    messages: list[object] = []
    offset = 0
    while len(messages) < MAX_MESSAGES:
        body = await client.request(
            "GET", f"/commerce/message/v1/conversation/{segment(conversation_id)}",
            params={"limit": MESSAGE_PAGE_SIZE, "offset": offset, "conversation_type": "FROM_MEMBERS"},
        )
        page = body.get("messages") if isinstance(body, dict) else None
        if not isinstance(page, list) or not page:
            break
        messages.extend(page)
        if len(page) < MESSAGE_PAGE_SIZE:
            break
        offset += len(page)
    return {"messages": messages[:MAX_MESSAGES]}


async def _offers(client: EbayClient) -> list[dict]:
    result = await client.trading("GetBestOffers", {"BestOfferStatus": "Active"})
    root = result.get("xml") if isinstance(result, dict) else None
    if root is None:
        raise ValueError("unreadable eBay best offers")
    rows: list[dict] = []
    for offer in root.findall(".//e:BestOffer", NS)[:MAX_OFFERS]:
        offer_id = offer.findtext("e:BestOfferID", namespaces=NS) or ""
        item_id = offer.findtext("e:ItemID", namespaces=NS) or ""
        buyer = offer.findtext("e:Buyer/e:UserID", namespaces=NS) or "Buyer"
        price = offer.find("e:Price", NS)
        amount = _offer_cents(price.text if price is not None else None)
        if not offer_id or not item_id or amount is None:
            continue
        status = (offer.findtext("e:Status", namespaces=NS) or "Active").strip()
        if status.lower() not in {"active", "pending"}:
            continue
        rows.append({
            "offer_id": offer_id,
            "item_id": item_id,
            "title": offer.findtext("e:ItemTitle", namespaces=NS) or "",
            "buyer": buyer,
            "amount_cents": amount,
            "currency": (price.get("currencyID") if price is not None else None) or "USD",
            "created_at": _iso(offer.findtext("e:TimeCreated", namespaces=NS)
                               or offer.findtext("e:ExpirationTime", namespaces=NS)),
        })
    return rows


async def capture(*, client: EbayClient | None = None) -> dict:
    """Read the seller's eBay conversations and incoming Best Offers without changing anything."""
    if client is None:
        client = await EbayClient.connect()
    conversations = await _conversations(client)
    threads: list[dict] = []
    by_listing_buyer: dict[tuple[str, str], dict] = {}
    for conversation in conversations:
        thread_id = conversation.get("conversationId")
        if not isinstance(thread_id, str) or not thread_id:
            continue
        detail = await _conversation_detail(client, thread_id)
        messages = _conversation_messages(conversation, detail)
        buyer = str(
            conversation.get("otherPartyUsername") or conversation.get("buyerUsername")
            or conversation.get("conversationTitle") or "Buyer"
        )[:200]
        listing_id = conversation.get("listingId") or conversation.get("referenceId") or conversation.get("itemId")
        listing_title = conversation.get("listingTitle") or conversation.get("referenceTitle")
        thread = {
            "id": thread_id,
            "buyer": buyer,
            "listing_id": listing_id if isinstance(listing_id, str) else None,
            "listing_title": listing_title if isinstance(listing_title, str) else None,
            "messages": messages,
        }
        threads.append(thread)
        if thread["listing_id"]:
            by_listing_buyer[(thread["listing_id"], buyer)] = thread
    for offer in await _offers(client):
        key = (offer["item_id"], offer["buyer"])
        thread = by_listing_buyer.get(key)
        if thread is None:
            thread = {
                "id": f"offer:{offer['item_id']}:{offer['buyer']}"[:256],
                "buyer": offer["buyer"][:200],
                "listing_id": offer["item_id"],
                "listing_title": offer["title"][:500] or None,
                "messages": [],
            }
            threads.append(thread)
            by_listing_buyer[key] = thread
        thread["messages"].append({
            "id": f"offer:{offer['offer_id']}",
            "from_buyer": True,
            "kind": "offer",
            "offer_amount_cents": offer["amount_cents"],
            "currency": offer["currency"],
            "unread": True,
            "created_at": offer["created_at"],
        })
    return {"ok": True, "threads": threads}


async def send_reply(thread_id: str, message: str, *, client: EbayClient | None = None) -> str | None:
    """Send one reply through eBay's official message API. Returns its message id if eBay gave one."""
    if client is None:
        client = await EbayClient.connect()
    from anteroom.services.marketplace_accounts import SignInRequired

    if not thread_id or len(thread_id) > 256:
        raise EbayFailure("eBay conversation is missing.", 422)
    try:
        body = await client.request(
            "POST", "/commerce/message/v1/send_message",
            body={"conversationId": thread_id, "messageText": message},
        )
    except SignInRequired:
        raise
    if isinstance(body, dict):
        nested = body.get("message")
        receipt = body.get("messageId") or (nested.get("messageId") if isinstance(nested, dict) else None)
        return str(receipt) if isinstance(receipt, (str, int)) and str(receipt) else None
    return None


async def respond_to_offer(
    *, action: str, offer_id: str, item_id: str, counter_amount_cents: int | None = None,
    currency: str = "USD", client: EbayClient | None = None,
) -> str:
    """Accept, decline or counter one eBay Best Offer through the Trading API."""
    if action not in ("accept", "decline", "counter"):
        raise EbayFailure("Choose accept, decline or counter.", 422)
    if not offer_id or len(offer_id) > 256 or not item_id or len(item_id) > 256:
        raise EbayFailure("eBay offer is missing its listing or offer ID.", 422)
    if action == "counter" and (type(counter_amount_cents) is not int or counter_amount_cents <= 0):
        raise EbayFailure("Enter a valid eBay counter amount.", 422)
    if client is None:
        client = await EbayClient.connect()
    root = ET.Element("RespondToBestOfferRequest", xmlns=NS["e"])
    ET.SubElement(root, "ItemID").text = item_id
    ET.SubElement(root, "BestOfferID").text = offer_id
    ET.SubElement(root, "Action").text = {"accept": "Accept", "decline": "Decline", "counter": "Counter"}[action]
    if action == "counter" and counter_amount_cents is not None:
        price = ET.SubElement(root, "CounterOfferPrice", currencyID=currency or "USD")
        price.text = f"{counter_amount_cents // 100}.{counter_amount_cents % 100:02d}"
    await client.request("POST", "/ws/api.dll", xml=trading_xml(root), call="RespondToBestOffer")
    return offer_id
