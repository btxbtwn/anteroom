"""Hosted subscription tiers, Smart Credit weights, feature entitlements, and per-seller usage metering.

Desktop execution (where ``service_context.current()`` is ``None``) uses the
seller's own provider keys and is never metered or limited by subscription
tiers. Hosted accounts default to the Free tier unless assigned another plan
in ``seller_plans`` or matched by ``ANTEROOM_UNLIMITED_EMAILS``.

Monthly cap and feature enforcement stays OFF by default
(``PLAN_LIMITS_ENFORCED = False``) across hosted web, iPhone/API, MCP, and
background processing until an explicitly approved future release ships with a
working upgrade path. Tiers, assignments, usage metering, and refunds remain
active while enforcement is off.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
import os
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from anteroom.models.ownership import LOCAL_USER_ID
from anteroom.models.subscription import PlanUsageEvent, SellerPlan
from anteroom.services.photoroom import StudioOptions
from anteroom.services.service_context import current

_EXEMPT_LISTED_ITEM: ContextVar[bool] = ContextVar("anteroom_exempt_listed_item", default=False)

# Cap and feature enforcement stays off until an explicitly approved release adds
# a working self-serve upgrade path (see deploy/fly/README.md for prerequisites).
PLAN_LIMITS_ENFORCED: bool = False

# Self-serve checkout and recurring billing are not open yet. Every plan screen
# must show price, trial, next renewal, refund terms and the cancellation path
# before payment. Keep this copy honest until billing exists, and update it,
# the API contract and docs/billing-terms.md in the release that enables
# checkout or PLAN_LIMITS_ENFORCED.
BILLING_ENABLED: bool = False
PLAN_TRIAL_DAYS: int = 0
PLAN_SUPPORT_EMAIL: str = "support@myanteroom.com"


def limits_enforced() -> bool:
    """Return whether hosted Smart Credit, listed-item, and feature gates block requests."""
    return PLAN_LIMITS_ENFORCED


@contextmanager
def exempt_listed_item_count():
    """Exempt relists (take down + re-list of existing live items) from monthly item counting."""
    token = _EXEMPT_LISTED_ITEM.set(True)
    try:
        yield
    finally:
        _EXEMPT_LISTED_ITEM.reset(token)


def is_listed_item_exempt() -> bool:
    return _EXEMPT_LISTED_ITEM.get()


REASON_CREDIT_LIMIT = "plan_credit_limit"
REASON_LISTING_LIMIT = "plan_listing_limit"
REASON_FEATURE_LOCKED = "plan_feature_locked"

# Smart Credit weights (1 credit ≈ $0.02 COGS).
AI_LISTING_CREDITS = 5
PHOTO_CUTOUT_CREDITS = 1
PHOTO_STUDIO_CREDITS = 5
MEASUREMENT_READ_CREDITS = 4
COMPS_REFRESH_CREDITS = 2

KIND_AI_LISTING = "ai_listing"
KIND_AI_LISTING_REFUND = "ai_listing_refund"
KIND_PHOTO_CUTOUT = "photo_cutout"
KIND_PHOTO_STUDIO = "photo_studio"
KIND_PHOTO_REFUND = "photo_refund"
KIND_MEASUREMENT_READ = "measurement_read"
KIND_MEASUREMENT_REFUND = "measurement_refund"
KIND_COMPS_REFRESH = "comps_refresh"
KIND_COMPS_REFUND = "comps_refund"
KIND_LISTED_ITEM = "listed_item"

FeatureName = Literal["core_sync", "growth_automations", "plaid_expenses", "mcp_access"]
_FEATURE_LABELS: dict[FeatureName, tuple[str, str]] = {
    "core_sync": ("Auto-delist and quantity sync", "Lister ($14.99/mo)"),
    "growth_automations": ("Marketplace sharing, auto-offers, auto-relist, and scheduled automations", "Pro ($59.99/mo)"),
    "plaid_expenses": ("Bank and card expense sync (Plaid)", "Pro ($59.99/mo)"),
    "mcp_access": ("MCP agent access", "Pro ($59.99/mo)"),
}

BILLING_INTERVALS = frozenset({"monthly", "annual"})
UNLIMITED_EMAILS_ENV = "ANTEROOM_UNLIMITED_EMAILS"
DEFAULT_UNLIMITED_EMAILS = frozenset({
    "cristianarielcanizares@gmail.com",
    "xyzcanizarez@gmail.com",
})


@dataclass(frozen=True)
class PlanFeatures:
    core_sync: bool = False
    growth_automations: bool = False
    plaid_expenses: bool = False
    mcp_access: bool = False

    def to_dict(self) -> dict[str, bool]:
        return {
            "core_sync": self.core_sync,
            "growth_automations": self.growth_automations,
            "plaid_expenses": self.plaid_expenses,
            "mcp_access": self.mcp_access,
        }


@dataclass(frozen=True)
class PlanDefinition:
    id: str
    name: str
    tagline: str
    monthly_price_cents: int
    annual_price_cents: int
    monthly_credits: int | None
    monthly_listed_items: int | None
    credits_one_time: bool = False
    features: PlanFeatures = PlanFeatures()
    public: bool = True
    recommended: bool = False

    def has_feature(self, feature: FeatureName) -> bool:
        return bool(getattr(self.features, feature))

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "tagline": self.tagline,
            "monthly_price_cents": self.monthly_price_cents,
            "annual_price_cents": self.annual_price_cents,
            "monthly_credits": self.monthly_credits,
            "credits_one_time": self.credits_one_time,
            "monthly_listed_items": self.monthly_listed_items,
            "features": self.features.to_dict(),
            "recommended": self.recommended,
        }


PLANS: tuple[PlanDefinition, ...] = (
    PlanDefinition(
        id="free",
        name="Free",
        tagline="Try Anteroom with real listings and 25 starter credits",
        monthly_price_cents=0,
        annual_price_cents=0,
        monthly_credits=25,
        monthly_listed_items=10,
        credits_one_time=True,
        features=PlanFeatures(
            core_sync=False,
            growth_automations=False,
            plaid_expenses=False,
            mcp_access=False,
        ),
        public=True,
    ),
    PlanDefinition(
        id="lister",
        name="Lister",
        tagline="Casual resellers with auto-delist and full native forms",
        monthly_price_cents=1499,
        annual_price_cents=14990,
        monthly_credits=50,
        monthly_listed_items=None,
        features=PlanFeatures(
            core_sync=True,
            growth_automations=False,
            plaid_expenses=False,
            mcp_access=False,
        ),
        public=True,
    ),
    PlanDefinition(
        # Keep the stored ID of the paid tier now displayed as Growth.
        id="starter",
        name="Growth",
        tagline="Part-time resellers using AI drafting every week",
        monthly_price_cents=3499,
        annual_price_cents=34990,
        monthly_credits=400,
        monthly_listed_items=None,
        features=PlanFeatures(
            core_sync=True,
            growth_automations=False,
            plaid_expenses=False,
            mcp_access=False,
        ),
        public=True,
    ),
    PlanDefinition(
        id="pro",
        name="Pro",
        tagline="Full-time resellers with marketplace automations and P&L",
        monthly_price_cents=5999,
        annual_price_cents=59990,
        monthly_credits=900,
        monthly_listed_items=None,
        features=PlanFeatures(
            core_sync=True,
            growth_automations=True,
            plaid_expenses=True,
            mcp_access=True,
        ),
        public=True,
        recommended=True,
    ),
    PlanDefinition(
        id="business",
        name="Business",
        tagline="High-volume shops with heavy AI drafting & AI Studio",
        monthly_price_cents=9999,
        annual_price_cents=99990,
        monthly_credits=1400,
        monthly_listed_items=None,
        features=PlanFeatures(
            core_sync=True,
            growth_automations=True,
            plaid_expenses=True,
            mcp_access=True,
        ),
        public=True,
    ),
    PlanDefinition(
        id="unlimited",
        name="Unlimited",
        tagline="Unmetered internal account",
        monthly_price_cents=0,
        annual_price_cents=0,
        monthly_credits=None,
        monthly_listed_items=None,
        features=PlanFeatures(
            core_sync=True,
            growth_automations=True,
            plaid_expenses=True,
            mcp_access=True,
        ),
        public=False,
    ),
)

PLANS_BY_ID: dict[str, PlanDefinition] = {plan.id: plan for plan in PLANS}
PUBLIC_PLANS: tuple[PlanDefinition, ...] = tuple(plan for plan in PLANS if plan.public)


class PlanLimitError(HTTPException):
    """Raised when a hosted seller exhausts a Smart Credit, listed-item, or feature limit."""

    def __init__(self, detail: str, *, reason: str):
        super().__init__(status_code=402, detail=detail, headers={"X-Anteroom-Reason": reason})
        self.reason = reason


def unlimited_emails() -> frozenset[str]:
    """Emails granted the unmetered internal Unlimited plan.

    Defaults to the two approved owner accounts when ``ANTEROOM_UNLIMITED_EMAILS``
    is unset. Setting the env var overrides the list (an empty string disables it).
    """
    raw = os.environ.get(UNLIMITED_EMAILS_ENV)
    if raw is None:
        return DEFAULT_UNLIMITED_EMAILS
    return frozenset(part.strip().lower() for part in raw.split(",") if part.strip())


def current_period(now: datetime | None = None) -> str:
    """Current UTC billing period key (``YYYY-MM``)."""
    instant = (now or datetime.now(UTC)).astimezone(UTC)
    return f"{instant.year:04d}-{instant.month:02d}"


def next_reset_iso(now: datetime | None = None) -> str:
    """ISO-8601 timestamp when the current UTC calendar month resets."""
    instant = (now or datetime.now(UTC)).astimezone(UTC)
    if instant.month == 12:
        nxt = datetime(instant.year + 1, 1, 1, tzinfo=UTC)
    else:
        nxt = datetime(instant.year, instant.month + 1, 1, tzinfo=UTC)
    return nxt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _format_cents(cents: int) -> str:
    return f"${cents / 100:,.2f}"


def _plan_price_summary(plan: PlanDefinition, billing_interval: str) -> str:
    if plan.monthly_credits is None and plan.monthly_listed_items is None:
        return "Unmetered — not billed"
    if plan.monthly_price_cents == 0:
        return "Free — $0"
    if billing_interval == "annual":
        annual = _format_cents(plan.annual_price_cents)
        monthly = _format_cents((plan.annual_price_cents + 6) // 12)
        return f"{annual} per year ({monthly} per month)"
    return f"{_format_cents(plan.monthly_price_cents)} per month"


def billing_terms(plan: PlanDefinition, billing_interval: str) -> dict[str, Any]:
    """The plain-language terms every plan screen shows before any payment.

    Billing is off today, so no price is charged, no trial exists, no payment
    method is stored, no renewal is scheduled and no plan charge can be
    refunded. Cancellation is one step through support because no self-serve
    cancellation route exists; this presents that real path rather than
    inventing a billing provider.
    """
    unlimited = plan.monthly_credits is None and plan.monthly_listed_items is None
    free = not unlimited and plan.monthly_price_cents == 0

    if unlimited:
        trial_summary = "Internal accounts have no free trial and aren't billed."
        renewal_summary = "Internal accounts don't renew or bill."
        cancellation_summary = "Internal Unlimited account. There's nothing to cancel."
    elif free:
        trial_summary = "The Free plan is free for as long as you use it."
        renewal_summary = "The Free plan has no charge and doesn't renew."
        cancellation_summary = "You're on the Free plan. There's nothing to cancel."
    elif BILLING_ENABLED:
        # No checkout or billing provider ships yet. This branch is the place to
        # describe real charges, renewals and refunds in the same release that
        # turns billing on; see docs/billing-terms.md.
        trial_summary = f"Paid plans have no free trial ({PLAN_TRIAL_DAYS} days)."
        renewal_summary = "Billing is enabled. Your next renewal date will appear here once billing confirms it."
        cancellation_summary = (
            f"Cancel in one step by emailing {PLAN_SUPPORT_EMAIL} from your account email; "
            "we'll switch you to the Free plan when the current billing period ends."
        )
    else:
        trial_summary = "Paid plans have no free trial. You aren't charged for your current plan while billing is off."
        renewal_summary = (
            "Billing isn't open yet, so there's no payment method on file and nothing will renew or be charged."
        )
        cancellation_summary = (
            "Plans are managed by the Anteroom team right now. Cancel in one step by emailing "
            f"{PLAN_SUPPORT_EMAIL} from your account email; we'll move you to the Free plan. "
            "No plan charge applies while billing is off."
        )

    return {
        "billing_enabled": BILLING_ENABLED,
        "price_summary": _plan_price_summary(plan, billing_interval),
        "trial_days": PLAN_TRIAL_DAYS,
        "trial_summary": trial_summary,
        "next_renewal_at": None,
        "renewal_summary": renewal_summary,
        "refund_summary": (
            "No plan charges are being taken, so there is nothing to refund. "
            "Failed AI and photo calls return their Smart Credits automatically."
        ),
        "cancellation_summary": cancellation_summary,
        "cancellation_self_serve": False,
        "cancellation_support_email": PLAN_SUPPORT_EMAIL,
    }


def photo_credit_cost(options: StudioOptions) -> tuple[str, int]:
    """Smart Credit kind and cost for an AI Studio edit.

    Plain solid-background removal costs 1 credit ($0.02 COGS via Photoroom Basic);
    generative edits (shadows, ghost mannequin, flat lay, virtual model, or
    text-guided keep/exclude) cost 5 credits ($0.10 COGS via Photoroom Plus).
    """
    if options.plain_cutout:
        return KIND_PHOTO_CUTOUT, PHOTO_CUTOUT_CREDITS
    return KIND_PHOTO_STUDIO, PHOTO_STUDIO_CREDITS


def _lock_seller_usage(db: Session, user_id: str, *, preparation: bool = False) -> None:
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:identity, 0))"),
            {"identity": f"anteroom-plan-usage:{user_id}"},
        )
    elif preparation and bind.dialect.name == "sqlite":
        # Take SQLite's writer lock before checking for a concurrent reservation.
        db.execute(text("UPDATE plan_usage_events SET credits = credits WHERE 0"))


def _active_seller() -> tuple[str, str | None] | None:
    ctx = current()
    if ctx is None:
        return None
    return ctx.seller_id, ctx.seller_email


def resolve_plan(db: Session, user_id: str, email: str | None = None) -> tuple[PlanDefinition, str]:
    """Return ``(PlanDefinition, billing_interval)`` for ``user_id``."""
    resolved_email = email
    if resolved_email is None:
        active = _active_seller()
        if active is not None and active[0] == user_id:
            resolved_email = active[1]
    if resolved_email and resolved_email.strip().lower() in unlimited_emails():
        return PLANS_BY_ID["unlimited"], "monthly"
    row = db.scalar(select(SellerPlan).where(SellerPlan.user_id == user_id))
    if row is not None and row.plan_id in PLANS_BY_ID:
        interval = row.billing_interval if row.billing_interval in BILLING_INTERVALS else "monthly"
        return PLANS_BY_ID[row.plan_id], interval
    return PLANS_BY_ID["free"], "monthly"


def credits_used(db: Session, user_id: str, period: str) -> int:
    total = db.scalar(
        select(func.coalesce(func.sum(PlanUsageEvent.credits), 0)).where(
            PlanUsageEvent.user_id == user_id,
            PlanUsageEvent.period == period,
            PlanUsageEvent.kind != KIND_LISTED_ITEM,
        )
    )
    return max(0, int(total or 0))


def _allowance_filters(user_id: str, plan: PlanDefinition, period: str):
    filters = [
        PlanUsageEvent.user_id == user_id,
        PlanUsageEvent.kind != KIND_LISTED_ITEM,
        PlanUsageEvent.starter_credit.is_(plan.credits_one_time),
    ]
    if not plan.credits_one_time:
        filters.append(PlanUsageEvent.period == period)
    return filters


def credits_used_for_plan(db: Session, user_id: str, plan: PlanDefinition, period: str) -> int:
    total = db.scalar(
        select(func.coalesce(func.sum(PlanUsageEvent.credits), 0)).where(*_allowance_filters(user_id, plan, period))
    )
    return max(0, int(total or 0))


def listed_items_used(db: Session, user_id: str, period: str) -> int:
    total = db.scalar(
        select(func.count(func.distinct(PlanUsageEvent.conversation_id))).where(
            PlanUsageEvent.user_id == user_id,
            PlanUsageEvent.period == period,
            PlanUsageEvent.kind == KIND_LISTED_ITEM,
            PlanUsageEvent.conversation_id.is_not(None),
        )
    )
    return int(total or 0)


def _credit_limit_message(plan: PlanDefinition, *, needed: int, remaining: int, action: str) -> str:
    allowance = "one-time starter" if plan.credits_one_time else "monthly"
    window = "" if plan.credits_one_time else " this month"
    if remaining <= 0:
        return (
            f"You've used all {plan.monthly_credits:,} {allowance} Smart Credits on your {plan.name} plan{window}. "
            f"Manual listing and editing still work; upgrade in Settings → Usage for more AI {action}."
        )
    return (
        f"This {action} needs {needed} Smart Credits, and you have {remaining} left on your {plan.name} plan{window}. "
        f"Upgrade in Settings → Usage or choose fewer items."
    )


def _listing_limit_message(plan: PlanDefinition) -> str:
    return (
        f"You've reached the {plan.monthly_listed_items}-item monthly listing limit on the {plan.name} plan. "
        "You can still cross-list items you've already listed this month, update, relist, or delist. "
        "Paid plans include unlimited listings. Upgrade in Settings → Usage."
    )


def _feature_locked_message(plan: PlanDefinition, feature: FeatureName) -> str:
    label, target = _FEATURE_LABELS[feature]
    return f"{label} require the {target} plan (current plan: {plan.name}). Upgrade in Settings → Usage."


def require_feature(db: Session, feature: FeatureName) -> None:
    """Enforce a plan-level feature entitlement when hosted enforcement is active.

    Desktop execution (no active service context) is never restricted. Hosted
    execution fails closed if called outside a verified seller context.
    """
    active = _active_seller()
    if active is None or not limits_enforced():
        return
    user_id, email = active
    plan, _ = resolve_plan(db, user_id, email)
    if not plan.has_feature(feature):
        raise PlanLimitError(_feature_locked_message(plan, feature), reason=REASON_FEATURE_LOCKED)


@dataclass(frozen=True)
class CreditCharge:
    credits: int
    period: str
    starter_credit: bool
    reference_id: str | None = None
    user_id: str | None = None


def _preparation_event(
    db: Session, user_id: str, kind: str, reference_id: str, conversation_id: str | None,
) -> PlanUsageEvent | None:
    event = db.scalar(select(PlanUsageEvent).where(
        PlanUsageEvent.user_id == user_id,
        PlanUsageEvent.kind == kind,
        PlanUsageEvent.reference_id == reference_id,
    ))
    if event is not None and event.conversation_id != conversation_id:
        raise ValueError("Credit reference belongs to another conversation")
    return event


def _charge_credits_in_tx(
    db: Session,
    *,
    kind: str,
    cost: int,
    action: str,
    conversation_id: str | None = None,
    reference_id: str | None = None,
    now: datetime | None = None,
) -> CreditCharge | None:
    active = _active_seller()
    if active is None:
        return None
    user_id, email = active
    preparation_ref = reference_id if kind in (KIND_AI_LISTING, KIND_COMPS_REFRESH) else None
    _lock_seller_usage(db, user_id, preparation=preparation_ref is not None)
    if preparation_ref is not None:
        if not preparation_ref.strip():
            raise ValueError("Credit reference must not be blank")
        existing = _preparation_event(db, user_id, kind, preparation_ref, conversation_id)
        if existing is not None:
            if kind == KIND_AI_LISTING:
                return None
            return CreditCharge(existing.credits, existing.period, existing.starter_credit, reference_id, user_id)
    plan, _ = resolve_plan(db, user_id, email)
    period = current_period(now)
    if limits_enforced() and plan.monthly_credits is not None:
        used = credits_used_for_plan(db, user_id, plan, period)
        remaining = max(0, plan.monthly_credits - used)
        if used + cost > plan.monthly_credits:
            raise PlanLimitError(
                _credit_limit_message(plan, needed=cost, remaining=remaining, action=action),
                reason=REASON_CREDIT_LIMIT,
            )
    db.add(
        PlanUsageEvent(
            user_id=user_id,
            period=period,
            kind=kind,
            credits=cost,
            starter_credit=plan.credits_one_time,
            conversation_id=conversation_id,
            reference_id=reference_id,
            created_at=now or datetime.now(UTC),
        )
    )
    if preparation_ref is not None:
        db.flush()
        return CreditCharge(cost, period, plan.credits_one_time, reference_id, user_id)
    return CreditCharge(cost, period, plan.credits_one_time)


def _charge_and_commit(
    db: Session,
    *,
    kind: str,
    cost: int,
    action: str,
    conversation_id: str | None = None,
    reference_id: str | None = None,
    now: datetime | None = None,
) -> CreditCharge | None:
    charge = _charge_credits_in_tx(
        db,
        kind=kind,
        cost=cost,
        action=action,
        conversation_id=conversation_id,
        reference_id=reference_id,
        now=now,
    )
    if charge is not None:
        db.commit()
    return charge


def charge_ai_listing(
    db: Session,
    conversation_id: str,
    *,
    reference_id: str | None = None,
    now: datetime | None = None,
) -> int:
    """Record (and enforce when active) Smart Credits for an AI listing generation in the caller's transaction.

    Returns the credits charged (``0`` on desktop or replay). Does not commit; the caller
    commits atomically alongside enqueuing the draft task.
    """
    charge = _charge_credits_in_tx(
        db,
        kind=KIND_AI_LISTING,
        cost=AI_LISTING_CREDITS,
        action="listing generation",
        conversation_id=conversation_id,
        reference_id=reference_id,
        now=now,
    )
    return charge.credits if charge is not None else 0


def refund_ai_listing(
    db: Session,
    conversation_id: str,
    task_id: str,
    *,
    user_id: str | None = None,
    now: datetime | None = None,
) -> bool:
    """Refund the charge for a generation task that never ran or failed, in its charged period.

    Adds an append-only negative ledger row for the task's original charge. Does
    not commit; the caller commits alongside the task's terminal status.
    """
    active = _active_seller()
    owner = active[0] if active is not None else user_id
    if owner is None or (user_id is not None and owner != user_id):
        return False
    charge = db.scalar(
        select(PlanUsageEvent)
        .where(
            PlanUsageEvent.user_id == owner,
            PlanUsageEvent.kind == KIND_AI_LISTING,
            PlanUsageEvent.reference_id == task_id,
            PlanUsageEvent.credits > 0,
        )
        .order_by(PlanUsageEvent.created_at.desc())
        .limit(1)
    )
    if charge is None:
        return False
    already = db.scalar(
        select(PlanUsageEvent.id)
        .where(
            PlanUsageEvent.user_id == owner,
            PlanUsageEvent.kind == KIND_AI_LISTING_REFUND,
            PlanUsageEvent.reference_id == task_id,
        )
        .limit(1)
    )
    if already is not None:
        return False
    db.add(
        PlanUsageEvent(
            user_id=owner,
            period=charge.period,
            kind=KIND_AI_LISTING_REFUND,
            credits=-charge.credits,
            starter_credit=charge.starter_credit,
            conversation_id=conversation_id,
            reference_id=task_id,
            created_at=now or datetime.now(UTC),
        )
    )
    return True


def reserve_comps_refresh(
    db: Session,
    conversation_id: str,
    *,
    reference_id: str,
    now: datetime | None = None,
) -> CreditCharge | None:
    """Reserve once in the preparation transaction. Replays recover the original refund handle."""
    return _charge_credits_in_tx(
        db, kind=KIND_COMPS_REFRESH, cost=COMPS_REFRESH_CREDITS, action="sold comps lookup",
        conversation_id=conversation_id, reference_id=reference_id, now=now,
    )


def charge_comps_refresh(
    db: Session,
    conversation_id: str,
    *,
    reference_id: str | None = None,
    now: datetime | None = None,
) -> CreditCharge | None:
    """Commit a standalone search. Separate manual searches each get their own reference."""
    charge = reserve_comps_refresh(
        db, conversation_id, reference_id=uuid4().hex if reference_id is None else reference_id, now=now,
    )
    if charge is not None:
        db.commit()
    return charge


def _refund_credit(
    db: Session,
    charge: CreditCharge,
    *,
    kind: str,
    conversation_id: str | None,
    reference_id: str | None = None,
    now: datetime | None,
) -> None:
    active = _active_seller()
    if active is None:
        return
    user_id, _ = active
    db.add(
        PlanUsageEvent(
            user_id=user_id,
            period=charge.period,
            kind=kind,
            credits=-charge.credits,
            starter_credit=charge.starter_credit,
            conversation_id=conversation_id,
            reference_id=reference_id,
            created_at=now or datetime.now(UTC),
        )
    )
    db.commit()


def refund_comps_refresh(
    db: Session,
    conversation_id: str,
    charge: CreditCharge,
    *,
    now: datetime | None = None,
) -> None:
    """Refund reserved sold-comps credits to the original allowance."""
    active = _active_seller()
    if active is None:
        return
    user_id, _ = active
    if user_id != charge.user_id or charge.reference_id is None:
        raise ValueError("Invalid comps charge for this seller")
    _lock_seller_usage(db, user_id, preparation=True)
    original = _preparation_event(db, user_id, KIND_COMPS_REFRESH, charge.reference_id, conversation_id)
    if original is None:
        raise ValueError("Missing comps charge")
    if _preparation_event(db, user_id, KIND_COMPS_REFUND, charge.reference_id, conversation_id) is not None:
        db.commit()
        return
    _refund_credit(
        db, CreditCharge(original.credits, original.period, original.starter_credit),
        kind=KIND_COMPS_REFUND, conversation_id=conversation_id, reference_id=charge.reference_id, now=now,
    )


def reserve_measurement_credit(
    db: Session,
    conversation_id: str | None = None,
    *,
    reference_id: str | None = None,
    now: datetime | None = None,
) -> CreditCharge | None:
    """Atomically meter (and enforce when active) credits for a yardstick measurement read before calling the model."""
    return _charge_and_commit(
        db, kind=KIND_MEASUREMENT_READ, cost=MEASUREMENT_READ_CREDITS, action="measurement read",
        conversation_id=conversation_id, reference_id=reference_id, now=now,
    )


def refund_measurement_credit(
    db: Session,
    charge: CreditCharge,
    *,
    conversation_id: str | None = None,
    reference_id: str | None = None,
    now: datetime | None = None,
) -> None:
    """Refund a failed vision call to the original allowance."""
    _refund_credit(
        db, charge, kind=KIND_MEASUREMENT_REFUND, conversation_id=conversation_id, reference_id=reference_id, now=now,
    )


def check_photo_batch(
    db: Session,
    count: int,
    options: StudioOptions,
    *,
    now: datetime | None = None,
) -> None:
    """Pre-flight check that the seller can afford ``count`` AI Studio photos when enforcement is active."""
    active = _active_seller()
    if active is None or count <= 0 or not limits_enforced():
        return
    user_id, email = active
    plan, _ = resolve_plan(db, user_id, email)
    if plan.monthly_credits is None:
        return
    _kind, per_photo = photo_credit_cost(options)
    needed = count * per_photo
    used = credits_used_for_plan(db, user_id, plan, current_period(now))
    remaining = max(0, plan.monthly_credits - used)
    if used + needed > plan.monthly_credits:
        raise PlanLimitError(
            _credit_limit_message(plan, needed=needed, remaining=remaining, action="AI Studio edit"),
            reason=REASON_CREDIT_LIMIT,
        )


def reserve_photo_credit(
    db: Session,
    conversation_id: str,
    photo_id: str,
    options: StudioOptions,
    *,
    now: datetime | None = None,
) -> CreditCharge | None:
    """Atomically meter (and enforce when active) credits for one AI Studio photo call before hitting Photoroom."""
    kind, cost = photo_credit_cost(options)
    return _charge_and_commit(
        db, kind=kind, cost=cost, action="AI Studio edit",
        conversation_id=conversation_id, reference_id=photo_id, now=now,
    )


def refund_photo_credit(
    db: Session,
    conversation_id: str,
    photo_id: str,
    charge: CreditCharge,
    *,
    now: datetime | None = None,
) -> None:
    """Refund a failed Photoroom call to the original allowance."""
    _refund_credit(db, charge, kind=KIND_PHOTO_REFUND, conversation_id=conversation_id, reference_id=photo_id, now=now)


def _item_already_counted(db: Session, user_id: str, period: str, conversation_id: str) -> bool:
    existing = db.scalar(
        select(PlanUsageEvent.id)
        .where(
            PlanUsageEvent.user_id == user_id,
            PlanUsageEvent.period == period,
            PlanUsageEvent.kind == KIND_LISTED_ITEM,
            PlanUsageEvent.conversation_id == conversation_id,
        )
        .limit(1)
    )
    return existing is not None


def check_listed_item_allowance(
    db: Session,
    conversation_id: str,
    *,
    now: datetime | None = None,
) -> None:
    """Unlocked pre-check before Chrome preview / photo capture for monthly listed-item caps when active."""
    active = _active_seller()
    if active is None or not limits_enforced():
        return
    user_id, email = active
    plan, _ = resolve_plan(db, user_id, email)
    if plan.monthly_listed_items is None:
        return
    period = current_period(now)
    if _item_already_counted(db, user_id, period, conversation_id):
        return
    if listed_items_used(db, user_id, period) >= plan.monthly_listed_items:
        raise PlanLimitError(_listing_limit_message(plan), reason=REASON_LISTING_LIMIT)


def require_and_record_listed_item(
    db: Session,
    conversation_id: str,
    *,
    marketplace: str,
    now: datetime | None = None,
) -> None:
    """Atomically meter (and enforce when active) the monthly distinct-item cap in the caller's tx."""
    active = _active_seller()
    if active is None:
        return
    user_id, email = active
    _lock_seller_usage(db, user_id)
    plan, _ = resolve_plan(db, user_id, email)
    period = current_period(now)
    if _item_already_counted(db, user_id, period, conversation_id):
        return
    if limits_enforced() and plan.monthly_listed_items is not None:
        if listed_items_used(db, user_id, period) >= plan.monthly_listed_items:
            raise PlanLimitError(_listing_limit_message(plan), reason=REASON_LISTING_LIMIT)
    db.add(
        PlanUsageEvent(
            user_id=user_id,
            period=period,
            kind=KIND_LISTED_ITEM,
            credits=0,
            conversation_id=conversation_id,
            reference_id=marketplace,
            created_at=now or datetime.now(UTC),
        )
    )


