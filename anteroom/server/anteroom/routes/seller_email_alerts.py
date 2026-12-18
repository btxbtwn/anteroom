"""Hosted settings and previews for seller email alerts."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse

from anteroom.models.conversation import new_id
from anteroom.routes.api_contract import SellerEmailPreview, SellerEmailPreviewInput, SellerEmailSettings, SellerEmailTestResult
from anteroom.services import seller_email_deliveries as deliveries
from anteroom.services import seller_email_preferences as preferences
from anteroom.services.hosted_database import SellerDatabaseSession, get_seller_db, in_seller_session
from anteroom.services.seller_email_content import AlertCard, EmailMessage, render_email
from anteroom.services.seller_email_sender import EmailSendResult, configured_sender
from anteroom.services.seller_email_unsubscribe import UNSUBSCRIBE_PATH, unsubscribe_available, unsubscribe_link, unsubscribe_owner

router = APIRouter(prefix="/api/settings/email-alerts", tags=["settings"])
public_router = APIRouter()


def _settings(db: SellerDatabaseSession, values: preferences.SellerEmailPreferences) -> SellerEmailSettings:
    address = preferences.verified_address(db)
    if values.timezone is None and db.get_bind().dialect.name == "postgresql":
        values = values.model_copy(update={"timezone": preferences.cadence_timezone(db, db.user_id)})
    return SellerEmailSettings(
        preferences=values,
        recipient=address,
        sending_available=bool(address and configured_sender() and unsubscribe_available()),
    )


@router.get("", response_model=SellerEmailSettings)
def email_settings(response: Response, db=Depends(get_seller_db, scope="function")):
    response.headers["Cache-Control"] = "no-store"
    return _settings(db, preferences.read_preferences(db))


@router.put("", response_model=SellerEmailSettings)
def update_email_settings(values: preferences.SellerEmailPreferences, response: Response,
                          db=Depends(get_seller_db, scope="function")):
    response.headers["Cache-Control"] = "no-store"
    preferences.save_preferences(db, values)
    return _settings(db, preferences.read_preferences(db))


_EXAMPLES = {
    "item_sold": ("Sold on eBay", "Anteroom detected your sale.", [
        AlertCard("Vintage denim jacket", "The order is confirmed.", sku_and_bin="SKU DJ-014 · Bin 7",
                  prices_and_profit="$48.00 sale price · $31.62 estimated profit",
                  marketplace_status="Poshmark and Depop delisted."),
    ]),
    "still_listed": ("Sold on eBay, still live on Poshmark", "Review the listing before another sale comes in.", [
        AlertCard("Vintage denim jacket", "Poshmark did not confirm the delist.",
                  marketplace_status="Poshmark still listed · Depop delisted"),
    ]),
    "expired_session": ("Mercari needs a reconnect", "Sign in again in Settings → Connections.", [
        AlertCard("Mercari", "Anteroom is waiting to verify marketplace changes."),
    ]),
    "relist_gap": ("Depop relist needs attention", "Review the listing in Anteroom.", [
        AlertCard("Vintage denim jacket", "The old listing is down and Depop did not confirm a replacement."),
    ]),
    "scheduled_waiting": ("Scheduled listing waiting for Chrome", "Keep Chrome open with Anteroom Bridge connected to publish it.", [
        AlertCard("Vintage denim jacket", "Waiting for Chrome to list on Mercari.", settings_section="connections"),
    ]),
    "daily_digest": ("Your daily listing summary", "Yesterday’s sales and listings that need attention.", [
        AlertCard("3 sales yesterday", "", prices_and_profit="$126.50 total sale price"),
        AlertCard("Vintage denim jacket", "Still listed on Poshmark after a sale on eBay."),
        AlertCard("Mercari", "Reconnect to resume sync."),
    ]),
    "weekly_review": ("Your weekly business review", "Sales, goals, inventory and follow-ups from the last 7 days.", [
        AlertCard("Sales: 3 in the last 7 days", "Amounts follow the Prices and estimated profit setting.",
                  prices_and_profit="$126.50 gross sales · $78.20 known profit"),
        AlertCard("Sell-through and stale inventory", "4.2% sell-through; 2 active listings older than 90 days."),
        AlertCard("Missing data", "1 active listing lacks cost; 1 sale has incomplete figures."),
    ]),
}


@router.post("/preview", response_model=SellerEmailPreview)
def preview_email(body: SellerEmailPreviewInput, response: Response):
    response.headers["Cache-Control"] = "no-store"
    message = _example_mail(body, "#")
    return SellerEmailPreview(subject=message.subject, text=message.text, html=message.html)


def _example_mail(body: SellerEmailPreviewInput, link: str, *, test: bool = False) -> EmailMessage:
    subject, introduction, cards = _EXAMPLES[body.example]
    return render_email(
        f"Test email · {subject}" if test else subject, introduction, cards,
        appearance=body.preferences.appearance(), unsubscribe_url=link,
    )


def _reserve_test(db: SellerDatabaseSession, daily_limit: int) -> tuple[str, str, str]:
    address = preferences.verified_address(db)
    if not address:
        raise HTTPException(409, "Verify your account email address before sending a test.")
    link = unsubscribe_link(db.user_id)
    if not link:
        raise HTTPException(503, "Seller email sending is unavailable.")
    delivery_id = deliveries.reserve_delivery(db, "test", new_id(), daily_limit)
    if delivery_id is None:
        raise HTTPException(429, "The test email limit has been reached. Try again later.")
    return address, link, delivery_id


@router.post("/test", response_model=SellerEmailTestResult)
async def send_test_email(body: SellerEmailPreviewInput, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    sender = configured_sender()
    if sender is None:
        raise HTTPException(503, "Seller email sending is unavailable.")
    address, link, delivery_id = await in_seller_session(request, _reserve_test, sender.daily_limit)
    result = EmailSendResult(False, "unconfirmed")
    try:
        message = _example_mail(body, link, test=True)
        result = await sender.send(recipient=address, message=message, unsubscribe_url=link, delivery_id=delivery_id)
    finally:
        await in_seller_session(request, deliveries.settle_delivery, delivery_id, result)
    if not result.accepted:
        raise HTTPException(503, "The email provider did not accept the test email. Try again later.")
    return SellerEmailTestResult(accepted=True)


def _unsubscribe_page(text: str) -> HTMLResponse:
    return HTMLResponse(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"><title>Anteroom email alerts</title>'
        '</head><body><main><h1>Anteroom email alerts</h1>' + text + '</main></body></html>',
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@public_router.get(UNSUBSCRIBE_PATH + "{token}", include_in_schema=False)
def confirm_unsubscribe(token: str):
    if unsubscribe_owner(token) is None:
        raise HTTPException(404, "This unsubscribe link is invalid.")
    return _unsubscribe_page(
        '<p>Turn off seller email alerts for your Anteroom account.</p>'
        '<form method="post"><button name="List-Unsubscribe" value="One-Click">Unsubscribe</button></form>'
    )


@public_router.post(UNSUBSCRIBE_PATH + "{token}", include_in_schema=False)
async def unsubscribe_email_alerts(token: str, request: Request):
    owner = unsubscribe_owner(token)
    if owner is None:
        raise HTTPException(404, "This unsubscribe link is invalid.")
    async with request.form(max_files=0, max_fields=1, max_part_size=128) as form:
        if form.get("List-Unsubscribe") != "One-Click":
            raise HTTPException(400, "Confirm the unsubscribe to turn off email alerts.")
    await asyncio.to_thread(preferences.unsubscribe, owner)
    return _unsubscribe_page("<p>Seller email alerts are off.</p>")
