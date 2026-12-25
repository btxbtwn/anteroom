"""Preview first, then send only seller-approved eBay offers.

Automation runs locally for individual rules or an approved all-listings policy.
A committed reservation precedes every buyer-facing call. Ambiguous outcomes block all
further sends for that listing until the seller checks Seller Hub.
"""
from __future__ import annotations
from typing import cast as type_cast
from sqlalchemy.engine import CursorResult

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import case, or_, update
from sqlalchemy.orm import Session

from anteroom.database import SessionLocal, claim_in_worker_session, in_worker_session
from anteroom.models.conversation import Conversation, new_id
from anteroom.models.ebay_offer import EbayOfferAttempt, EbayOfferPolicy, EbayOfferRule
from anteroom.models.marketplace_sale import MarketplaceSale, PAID_STATUSES
from anteroom.services import ebay_api, process_handoff
from anteroom.services.keychain import get_marketplace_accounts
from anteroom.services.marketplace_accounts import SignInRequired

log = logging.getLogger("anteroom.ebay_offers")
CHECK_INTERVAL_S = 15 * 60
PREVIEW_TTL = timedelta(minutes=15)
SEND_COOLDOWN = timedelta(hours=24)
UNKNOWN_NOTE = "Send result unknown. Check offers in Seller Hub, then mark this checked. Offers for this listing are paused."
_task: asyncio.Task | None = None
# The last automatic check and its error, per seller on the web ("" on the Mac).
_checks: dict[str, tuple[str, str | None]] = {}


def _seller() -> str:
    from anteroom.services.service_context import current

    context = current()
    return context.seller_id if context is not None else ""


class OfferConflict(ValueError):
    pass


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def account_id() -> str:
    account = get_marketplace_accounts().get("ebay") or {}
    if not account.get("accountId") or not account.get("accessToken"):
        raise SignInRequired("Connect eBay before previewing offers.")
    return str(account["accountId"])


def _offer_listing_id(entry: dict) -> str | None:
    if entry.get("sold_here") or entry.get("state") not in (None, "live", "failed"):
        return None
    return entry.get("listing_id")


def _listing_id(db: Session, conv: Conversation) -> str | None:
    from anteroom.services.marketplace_delist import listings

    return _offer_listing_id(listings(db, conv.id).get("ebay") or {})


def _check_rule_loaded(
    rule: EbayOfferRule,
    *,
    current_account: str,
    conv: Conversation | None,
    current_listing_id: str | None,
    sold_conv_ids: set[str],
    blocked_rule_ids: set[str],
    current_time: datetime,
) -> None:
    if current_account != rule.account_id:
        raise OfferConflict("The connected eBay account changed. Preview again.")
    if not conv or conv.status == "sold" or current_listing_id != rule.listing_id:
        raise OfferConflict("This item sold or its eBay listing changed. Refresh your listings before making offers.")
    if conv.id in sold_conv_ids:
        raise OfferConflict("A marketplace reported this item sold. Offers are blocked.")
    if rule.id in blocked_rule_ids:
        raise OfferConflict(UNKNOWN_NOTE)
    if rule.last_attempt_at and rule.last_attempt_at > current_time - SEND_COOLDOWN:
        raise OfferConflict("An offer was sent in the last 24 hours. Wait before sending another.")


def _load_preview_context(
    db: Session,
    seller: str,
    conv_ids: list[str],
) -> tuple[
    dict[str, Conversation],
    dict[str, str | None],
    dict[str, EbayOfferRule],
    set[str],
    set[str],
]:
    from anteroom.services.marketplace_delist import listings_for

    if not conv_ids:
        return {}, {}, {}, set(), set()
    convs = {
        conv.id: conv
        for conv in db.query(Conversation).filter(Conversation.id.in_(conv_ids)).all()
    }
    listings_by_conv = listings_for(db, list(convs.values())) if convs else {}
    listing_ids_by_conv = {
        conv_id: _offer_listing_id((entry or {}).get("ebay") or {})
        for conv_id, entry in listings_by_conv.items()
    }
    listing_ids = list(dict.fromkeys(lid for lid in listing_ids_by_conv.values() if lid))
    rules_by_listing = (
        {
            rule.listing_id: rule
            for rule in db.query(EbayOfferRule)
            .filter(EbayOfferRule.account_id == seller, EbayOfferRule.listing_id.in_(listing_ids))
            .all()
        }
        if listing_ids
        else {}
    )
    sold_conv_ids: set[str] = {
        cid
        for (cid,) in db.query(MarketplaceSale.conversation_id)
        .filter(
            MarketplaceSale.conversation_id.in_(conv_ids),
            MarketplaceSale.order_status.in_((*PAID_STATUSES, "cancellation_pending")),
        )
        .all()
        if cid is not None
    }
    rule_ids = [rule.id for rule in rules_by_listing.values()]
    blocked_rule_ids: set[str] = (
        {
            rid
            for (rid,) in db.query(EbayOfferAttempt.rule_id)
            .filter(
                EbayOfferAttempt.rule_id.in_(rule_ids),
                EbayOfferAttempt.state.in_(("sending", "unknown")),
            )
            .all()
        }
        if rule_ids
        else set()
    )
    return convs, listing_ids_by_conv, rules_by_listing, sold_conv_ids, blocked_rule_ids