def seller_subscription_summary(
    db: Session,
    user_id: str,
    *,
    email: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Current plan, Smart Credit balance, listed items, feature flags, and public catalog for Settings → Usage."""
    instant = (now or datetime.now(UTC)).astimezone(UTC)
    period = current_period(instant)
    plan, billing_interval = resolve_plan(db, user_id, email)
    rows = db.execute(
        select(
            PlanUsageEvent.kind,
            func.count(PlanUsageEvent.id),
            func.coalesce(func.sum(PlanUsageEvent.credits), 0),
        )
        .where(*_allowance_filters(user_id, plan, period))
        .group_by(PlanUsageEvent.kind)
    ).all()

    by_kind: dict[str, tuple[int, int]] = {
        str(kind): (int(count or 0), int(credits or 0))
        for kind, count, credits in rows
    }
    used_credits = max(0, sum(credits for _count, credits in by_kind.values()))
    used_items = listed_items_used(db, user_id, period)

    return {
        "plan": {
            "id": plan.id,
            "name": plan.name,
            "tagline": plan.tagline,
            "monthly_price_cents": plan.monthly_price_cents,
            "annual_price_cents": plan.annual_price_cents,
            "monthly_credits": plan.monthly_credits,
            "credits_one_time": plan.credits_one_time,
            "monthly_listed_items": plan.monthly_listed_items,
            "features": plan.features.to_dict(),
            "billing_interval": billing_interval,
            "unlimited": plan.monthly_credits is None and plan.monthly_listed_items is None,
        },
        "period": period,
        "resets_at": next_reset_iso(instant),
        "limits_enforced": limits_enforced(),
        "credits": {
            "used": used_credits,
            "limit": plan.monthly_credits,
            "remaining": None if plan.monthly_credits is None else max(0, plan.monthly_credits - used_credits),
            "one_time": plan.credits_one_time,
            "breakdown": {
                KIND_AI_LISTING: {
                    "count": by_kind.get(KIND_AI_LISTING, (0, 0))[0],
                    "credits": by_kind.get(KIND_AI_LISTING, (0, 0))[1],
                },
                KIND_AI_LISTING_REFUND: {
                    "count": by_kind.get(KIND_AI_LISTING_REFUND, (0, 0))[0],
                    "credits": by_kind.get(KIND_AI_LISTING_REFUND, (0, 0))[1],
                },
                KIND_PHOTO_CUTOUT: {
                    "count": by_kind.get(KIND_PHOTO_CUTOUT, (0, 0))[0],
                    "credits": by_kind.get(KIND_PHOTO_CUTOUT, (0, 0))[1],
                },
                KIND_PHOTO_STUDIO: {
                    "count": by_kind.get(KIND_PHOTO_STUDIO, (0, 0))[0],
                    "credits": by_kind.get(KIND_PHOTO_STUDIO, (0, 0))[1],
                },
                KIND_PHOTO_REFUND: {
                    "count": by_kind.get(KIND_PHOTO_REFUND, (0, 0))[0],
                    "credits": by_kind.get(KIND_PHOTO_REFUND, (0, 0))[1],
                },
                KIND_MEASUREMENT_READ: {
                    "count": by_kind.get(KIND_MEASUREMENT_READ, (0, 0))[0],
                    "credits": by_kind.get(KIND_MEASUREMENT_READ, (0, 0))[1],
                },
                KIND_MEASUREMENT_REFUND: {
                    "count": by_kind.get(KIND_MEASUREMENT_REFUND, (0, 0))[0],
                    "credits": by_kind.get(KIND_MEASUREMENT_REFUND, (0, 0))[1],
                },
                KIND_COMPS_REFRESH: {
                    "count": by_kind.get(KIND_COMPS_REFRESH, (0, 0))[0],
                    "credits": by_kind.get(KIND_COMPS_REFRESH, (0, 0))[1],
                },
                KIND_COMPS_REFUND: {
                    "count": by_kind.get(KIND_COMPS_REFUND, (0, 0))[0],
                    "credits": by_kind.get(KIND_COMPS_REFUND, (0, 0))[1],
                },
            },
        },
        "listed_items": {
            "used": used_items,
            "limit": plan.monthly_listed_items,
            "remaining": None if plan.monthly_listed_items is None else max(0, plan.monthly_listed_items - used_items),
        },
        "credit_weights": {
            KIND_AI_LISTING: AI_LISTING_CREDITS,
            KIND_PHOTO_CUTOUT: PHOTO_CUTOUT_CREDITS,
            KIND_PHOTO_STUDIO: PHOTO_STUDIO_CREDITS,
            KIND_MEASUREMENT_READ: MEASUREMENT_READ_CREDITS,
            KIND_COMPS_REFRESH: COMPS_REFRESH_CREDITS,
            "manual_listing": 0,
        },
        "plans": [item.to_public_dict() for item in PUBLIC_PLANS],
        "billing_terms": billing_terms(plan, billing_interval),
    }


def _normalize_target_user(user_id: str) -> str:
    try:
        normalized = str(UUID(user_id))
    except (ValueError, TypeError) as exc:
        raise ValueError("user_id must be a valid UUID") from exc
    if normalized == LOCAL_USER_ID:
        raise ValueError("Cannot assign a subscription plan to the local desktop owner")
    return normalized


def _validate_assignment(plan_id: str, billing_interval: str) -> tuple[str, str]:
    pid = plan_id.strip().lower()
    if pid not in PLANS_BY_ID:
        allowed = ", ".join(PLANS_BY_ID)
        raise ValueError(f"Unknown plan_id '{plan_id}'. Choose one of: {allowed}")
    interval = billing_interval.strip().lower()
    if interval not in BILLING_INTERVALS:
        raise ValueError("billing_interval must be 'monthly' or 'annual'")
    return pid, interval


def _iso_or_none(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _seller_plan_payload(
    *,
    user_id: str,
    plan_id: str,
    billing_interval: str,
    assigned_by: Any,
    note: Any,
    created_at: datetime | None,
    updated_at: datetime | None,
) -> dict[str, Any]:
    return {
        "user_id": user_id,
        "plan_id": plan_id,
        "billing_interval": billing_interval,
        "assigned_by": assigned_by,
        "note": note,
        "created_at": _iso_or_none(created_at),
        "updated_at": _iso_or_none(updated_at),
    }


def _seller_plan_list_entry(
    *,
    user_id: str,
    raw_plan_id: Any,
    billing_interval: str,
    assigned_by: Any,
    note: Any,
    created_at: datetime | None,
    updated_at: datetime | None,
    credits_used_value: int,
    listed_items_used_value: int,
) -> dict[str, Any]:
    pid = str(raw_plan_id) if raw_plan_id in PLANS_BY_ID else "free"
    plan_def = PLANS_BY_ID[pid]
    return {
        **_seller_plan_payload(
            user_id=user_id,
            plan_id=pid,
            billing_interval=billing_interval,
            assigned_by=assigned_by,
            note=note,
            created_at=created_at,
            updated_at=updated_at,
        ),
        "plan_name": plan_def.name,
        "credits_used": max(0, credits_used_value),
        "monthly_credits": plan_def.monthly_credits,
        "credits_one_time": plan_def.credits_one_time,
        "listed_items_used": listed_items_used_value,
        "monthly_listed_items": plan_def.monthly_listed_items,
    }


def _seller_plan_list_response(target_period: str, sellers: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "period": target_period,
        "limits_enforced": limits_enforced(),
        "unlimited_emails": sorted(unlimited_emails()),
        "sellers": sellers,
        "plans": [item.to_public_dict() for item in PUBLIC_PLANS],
    }


def set_seller_plan(
    user_id: str,
    plan_id: str,
    *,
    billing_interval: str = "monthly",
    assigned_by: str = "operator",
    note: str | None = None,
    db: Session | None = None,
) -> dict[str, Any]:
    """Assign or update a seller's subscription tier (operator-only)."""
    owner = _normalize_target_user(user_id)
    pid, interval = _validate_assignment(plan_id, billing_interval)
    clean_note = note.strip()[:256] if isinstance(note, str) and note.strip() else None

    if db is not None:
        now = datetime.now(UTC)
        row = db.scalar(select(SellerPlan).where(SellerPlan.user_id == owner))
        if row is None:
            row = SellerPlan(
                user_id=owner, plan_id=pid, billing_interval=interval,
                assigned_by=assigned_by, note=clean_note, created_at=now, updated_at=now,
            )
            db.add(row)
        else:
            row.plan_id = pid
            row.billing_interval = interval
            row.assigned_by = assigned_by
            row.note = clean_note
            row.updated_at = now
        db.commit()
        return _seller_plan_payload(
            user_id=owner, plan_id=row.plan_id, billing_interval=row.billing_interval,
            assigned_by=row.assigned_by, note=row.note, created_at=row.created_at, updated_at=row.updated_at,
        )

    from anteroom import database

    if database.engine.dialect.name == "postgresql":
        with database.engine.begin() as conn:
            result = conn.execute(
                text(
                    "SELECT user_id, plan_id, billing_interval, assigned_by, note, created_at, updated_at "
                    "FROM anteroom_private.set_seller_plan(:uid, :pid, :interval, :assigned_by, :note)"
                ),
                {"uid": owner, "pid": pid, "interval": interval, "assigned_by": assigned_by, "note": clean_note},
            ).mappings().one()
        return _seller_plan_payload(
            user_id=str(result["user_id"]), plan_id=str(result["plan_id"]),
            billing_interval=str(result["billing_interval"]), assigned_by=result["assigned_by"],
            note=result["note"], created_at=result["created_at"], updated_at=result["updated_at"],
        )

    with database.SessionLocal() as session:
        return set_seller_plan(
            owner, pid, billing_interval=interval, assigned_by=assigned_by, note=clean_note, db=session,
        )


def list_seller_plans(
    *,
    period: str | None = None,
    db: Session | None = None,
) -> dict[str, Any]:
    """List assigned plans and usage against each seller's current allowance."""
    target_period = period or current_period()

    if db is not None:
        plans = {row.user_id: row for row in db.scalars(select(SellerPlan)).all()}
        credit_rows = db.execute(
            select(PlanUsageEvent.user_id, PlanUsageEvent.starter_credit, func.sum(PlanUsageEvent.credits))
            .where(
                PlanUsageEvent.kind != KIND_LISTED_ITEM,
                or_(PlanUsageEvent.starter_credit.is_(True), PlanUsageEvent.period == target_period),
            )
            .group_by(PlanUsageEvent.user_id, PlanUsageEvent.starter_credit)
        ).all()
        item_rows = db.execute(
            select(PlanUsageEvent.user_id, func.count(func.distinct(PlanUsageEvent.conversation_id)))
            .where(
                PlanUsageEvent.period == target_period,
                PlanUsageEvent.kind == KIND_LISTED_ITEM,
                PlanUsageEvent.conversation_id.is_not(None),
            )
            .group_by(PlanUsageEvent.user_id)
        ).all()
        credits_by_allowance = {(str(uid), starter): max(0, int(total or 0)) for uid, starter, total in credit_rows}
        items_by_user = {str(uid): int(total or 0) for uid, total in item_rows}
        owners = sorted(set(plans) | {uid for uid, _ in credits_by_allowance} | set(items_by_user))
        sellers = []
        for uid in owners:
            row = plans.get(uid)
            pid = row.plan_id if row is not None and row.plan_id in PLANS_BY_ID else "free"
            plan_def = PLANS_BY_ID[pid]
            sellers.append(_seller_plan_list_entry(
                user_id=uid,
                raw_plan_id=pid,
                billing_interval=row.billing_interval if row is not None else "monthly",
                assigned_by=row.assigned_by if row is not None else None,
                note=row.note if row is not None else None,
                created_at=row.created_at if row is not None else None,
                updated_at=row.updated_at if row is not None else None,
                credits_used_value=credits_by_allowance.get((uid, plan_def.credits_one_time), 0),
                listed_items_used_value=items_by_user.get(uid, 0),
            ))
        return _seller_plan_list_response(target_period, sellers)

    from anteroom import database

    if database.engine.dialect.name == "postgresql":
        with database.engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT user_id, plan_id, billing_interval, assigned_by, note, "
                    "created_at, updated_at, credits_used, listed_items_used "
                    "FROM anteroom_private.list_seller_plans(:period)"
                ),
                {"period": target_period},
            ).mappings().all()
        sellers = [
            _seller_plan_list_entry(
                user_id=str(row["user_id"]),
                raw_plan_id=row["plan_id"],
                billing_interval=str(row["billing_interval"]),
                assigned_by=row["assigned_by"],
                note=row["note"],
                created_at=row["created_at"],
                updated_at=row["updated_at"],
                credits_used_value=int(row["credits_used"] or 0),
                listed_items_used_value=int(row["listed_items_used"] or 0),
            )
            for row in rows
        ]
        return _seller_plan_list_response(target_period, sellers)

    with database.SessionLocal() as session:
        return list_seller_plans(period=target_period, db=session)