def _local_check(db: Session, rule: EbayOfferRule) -> None:
    if account_id() != rule.account_id:
        raise OfferConflict("The connected eBay account changed. Preview again.")
    conv = db.get(Conversation, rule.conversation_id)
    if not conv or conv.status == "sold" or _listing_id(db, conv) != rule.listing_id:
        raise OfferConflict("This item sold or its eBay listing changed. Refresh your listings before making offers.")
    if db.query(MarketplaceSale.id).filter(MarketplaceSale.conversation_id == conv.id, MarketplaceSale.order_status.in_((*PAID_STATUSES, "cancellation_pending"))).first():
        raise OfferConflict("A marketplace reported this item sold. Offers are blocked.")
    if db.query(EbayOfferAttempt.id).filter(
        EbayOfferAttempt.rule_id == rule.id,
        EbayOfferAttempt.state.in_(("sending", "unknown")),
    ).first():
        raise OfferConflict(UNKNOWN_NOTE)
    if rule.last_attempt_at and rule.last_attempt_at > now() - SEND_COOLDOWN:
        raise OfferConflict("An offer was sent in the last 24 hours. Wait before sending another.")


def normalize_waterfall(steps: list[dict] | None) -> list[dict] | None:
    if not steps:
        return None
    from anteroom.services.listing_promotions import PromotionError, normalize_waterfall_steps

    try:
        return normalize_waterfall_steps(steps, min_discount=5)
    except PromotionError as exc:
        raise ValueError(str(exc)) from exc


def next_waterfall_step(db: Session, rule: EbayOfferRule, steps: list[dict] | None, *, moment: datetime | None = None) -> dict | None:
    """Return the next due waterfall step for an eBay offer rule, or None if still waiting / complete."""
    if not steps:
        return None
    current_time = moment or now()
    last = (
        db.query(EbayOfferAttempt)
        .filter(
            EbayOfferAttempt.rule_id == rule.id,
            EbayOfferAttempt.state == "sent",
            EbayOfferAttempt.sent_at.isnot(None),
        )
        .order_by(EbayOfferAttempt.sent_at.desc())
        .first()
    )
    if last is None:
        return steps[0]
    last_step = int(last.waterfall_step or 1)
    assert last.sent_at is not None
    if last_step >= len(steps):
        return None
    upcoming = steps[last_step]
    wait = max(SEND_COOLDOWN, timedelta(minutes=int(upcoming["delay_minutes"])))
    if current_time < last.sent_at + wait:
        return None
    return upcoming


def attempt_out(attempt: EbayOfferAttempt, rule: EbayOfferRule, title: str | None = None) -> dict:
    return {
        "id": attempt.id, "ruleId": rule.id, "listingId": rule.listing_id, "title": title,
        "currentPrice": ebay_api.dollars(attempt.current_price_cents),
        "offerPrice": ebay_api.dollars(attempt.offer_price_cents),
        "minimumPrice": ebay_api.dollars(attempt.minimum_price_cents),
        "discountPercent": attempt.discount_percent, "waterfallStep": attempt.waterfall_step,
        "state": attempt.state,
        "note": attempt.note, "recipientCount": attempt.recipient_count,
        "createdAt": attempt.created_at.isoformat() + "Z",
        "expiresAt": attempt.expires_at.isoformat() + "Z",
    }


def status(db: Session) -> dict:
    from anteroom.models.marketplace_listing import MarketplaceListing
    from anteroom.services.marketplace_delist import known_listings, reported_sales
    from anteroom.services.vendoo_import import parse_notes

    last_check, last_error = _checks.get(_seller(), (None, None))
    account = get_marketplace_accounts().get("ebay") or {}
    seller = str(account.get("accountId") or "")
    policy = db.query(EbayOfferPolicy).filter_by(account_id=seller).first()
    rules = {r.listing_id: r for r in db.query(EbayOfferRule).filter_by(account_id=seller).all()}
    listings = []
    seen = set()
    sold = {row[0] for row in db.query(MarketplaceSale.conversation_id).filter(MarketplaceSale.order_status.in_((*PAID_STATUSES, "cancellation_pending"))).all()}
    # Sale-backed items are excluded below. Load the remaining links once;
    # calling the full delist read for every item made thousands of queries.
    native = {identity: {'ebay': {'listing_url': url}} for identity, url in db.query(
        MarketplaceListing.conversation_id, MarketplaceListing.listing_url,
    ).filter(MarketplaceListing.marketplace == 'ebay').all()}
    for conv in db.query(Conversation).filter(Conversation.status != "sold").order_by(Conversation.title).all():
        if conv.id in sold:
            continue
        notes = parse_notes(conv.notes)
        entry = known_listings(notes, native.get(conv.id, {}), reported_sales(notes)).get('ebay') or {}
        listing_id = _offer_listing_id(entry)
        if not listing_id or listing_id in seen:
            continue
        seen.add(listing_id)
        rule = rules.get(listing_id)
        listings.append({
            "conversationId": conv.id, "listingId": listing_id, "title": conv.title or listing_id,
            "ruleId": rule.id if rule else None, "enabled": bool(rule and rule.enabled),
            "discountPercent": rule.discount_percent if rule else 10,
            "minimumPrice": ebay_api.dollars(rule.minimum_price_cents) if rule else "",
            "waterfallSteps": list(rule.waterfall_steps or []) if rule else [],
        })
    history = []
    for attempt, rule, title in db.query(EbayOfferAttempt, EbayOfferRule, Conversation.title).join(
        EbayOfferRule, EbayOfferRule.id == EbayOfferAttempt.rule_id,
    ).outerjoin(Conversation, Conversation.id == EbayOfferRule.conversation_id).filter(
        EbayOfferRule.account_id == seller, EbayOfferAttempt.state != "preview",
    ).order_by(case((EbayOfferAttempt.state.in_(("unknown", "sending")), 0), else_=1),
               EbayOfferAttempt.created_at.desc()).limit(50).all():
        history.append(attempt_out(attempt, rule, title))
    return {"connected": bool(account.get("accessToken")), "listings": listings, "history": history,
            "allListings": {"enabled": bool(policy and policy.enabled),
                            "discountPercent": policy.discount_percent if policy else 10,
                            "minimumPrice": ebay_api.dollars(policy.minimum_price_cents) if policy and policy.minimum_price_cents > 1 else "",
                            "waterfallSteps": list(policy.waterfall_steps or []) if policy else []},
            "checkIntervalMinutes": CHECK_INTERVAL_S // 60, "lastCheck": last_check, "lastError": last_error}


async def preview(
    selections: list[dict],
    discount_percent: int,
    *,
    waterfall_steps: list[dict] | None = None,
    waterfall_step: int | None = None,
) -> dict:
    """Price each selection on eBay. Database work is batched into two short sessions, released before eBay answers."""
    seller = account_id()
    normalized_steps = normalize_waterfall(waterfall_steps)
    effective_discount = normalized_steps[0]["discount_percent"] if normalized_steps and waterfall_step is None else discount_percent
    effective_step = waterfall_step if waterfall_step is not None else (1 if normalized_steps else None)
    eligible = await ebay_api.eligible_items()
    if not selections:
        return {"offers": []}
    targets = await in_worker_session(_preview_targets, seller, selections, effective_discount)
    rows: list[dict | None] = [None] * len(selections)
    to_save: list[tuple[int, dict, int, int, int]] = []
    for index, (row, minimum, skipped) in enumerate(targets):
        if skipped is not None:
            rows[index] = {**row, "state": "skipped", "note": skipped}
            continue
        try:
            price = await ebay_api.listing_price(row["listingId"])
            # Round up to the cent, so rounding never increases the requested discount.
            offer = (price * (100 - effective_discount) + 99) // 100
            if offer < minimum:
                raise OfferConflict("This discount would go below your minimum price. Lower the discount or skip this item.")
            if offer * 100 > price * 95:
                raise OfferConflict("This price is too low to offer at least 5% off after rounding.")
            to_save.append((index, row, minimum, price, offer))
        except (ValueError, ebay_api.EbayError) as exc:
            rows[index] = {**row, "state": "skipped", "note": str(exc)}
    if to_save:
        saved_by_index = await in_worker_session(
            _save_previews, seller, to_save, effective_discount, normalized_steps, effective_step,
        )
        for index, row, _minimum, _price, _offer in to_save:
            saved = saved_by_index[index]
            if saved.get("state") == "skipped":
                rows[index] = saved
            else:
                rows[index] = {**row, **saved, "eligible": row["listingId"] in eligible}
    return {"offers": [row for row in rows if row is not None]}


def _preview_targets(
    db: Session,
    seller: str,
    selections: list[dict],
    discount_percent: int,
) -> list[tuple[dict, int, str | None]]:
    """Validate each selection's listing and minimum in one batched session. Saves nothing."""
    conv_ids = list(dict.fromkeys(selection["conversation_id"] for selection in selections))
    convs, listing_ids_by_conv, rules_by_listing, sold_conv_ids, blocked_rule_ids = _load_preview_context(
        db, seller, conv_ids,
    )
    current_time = now()
    seen: set[str] = set()
    targets: list[tuple[dict, int, str | None]] = []
    for selection in selections:
        conv_id = selection["conversation_id"]
        conv = convs.get(conv_id)
        listing_id = listing_ids_by_conv.get(conv.id) if conv else None
        title = conv.title if conv else "Missing listing"
        row = {"conversationId": conv_id, "title": title, "listingId": listing_id}
        try:
            minimum = ebay_api.money_cents(selection["minimum_price"])
            if not listing_id or listing_id in seen:
                raise OfferConflict("Select a distinct listing with a linked eBay listing.")
            assert conv is not None  # A listing ID was read from this conversation.
            seen.add(listing_id)
            rule = rules_by_listing.get(listing_id)
            if rule is None:
                rule = EbayOfferRule(
                    id=new_id(), account_id=seller, listing_id=listing_id, conversation_id=conv.id,
                    discount_percent=discount_percent, minimum_price_cents=minimum, enabled=False,
                )
            _check_rule_loaded(
                rule,
                current_account=account_id(),
                conv=conv,
                current_listing_id=listing_id,
                sold_conv_ids=sold_conv_ids,
                blocked_rule_ids=blocked_rule_ids,
                current_time=current_time,
            )
        except (ValueError, ebay_api.EbayError) as exc:
            targets.append((row, 0, str(exc)))
        else:
            targets.append((row, minimum, None))
    return targets


def _save_previews(
    db: Session,
    seller: str,
    candidates: list[tuple[int, dict, int, int, int]],
    discount_percent: int,
    waterfall_steps: list[dict] | None = None,
    waterfall_step: int | None = None,
) -> dict[int, dict]:
    """Re-check state and save all valid preview rows in one transaction."""
    conv_ids = list(dict.fromkeys(row["conversationId"] for _index, row, _minimum, _price, _offer in candidates))
    convs, listing_ids_by_conv, rules_by_listing, sold_conv_ids, blocked_rule_ids = _load_preview_context(
        db, seller, conv_ids,
    )
    current_time = now()
    results: dict[int, dict] = {}
    staged: list[tuple[int, dict, EbayOfferRule, int, int, int]] = []
    has_new_rules = False
    for index, row, minimum, price, offer in candidates:
        try:
            conv = convs.get(row["conversationId"])
            if conv is None:
                raise OfferConflict("This item sold or its eBay listing changed. Refresh your listings before making offers.")
            listing_id = row["listingId"]
            existing = rules_by_listing.get(listing_id)
            if existing is not None:
                _check_rule_loaded(
                    existing,
                    current_account=account_id(),
                    conv=conv,
                    current_listing_id=listing_ids_by_conv.get(conv.id),
                    sold_conv_ids=sold_conv_ids,
                    blocked_rule_ids=blocked_rule_ids,
                    current_time=current_time,
                )
                rule = existing
                if rule.conversation_id != conv.id:
                    rule.conversation_id = conv.id
                    rule.enabled = False
            else:
                rule = EbayOfferRule(
                    id=new_id(),
                    account_id=seller,
                    listing_id=listing_id,
                    conversation_id=conv.id,
                    discount_percent=discount_percent,
                    minimum_price_cents=minimum,
                    enabled=False,
                )
                _check_rule_loaded(
                    rule,
                    current_account=account_id(),
                    conv=conv,
                    current_listing_id=listing_ids_by_conv.get(conv.id),
                    sold_conv_ids=sold_conv_ids,
                    blocked_rule_ids=blocked_rule_ids,
                    current_time=current_time,
                )
                db.add(rule)
                rules_by_listing[listing_id] = rule
                has_new_rules = True
            if waterfall_steps is not None:
                rule.waterfall_steps = waterfall_steps
            staged.append((index, row, rule, minimum, price, offer))
        except (ValueError, ebay_api.EbayError) as exc:
            results[index] = {**row, "state": "skipped", "note": str(exc)}
    if staged:
        if has_new_rules:
            # Flush parent rules before inserting child attempts (no ORM relationship).
            db.flush()
        pending: list[tuple[int, dict, EbayOfferAttempt, EbayOfferRule]] = []
        for index, row, rule, minimum, price, offer in staged:
            attempt = EbayOfferAttempt(
                rule_id=rule.id,
                current_price_cents=price,
                offer_price_cents=offer,
                discount_percent=discount_percent,
                waterfall_step=waterfall_step,
                minimum_price_cents=minimum,
                state="preview",
                expires_at=current_time + PREVIEW_TTL,
            )
            db.add(attempt)
            pending.append((index, row, attempt, rule))
        db.flush()
        for index, row, attempt, rule in pending:
            results[index] = attempt_out(attempt, rule, row["title"])
        db.commit()
    return results


def _get_preview(db: Session, attempt_id: str) -> tuple[EbayOfferAttempt, EbayOfferRule]:
    attempt = db.get(EbayOfferAttempt, attempt_id)
    rule = db.get(EbayOfferRule, attempt.rule_id) if attempt else None
    if not attempt or not rule or rule.account_id != account_id():
        raise OfferConflict("Offer preview not found for the connected account.")
    if attempt.state != "preview" or attempt.expires_at < now():
        raise OfferConflict("This preview expired or was already used. Preview again.")
    _local_check(db, rule)
    return attempt, rule


def enable(db: Session, attempt_ids: list[str]) -> dict:
    policy = db.query(EbayOfferPolicy).filter_by(account_id=account_id()).first()
    if policy and policy.enabled:
        raise OfferConflict("Pause all-listings offers before enabling individual rules.")
    pairs = [_get_preview(db, attempt_id) for attempt_id in attempt_ids]
    for attempt, rule in pairs:
        rule.discount_percent = attempt.discount_percent
        rule.minimum_price_cents = attempt.minimum_price_cents
        rule.enabled = True
        attempt.state = "enabled"
        attempt.note = "Automatic offers approved. Anteroom checks every 15 minutes while running."
    db.commit()
    return {"ok": True}


def enable_all(
    db: Session,
    discount_percent: int,
    minimum_price: str | None,
    *,
    waterfall_steps: list[dict] | None = None,
) -> dict:
    seller = account_id()
    normalized_steps = normalize_waterfall(waterfall_steps)
    base_discount = normalized_steps[0]["discount_percent"] if normalized_steps else discount_percent
    minimum = ebay_api.money_cents(minimum_price) if minimum_price else 1
    policy = db.query(EbayOfferPolicy).filter_by(account_id=seller).first()
    if not policy:
        policy = EbayOfferPolicy(account_id=seller)
        db.add(policy)
    policy.approval_id = new_id()
    policy.discount_percent, policy.minimum_price_cents, policy.enabled = base_discount, minimum, True
    policy.waterfall_steps = normalized_steps
    # Switching scope replaces individual automatic approvals, preserving their journals.
    db.query(EbayOfferRule).filter_by(account_id=seller).update({"enabled": False})
    db.commit()
    return {"ok": True}


def _pause_policy(db: Session, seller: str) -> None:
    db.query(EbayOfferPolicy).filter_by(account_id=seller).update({"enabled": False})


def pause(db: Session, rule_id: str | None = None) -> dict:
    seller = account_id()
    query = db.query(EbayOfferRule).filter_by(account_id=seller)
    if rule_id:
        query = query.filter_by(id=rule_id)
    else:
        _pause_policy(db, seller)
    query.update({"enabled": False}, synchronize_session="fetch")
    db.commit()
    return {"ok": True}


def resolve(db: Session, attempt_id: str) -> dict:
    attempt = db.get(EbayOfferAttempt, attempt_id)
    rule = db.get(EbayOfferRule, attempt.rule_id) if attempt else None
    if not attempt or not rule or rule.account_id != account_id() or attempt.state != "unknown":
        raise OfferConflict("This offer does not need a Seller Hub check.")
    attempt.state = "checked"
    attempt.note = "Seller checked the result in Seller Hub. Automation remains paused."
    rule.enabled = False
    # Keep the 24-hour cooldown; acknowledging an uncertain send is not permission to repeat it.
    db.commit()
    return {"ok": True}


async def send(attempt_id: str, *, automatic: bool = False, policy_approval: str | None = None) -> dict:
    """Send one previewed offer. The reservation is committed first; no connection is held while eBay answers."""
    listing_id = await in_worker_session(_preview_listing, attempt_id)
    eligible = await ebay_api.eligible_items()
    if listing_id not in eligible:
        raise OfferConflict("This listing no longer has eligible buyers. Preview again later.")
    live_price = await ebay_api.listing_price(listing_id)
    token = await ebay_api.access_token("ebay")
    with process_handoff.marketplace_work():
        # Refresh after network waits so a sale, pause, or account switch takes effect.
        # A request dropped while reserving sent nothing: the reservation is released and the rule's timer restored.
        previous_attempt_at, offer_price = await claim_in_worker_session(
            _reserve, lambda reserved: in_worker_session(_settle, attempt_id, {
                "state": "failed", "note": "Stopped before eBay was asked. No offer was sent.", "restore": True,
            }, reserved[0], None), attempt_id, token, live_price, automatic, policy_approval)
        try:
            count = await ebay_api.send_offer(listing_id, offer_price, token=token)
        except SignInRequired as exc:
            outcome = {
                "state": "failed",
                "note": str(exc),
                "restore": True,
                "pause_rule": automatic,
                "pause_policy": bool(policy_approval),
            }
        except ebay_api.EbayError as exc:
            rate_limited = exc.retry_after_s is not None or "limiting requests" in str(exc).lower()
            outcome = {
                "state": "failed",
                "note": str(exc),
                # Keep the 24h cooldown on automatic per-listing rejections
                # so one rejected listing is not retried every 15 minutes and does not pause the whole policy.
                "restore": (not automatic) or rate_limited,
                "pause_rule": automatic and not policy_approval and not rate_limited,
                "pause_policy": False,
            }
        except asyncio.CancelledError:
            await asyncio.shield(in_worker_session(_settle, attempt_id, {
                "state": "unknown", "note": UNKNOWN_NOTE,
                "pause_rule": True, "pause_policy": False,
            }, previous_attempt_at, policy_approval))
            raise
        except Exception:
            # Any unexpected exception after reservation is ambiguous. Never retry
            # this listing, but keep the store-wide all-listings policy enabled.
            outcome = {
                "state": "unknown",
                "note": UNKNOWN_NOTE,
                "pause_rule": True,
                "pause_policy": False,
            }
        else:
            outcome = {"state": "sent", "recipient_count": count,
                       "note": f"eBay confirmed offers sent to {count} interested {'buyer' if count == 1 else 'buyers'}."}
        return await asyncio.shield(in_worker_session(_settle, attempt_id, outcome, previous_attempt_at, policy_approval))


def _preview_listing(db: Session, attempt_id: str) -> str:
    _attempt, rule = _get_preview(db, attempt_id)
    return rule.listing_id


def _allowed_discounts(base: int, steps: list[dict] | None) -> set[int]:
    allowed = {base}
    for step in steps or []:
        if isinstance(step, dict) and isinstance(step.get("discount_percent"), int):
            allowed.add(step["discount_percent"])
    return allowed


def _reserve(db: Session, attempt_id: str, token: str, live_price: int, automatic: bool,
             policy_approval: str | None) -> tuple[datetime | None, int]:
    """Check the preview again and reserve the send, committed before eBay is called."""
    attempt, rule = _get_preview(db, attempt_id)
    if (get_marketplace_accounts().get("ebay") or {}).get("accessToken") != token:
        raise OfferConflict("The eBay connection changed. Preview again before sending.")
    if live_price != attempt.current_price_cents:
        raise OfferConflict("The live eBay price changed. Preview again before sending.")
    if attempt.offer_price_cents < attempt.minimum_price_cents:
        raise OfferConflict("The offer is below the approved minimum price.")
    if automatic and not policy_approval and (
        not rule.enabled
        or attempt.discount_percent not in _allowed_discounts(rule.discount_percent, rule.waterfall_steps)
        or rule.minimum_price_cents != attempt.minimum_price_cents
    ):
        raise OfferConflict("The automatic offer rule changed or was paused.")
    previous_attempt_at = rule.last_attempt_at
    reservation = update(EbayOfferRule).where(
        EbayOfferRule.id == rule.id,
        or_(EbayOfferRule.last_attempt_at.is_(None), EbayOfferRule.last_attempt_at <= now() - SEND_COOLDOWN),
    )
    if policy_approval:
        policy_row = db.query(EbayOfferPolicy).filter_by(account_id=rule.account_id, approval_id=policy_approval).first()
        if not policy_row or attempt.discount_percent not in _allowed_discounts(policy_row.discount_percent, policy_row.waterfall_steps):
            db.rollback()
            raise OfferConflict("The all-listings offer rule changed or was paused.")
        # Serialize pause/edit against the reservation; never approve from a stale sweep.
        approved = db.execute(update(EbayOfferPolicy).where(
            EbayOfferPolicy.account_id == rule.account_id,
            EbayOfferPolicy.approval_id == policy_approval,
            EbayOfferPolicy.enabled.is_(True),
            EbayOfferPolicy.minimum_price_cents == attempt.minimum_price_cents,
        ).values(enabled=True))
        if type_cast(CursorResult, approved).rowcount != 1:
            db.rollback()
            raise OfferConflict("The all-listings offer rule changed or was paused.")
    elif automatic:
        # A control request can commit from another thread between the read and
        # this write. Approval and reservation must be checked atomically.
        reservation = reservation.where(
            EbayOfferRule.enabled.is_(True),
            EbayOfferRule.minimum_price_cents == attempt.minimum_price_cents,
        )
    reserved = db.execute(reservation.values(last_attempt_at=now()))
    if type_cast(CursorResult, reserved).rowcount != 1:
        db.rollback()
        raise OfferConflict("Another offer was already sent or started for this listing.")
    attempt.state = "sending"
    attempt.sent_at = now()
    offer_price = attempt.offer_price_cents
    # Crash or cancellation after this commit leaves a durable unresolved send.
    db.commit()
    return previous_attempt_at, offer_price


def _settle(db: Session, attempt_id: str, outcome: dict, previous_attempt_at: datetime | None,
            policy_approval: str | None) -> dict:
    """Record what eBay answered for a reserved send."""
    attempt = db.get(EbayOfferAttempt, attempt_id)
    assert attempt is not None  # Reserved above; attempts are never deleted.
    rule = db.get(EbayOfferRule, attempt.rule_id)
    assert rule is not None
    attempt.state = outcome["state"]
    attempt.note = outcome["note"]
    if "recipient_count" in outcome:
        attempt.recipient_count = outcome["recipient_count"]
    if outcome.get("restore"):
        rule.last_attempt_at = previous_attempt_at
    if outcome.get("pause_rule"):
        rule.enabled = False
    if outcome.get("pause_policy") and policy_approval:
        _pause_policy(db, rule.account_id)
    db.commit()
    return attempt_out(attempt, rule)


async def send_previews(attempt_ids: list[str]) -> dict:
    rows = []
    for attempt_id in attempt_ids:
        try:
            rows.append(await send(attempt_id))
        except (OfferConflict, SignInRequired, ebay_api.EbayError, httpx.HTTPError) as exc:
            note = "Can't reach eBay. No offer was sent." if isinstance(exc, httpx.HTTPError) else str(exc)
            rows.append({"id": attempt_id, "state": "skipped", "note": note})
    return {"offers": rows}


def _policy(db: Session, seller: str) -> tuple[str | None, int, str, list[dict] | None] | None:
    policy = db.query(EbayOfferPolicy).filter_by(account_id=seller).first()
    if not policy or not policy.enabled:
        return None
    return (
        policy.approval_id,
        policy.discount_percent,
        ebay_api.dollars(policy.minimum_price_cents),
        list(policy.waterfall_steps) if policy.waterfall_steps else None,
    )


def _policy_step_for_listing(db: Session, seller: str, listing_id: str, steps: list[dict] | None) -> tuple[int | None, int | None]:
    if not steps:
        return None, None
    rule = db.query(EbayOfferRule).filter_by(account_id=seller, listing_id=listing_id).first()
    if rule is None:
        return int(steps[0]["discount_percent"]), int(steps[0]["step"])
    nxt = next_waterfall_step(db, rule, steps)
    if nxt is None:
        return None, -1
    return int(nxt["discount_percent"]), int(nxt["step"])


def _policy_item_step(
    db: Session,
    seller: str,
    approval: str | None,
    listing_id: str,
    discount: int,
    steps: list[dict] | None,
) -> tuple[bool, int | None, int | None]:
    """Re-verify the policy approval and resolve any waterfall step in one session."""
    current = _policy(db, seller)
    if current is None or current[0] != approval:
        return False, None, None
    if not steps:
        return True, discount, None
    step_discount, step_num = _policy_step_for_listing(db, seller, listing_id, steps)
    return True, step_discount, step_num


def _enabled_rules(db: Session, seller: str) -> list[tuple[str, str]]:
    return [
        (rule_id, listing_id)
        for rule_id, listing_id in db.query(EbayOfferRule.id, EbayOfferRule.listing_id)
        .filter_by(account_id=seller, enabled=True)
        .all()
    ]


def _rule_target(db: Session, rule_id: str, eligible: set[str]) -> tuple[str | None, str, int, int | None] | None:
    rule = db.get(EbayOfferRule, rule_id)
    if rule is None or not rule.enabled or rule.listing_id not in eligible:
        return None
    _local_check(db, rule)
    if rule.waterfall_steps:
        step = next_waterfall_step(db, rule, rule.waterfall_steps)
        if step is None:
            return None
        return rule.conversation_id, ebay_api.dollars(rule.minimum_price_cents), int(step["discount_percent"]), int(step["step"])
    return rule.conversation_id, ebay_api.dollars(rule.minimum_price_cents), rule.discount_percent, None


async def run_automation() -> None:
    """One automatic offer sweep. Each database step uses its own short session."""
    if process_handoff.draining():
        return
    checked = now().isoformat() + "Z"
    _checks[_seller()] = (checked, None)
    try:
        seller = account_id()
        policy = await in_worker_session(_policy, seller)
        if policy is not None:
            approval, discount, minimum, policy_steps = policy
            eligible = await ebay_api.eligible_items()
            if not eligible:
                return
            # Discover anew each round so future imports/listings need no manual selection.
            listings = (await in_worker_session(status))["listings"]
            for item in listings:
                if process_handoff.draining():
                    break
                if item["listingId"] not in eligible:
                    continue
                policy_active, step_discount_opt, step_num = await in_worker_session(
                    _policy_item_step, seller, approval, item["listingId"], discount, policy_steps,
                )
                if not policy_active:
                    break
                if step_num == -1 or step_discount_opt is None:
                    continue
                step_discount = step_discount_opt
                result = await preview(
                    [{"conversation_id": item["conversationId"], "minimum_price": minimum}],
                    step_discount,
                    waterfall_step=step_num,
                )
                offer = result["offers"][0]
                if offer["state"] == "preview" and not process_handoff.draining():
                    try:
                        sent = await send(offer["id"], automatic=True, policy_approval=approval)
                    except OfferConflict:
                        pass
                    else:
                        if sent.get("state") == "unknown" or (
                            sent.get("state") == "failed"
                            and "limiting requests" in str(sent.get("note") or "").lower()
                        ):
                            break
            return
        enabled_rules = await in_worker_session(_enabled_rules, seller)
        if not enabled_rules:
            return
        # One eligibility read for the sweep; recheck immediately before each send.
        eligible = await ebay_api.eligible_items()
        if not eligible:
            return
        for rule_id, listing_id in enabled_rules:
            if process_handoff.draining():
                break
            if listing_id not in eligible:
                continue
            try:
                target = await in_worker_session(_rule_target, rule_id, eligible)
                if target is None:
                    continue
                conversation_id, rule_minimum, rule_discount, step_num = target
                result = await preview(
                    [{"conversation_id": conversation_id, "minimum_price": rule_minimum}],
                    rule_discount,
                    waterfall_step=step_num,
                )
                offer = result["offers"][0]
                if offer["state"] == "preview" and not process_handoff.draining():
                    sent = await send(offer["id"], automatic=True)
                    if sent.get("state") == "unknown" or (
                        sent.get("state") == "failed"
                        and "limiting requests" in str(sent.get("note") or "").lower()
                    ):
                        break
            except OfferConflict:
                continue
    except SignInRequired as exc:
        _checks[_seller()] = (checked, str(exc))
    except Exception:
        _checks[_seller()] = (checked, "Could not complete the eBay offer check. Check your connection and try a preview.")
        log.error("eBay offer check failed; no unconfirmed sends will be retried")


async def _timer() -> None:
    while True:
        # Never send as a side effect of startup or enabling a rule.
        await asyncio.sleep(CHECK_INTERVAL_S)
        from anteroom.services.mac_workspace import account_shown

        # The account sends them while this Mac's window shows it.
        if not account_shown():
            await run_automation()


def recover_interrupted() -> None:
    """A send still marked sending when the process starts was cut off: its
    result is unknown, so block that listing until the seller checks Seller Hub."""
    with SessionLocal() as db:
        interrupted = db.query(EbayOfferAttempt).filter_by(state="sending").all()
        for attempt in interrupted:
            attempt.state = "unknown"
            attempt.note = UNKNOWN_NOTE
            rule = db.get(EbayOfferRule, attempt.rule_id)
            assert rule is not None  # The attempt has a required rule foreign key.
            rule.enabled = False
        db.commit()


def start() -> None:
    global _task
    if _task and not _task.done():
        return
    recover_interrupted()
    _task = asyncio.create_task(_timer())


async def stop() -> None:
    global _task
    if _task:
        _task.cancel()
        try:
            await _task
        except asyncio.CancelledError:
            pass
        _task = None
