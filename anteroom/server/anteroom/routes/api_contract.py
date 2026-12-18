"""The listing API contract that the web app and the iPhone app share.

These models are the single source of truth for the core inventory and
editor endpoints. The hosted routes (``hosted_workspace.py``) and the desktop
routes (``conversations.py``, ``listings.py``) both declare them as
``response_model``, so a response that drifts from the contract fails instead
of reaching a client.

``scripts/api-contract.py`` exports the operations in ``CONTRACT_OPERATIONS``
from the hosted app to ``contracts/anteroom-api.json`` and generates the
TypeScript and Swift models from it. Change a model here, then run that
script; ``tests/test_api_contract.py`` fails while the generated files are
stale or the desktop routes disagree with the hosted ones.

A field with a default may be missing from a response: clients read it as
optional (TypeScript) or fall back to the default (Swift).
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from anteroom.services.photo_edits import PhotoEdits
from anteroom.services.photoroom import MAX_BATCH, StudioOptions
from anteroom.services.push_preferences import SellerPushPreferences
from anteroom.services.seller_email_preferences import EmailAlertKind, SellerEmailPreferences

# (method, path) of every operation in the shared contract, in the hosted
# app's path spelling. The desktop app serves the same ones (except
# ``/api/runtime``, which only the hosted app has) with the same models.
CONTRACT_OPERATIONS: tuple[tuple[str, str], ...] = (
    ("get", "/api/runtime"),
    ("get", "/api/cloud-sessions"),
    ("post", "/api/cloud-sessions/{marketplace}/verify"),
    ("delete", "/api/cloud-sessions/{marketplace}"),
    ("post", "/api/size-tags/read"),
    ("get", "/api/analytics/offers"),
    ("get", "/api/analytics/offers/log"),
    ("get", "/api/business-expenses"),
    ("get", "/api/business-expenses/label-costs"),
    ("post", "/api/business-expenses"),
    ("put", "/api/business-expenses/{expense_id}"),
    ("delete", "/api/business-expenses/{expense_id}"),
    ("post", "/api/business-expenses/mileage"),
    ("post", "/api/business-expenses/import"),
    ("post", "/api/business-expenses/import/preview"),
    ("get", "/api/business-expenses/profit-and-loss"),
    ("get", "/api/business-expenses/plaid/status"),
    ("post", "/api/business-expenses/plaid/link-token"),
    ("post", "/api/business-expenses/plaid/exchange"),
    ("post", "/api/business-expenses/plaid/connections/{connection_id}/sync"),
    ("delete", "/api/business-expenses/plaid/connections/{connection_id}"),
    ("get", "/api/conversations"),
    ("post", "/api/conversations"),
    ("get", "/api/conversations/{identity}"),
    ("patch", "/api/conversations/{identity}"),
    ("delete", "/api/conversations/{identity}"),
    ("put", "/api/conversations/{identity}/favorite"),
    ("put", "/api/conversations/edit-flags"),
    ("get", "/api/conversations/{identity}/listing"),
    ("put", "/api/conversations/{identity}/listing"),
    ("post", "/api/conversations/{conv_id}/native-marketplaces/{marketplace}/list"),
    ("post", "/api/conversations/{conv_id}/native-marketplaces/{marketplace}/update"),
    ("post", "/api/conversations/{conv_id}/native-marketplaces/{marketplace}/form/refresh"),
    ("get", "/api/conversations/{identity}/photos"),
    ("get", "/api/conversations/{identity}/photos/{photo_id}/bytes"),
    ("get", "/api/photos/{photo_id}"),
    ("get", "/api/photos/{photo_id}/thumb"),
    ("get", "/api/listing-sheet"),
    ("post", "/api/conversations/{conv_id}/photos/studio"),
    ("get", "/api/assistant/name"),
    ("put", "/api/assistant/name"),
    ("get", "/api/home"),
    ("post", "/api/home/goals"),
    ("patch", "/api/home/goals/{goal_id}"),
    ("delete", "/api/home/goals/{goal_id}"),
    ("get", "/api/conversations/{conv_id}/schedule"),
    ("put", "/api/conversations/{conv_id}/schedule/ready"),
    ("put", "/api/conversations/{conv_id}/schedule/hold"),
    ("post", "/api/conversations/{conv_id}/schedule"),
    ("delete", "/api/conversations/{conv_id}/schedule"),
    ("get", "/api/home/attention"),
    ("post", "/api/home/attention/dismiss"),
    ("post", "/api/home/attention/resolve"),
    ("post", "/api/home/attention/restore"),
    ("put", "/api/home/attention/preferences"),
    ("get", "/api/settings/formulas"),
    ("put", "/api/settings/formulas"),
    ("get", "/api/settings/email-alerts"),
    ("put", "/api/settings/email-alerts"),
    ("post", "/api/settings/email-alerts/preview"),
    ("post", "/api/settings/email-alerts/test"),
    ("get", "/api/settings/push-notifications"),
    ("put", "/api/settings/push-notifications"),
    ("post", "/api/settings/push-notifications/devices"),
    ("delete", "/api/settings/push-notifications/devices"),
    ("post", "/api/settings/push-notifications/test"),
    ("get", "/api/settings/subscription"),
    ("get", "/api/buyer-inbox"),
    ("post", "/api/buyer-inbox/sync"),
    ("get", "/api/buyer-inbox/threads/{thread_id}"),
    ("post", "/api/buyer-inbox/threads/{thread_id}/read"),
    ("post", "/api/buyer-inbox/threads/{thread_id}/reply"),
    ("post", "/api/buyer-inbox/threads/{thread_id}/offers/{message_id}/action"),
    ("post", "/api/buyer-inbox/threads/{thread_id}/draft"),
    ("get", "/api/buyer-inbox/offer-rules"),
    ("put", "/api/buyer-inbox/offer-rules/{marketplace}"),
    ("get", "/api/buyer-inbox/offer-approvals"),
    ("post", "/api/buyer-inbox/offer-approvals/{approval_id}/execute"),
    ("post", "/api/buyer-inbox/offer-approvals/{approval_id}/dismiss"),
)
HOSTED_ONLY_OPERATIONS = {
    ("get", "/api/runtime"),
    ("get", "/api/cloud-sessions"),
    ("post", "/api/cloud-sessions/{marketplace}/verify"),
    ("delete", "/api/cloud-sessions/{marketplace}"),
    ("get", "/api/settings/email-alerts"),
    ("put", "/api/settings/email-alerts"),
    ("post", "/api/settings/email-alerts/preview"),
    ("post", "/api/settings/email-alerts/test"),
    ("get", "/api/settings/push-notifications"),
    ("put", "/api/settings/push-notifications"),
    ("post", "/api/settings/push-notifications/devices"),
    ("delete", "/api/settings/push-notifications/devices"),
    ("post", "/api/settings/push-notifications/test"),
    ("get", "/api/settings/subscription"),
    ("get", "/api/conversations/{identity}/photos/{photo_id}/bytes"),
    ("get", "/api/photos/{photo_id}"),
    ("get", "/api/photos/{photo_id}/thumb"),
}


class ContractModel(BaseModel):
    # A docstring under a field becomes its description, and a doc comment in both clients.
    model_config = ConfigDict(use_attribute_docstrings=True)


class SellerEmailSettings(ContractModel):
    preferences: SellerEmailPreferences
    recipient: str | None
    sending_available: bool


class SellerEmailPreviewInput(ContractModel):
    preferences: SellerEmailPreferences
    example: EmailAlertKind = "item_sold"


class SellerEmailPreview(ContractModel):
    subject: str
    text: str
    html: str | None


class SellerEmailTestResult(ContractModel):
    accepted: bool


class SellerPushSettings(ContractModel):
    preferences: SellerPushPreferences
    device_count: int
    sending_available: bool


class SellerPushDeviceInput(ContractModel):
    token: str = Field(min_length=16, max_length=256)
    platform: Literal["ios"] = "ios"


class SellerPushDeviceResult(ContractModel):
    registered: bool
    device_count: int
    removed: bool = False


class SellerPushTestResult(ContractModel):
    accepted: bool
    devices: int


class SubscriptionPlanFeatures(ContractModel):
    """Plan features included with a hosted subscription."""

    core_sync: bool
    """Auto-delist and quantity sync after a sale."""
    growth_automations: bool
    """Marketplace sharing, offers, auto-relist and scheduled automations."""
    plaid_expenses: bool
    """Plaid bank and card expense sync."""
    mcp_access: bool
    """MCP agent access."""


class SubscriptionPlanOption(ContractModel):
    """One public plan in the plan catalog, with its price and included usage."""

    id: str
    name: str
    tagline: str
    monthly_price_cents: int
    """Monthly price in US cents. 0 for the Free plan."""
    annual_price_cents: int
    """Annual price in US cents, billed once a year."""
    monthly_credits: int | None
    """Smart Credits allowed per month, or one-time starter credits. None is unlimited."""
    credits_one_time: bool
    """True when the allowance is a one-time starter balance that does not reset."""
    monthly_listed_items: int | None
    """Distinct items that can be listed each month. None is unlimited."""
    features: SubscriptionPlanFeatures
    recommended: bool
    """Marked Popular in the plan catalog."""


class SubscriptionCurrentPlan(ContractModel):
    """The seller's current plan, billing interval and unlimited flag."""

    id: str
    name: str
    tagline: str
    monthly_price_cents: int
    annual_price_cents: int
    monthly_credits: int | None
    credits_one_time: bool
    monthly_listed_items: int | None
    features: SubscriptionPlanFeatures
    billing_interval: Literal["monthly", "annual"]
    unlimited: bool
    """True for internal unmetered accounts; no price, credits or item cap applies."""


class SubscriptionCreditBreakdownEntry(ContractModel):
    """Count and net Smart Credits for one kind of AI or photo call."""

    count: int
    credits: int
    """Positive for usage; negative for automatic refunds."""


class SubscriptionCreditBreakdown(ContractModel):
    """This period's uses and automatic refunds, by kind."""

    ai_listing: SubscriptionCreditBreakdownEntry
    ai_listing_refund: SubscriptionCreditBreakdownEntry
    photo_cutout: SubscriptionCreditBreakdownEntry
    photo_studio: SubscriptionCreditBreakdownEntry
    photo_refund: SubscriptionCreditBreakdownEntry
    measurement_read: SubscriptionCreditBreakdownEntry
    measurement_refund: SubscriptionCreditBreakdownEntry
    comps_refresh: SubscriptionCreditBreakdownEntry
    comps_refund: SubscriptionCreditBreakdownEntry


class SubscriptionCredits(ContractModel):
    """Smart Credit balance and usage for the current allowance."""

    used: int
    limit: int | None
    """Allowance total. None is unlimited."""
    remaining: int | None
    """Clamped at 0. None is unlimited."""
    one_time: bool
    """True for the Free plan's one-time starter balance."""
    breakdown: SubscriptionCreditBreakdown


class SubscriptionListedItems(ContractModel):
    """Distinct items listed this UTC month against the plan's monthly limit."""

    used: int
    limit: int | None
    """Monthly limit. None is unlimited."""
    remaining: int | None
    """Clamped at 0. None is unlimited."""


class SubscriptionCreditWeights(ContractModel):
    """Smart Credits charged per AI or photo action."""

    ai_listing: int
    photo_cutout: int
    photo_studio: int
    measurement_read: int
    comps_refresh: int
    manual_listing: int
    """Manual and bulk cross-listing never use Smart Credits."""


class SubscriptionBillingTerms(ContractModel):
    """Plain-language plan terms shown before any checkout or payment exists.

    Billing is off while ``billing_enabled`` is false: no payment method is on
    file, no payment is taken, and ``next_renewal_at`` is None. Update this
    model and the service copy in the same release that enables checkout or
    plan limits (see docs/billing-terms.md).
    """

    billing_enabled: bool
    price_summary: str
    """The current plan's price, written for the seller."""
    trial_days: int
    """Free-trial length. 0 means there is no free trial."""
    trial_summary: str
    next_renewal_at: str | None
    """When the next plan charge is due, in UTC. None when no renewal is scheduled."""
    renewal_summary: str
    refund_summary: str
    cancellation_summary: str
    cancellation_self_serve: bool
    """True when the plan screen can cancel directly; false when support handles it."""
    cancellation_support_email: str


class SubscriptionSummary(ContractModel):
    """Current seller's plan, usage, plan catalog and billing terms (Settings → Plan)."""

    plan: SubscriptionCurrentPlan
    period: str
    """Usage period key, YYYY-MM in UTC."""
    resets_at: str
    """When the monthly Smart Credit allowance resets, in UTC."""
    limits_enforced: bool
    """Caps are off by default (PLAN_LIMITS_ENFORCED = False)."""
    credits: SubscriptionCredits
    listed_items: SubscriptionListedItems
    credit_weights: SubscriptionCreditWeights
    plans: list[SubscriptionPlanOption]
    billing_terms: SubscriptionBillingTerms | None = None
    """Terms that must be shown before any payment. None only from an older server."""


class MarketplaceCloudStatus(ContractModel):
    marketplace: str
    state: str
    mode: str
    cloud_connected: bool
    label: str | None = None
    expires_at: int | None = None
    expiring: bool
    connected_at: str | None = None
    last_used_at: str | None = None
    last_error: str | None = None


class MarketplaceCloudSessions(ContractModel):
    enabled: list[str]
    sessions: dict[str, MarketplaceCloudStatus]


class MarketplaceCloudResult(ContractModel):
    ok: bool
    session: MarketplaceCloudStatus | None = None
    error: str | None = None


class ErrorDetail(ContractModel):
    """What a refused request answers: one sentence for the seller."""

    detail: str


class SignedPhotoUrlResponse(ContractModel):
    """Reused Supabase Smart CDN signed URL negotiated by hosted photo routes."""

    url: str
    expires_in: int


# The error answers a contract operation may give, by status code: what
# either server answers, so a client handles both.
Responses = dict[int | str, dict[str, Any]]
SIGNED_PHOTO_RESPONSES: Responses = {
    200: {
        "model": SignedPhotoUrlResponse,
        "description": "JPEG photo bytes, or a reused Supabase Smart CDN signed URL when negotiated via Accept.",
        "content": {
            "image/jpeg": {"schema": {"type": "string", "format": "binary"}},
            "application/vnd.anteroom.signed-url+json": {
                "schema": {"$ref": "#/components/schemas/SignedPhotoUrlResponse"},
            },
        },
    },
    404: {"model": ErrorDetail, "description": "The photo does not exist for this seller."},
}
NOT_FOUND: Responses = {404: {"model": ErrorDetail, "description": "The listing does not exist for this seller."}}
GOAL_NOT_FOUND: Responses = {404: {"model": ErrorDetail, "description": "The goal does not exist for this seller."}}
SCHEDULE_REFUSED: Responses = {
    400: {"model": ErrorDetail, "description": "The schedule was refused, such as a past time, no confirmation or a draft that isn't ready."},
    404: {"model": ErrorDetail, "description": "The draft does not exist for this seller."},
    409: {"model": ErrorDetail, "description": "The draft is publishing now, or it is on hold."},
}
CONFLICT: Responses = {409: {"model": ErrorDetail, "description": "The listing changed elsewhere or is busy."}}
REFUSED: Responses = {400: {"model": ErrorDetail, "description": "The change was refused, such as an empty title or a busy listing."}}
FORM_REFRESH_ERRORS: Responses = {
    404: {"model": ErrorDetail, "description": "The listing or its revision does not exist for this seller."},
    409: {"model": ErrorDetail, "description": "The listing changed while fields loaded. Reload its fields again."},
    502: {"model": ErrorDetail, "description": "The marketplace fields could not be loaded. The saved listing is unchanged."},
}


class SizeTagReadResult(ContractModel):
    """Clothing size from unsaved tag photos, never the shipping package size."""

    photos_read: int
    status: Literal["accepted", "not_found", "unreadable", "conflict"]
    size: str | None
    """Set only when two independent reads agree; otherwise check the tag. "0" is a size."""
    sizes: list[str]
    """Every distinct size the reads saw, for reviewing a conflict."""


SIZE_TAG_READ_ERRORS: Responses = {
    status: {"model": ErrorDetail, "description": description}
    for status, description in (
        (400, "Too many photos or a photo exceeds the size limit."),
        (500, "The size reading failed; the detail explains what failed."),
        (502, "The photo provider failed or stalled."),
        (503, "No photo model is connected."),
    )
}


WorkspaceFeature = Literal[
    "inventory", "listing_fields", "photos", "preferences", "generation", "assistant",
    "marketplace_actions", "marketplace_sessions", "photo_edits", "photo_background", "chat_attachments",
    "bulk_actions", "bulk_edit", "bulk_copy", "bulk_delete", "bulk_regenerate", "bulk_markdowns",
    "catalog_categories", "ebay_offers", "account_deletion", "managed_ai", "managed_photoroom", "photo_studio",
    "listing_videos",
]


class WorkspaceRuntime(ContractModel):
    """What this hosted server offers the signed-in seller."""

    mode: Literal["hosted"]
    features: list[WorkspaceFeature]
    views: list[str]
    marketplace_forms: list[str]
    """Marketplaces whose native form the editor can show."""
    action_marketplaces: list[str]
    """Marketplaces this server can list on, update and delist from."""


class DirectRecord(ContractModel):
    """Anteroom's own listing of the item on one marketplace."""

    state: str
    """A marketplace_listings state: not_saved, draft, saving, publishing, updating, unknown,
    published or pending_review."""
    listing_url: str | None = None
    failed: bool = False
    """The last List, Update or Save draft failed."""
    fields: int = 0
    """Fields the marketplace rejected and the seller has not edited since."""
    price: float | None = None
    """The live listing's price on this marketplace, when Anteroom knows it."""
    quantity: int | None = None
    """The live listing's quantity on this marketplace, when Anteroom knows it."""
    listed_at: str | None = None
    """When Anteroom's last confirmed List put this listing up."""
    inactive: bool = False
    """Still on the marketplace but not for sale (deactivated, expired, Not For Sale), from
    Anteroom's latest verified read of that listing. Neither sold nor deleted."""


class PriceDrift(ContractModel):
    """A marketplace price that is not what the seller's pricing rules give."""

    marketplace: str
    expected: float
    """The price the pricing rules give this marketplace."""
    price: float
    """The price the marketplace has now."""
    source: Literal["override", "live"]
    """``override``: a price typed on that marketplace's form. ``live``: the live listing's known price."""


class PriceFloorHit(ContractModel):
    """A live marketplace where Auto-Relist has stepped the listing down to its configured price floor."""

    marketplace: str
    floor: float
    """The Auto-Relist rule's effective price floor for this marketplace."""
    price: float
    """The live listing's current price at or below the floor."""
    original_price: float | None = None
    """Highest price observed before Auto-Relist stepped this cycle down."""
    hit_at: str | None = None
    """When Auto-Relist last confirmed the listing at or below the floor, in UTC."""


class ConversationSummary(ContractModel):
    """One inventory row. The sidebar polls the whole inventory, so the seller's
    notes stay out: they are most of the payload and only the open listing reads them."""

    id: str
    title: str | None
    status: str
    scheduled_publish_at: str | None = None
    """When a pending publish is scheduled, in UTC."""
    draft_hold_reason: str | None = None
    """Why the seller parked this draft (e.g. "Needs model photo"); null when it isn't on hold."""
    stock_location_id: str | None = None
    """Where the item is stocked, which decides its ship-from."""
    settled_at: str | None = None
    unsettled_at: str | None = None
    created_at: str
    updated_at: str
    cover_photo_url: str | None = None
    vendoo_status: str | None = None
    """The item's status label in its imported history."""
    vendoo_cover_url: str | None = None
    """The imported image, a thumbnail fallback."""
    sku: str | None = None
    price: float | None = None
    vendoo_labels: list[str] = []
    """The labels the item wears."""
    vendoo_marketplaces: list[str] = []
    """Marketplaces the item was imported as live on."""
    direct_marketplaces: list[str] = []
    """Marketplaces Anteroom published directly."""
    direct_records: dict[str, DirectRecord] = {}
    """Every direct listing record by marketplace, for the inventory table."""
    sold_marketplaces: list[str] = []
    """Marketplaces a sold item sold on, from Anteroom's sales and Mark as sold. Their listing records may still read live."""
    removed_marketplaces: list[str] = []
    """Marketplaces Anteroom delisted directly, though imported history says listed."""
    inactive_marketplaces: list[str] = []
    """Marketplaces where the listing is still up but not for sale. Not a sale and not a delist."""
    price_drift: list[PriceDrift] = []
    """Marketplace prices that differ from the seller's pricing rules; empty while the rules are off."""
    price_floor_hits: list[PriceFloorHit] = []
    """Live marketplaces where Auto-Relist has reached the rule's configured price floor."""
    units_sold: int = 0
    """Units sold on Anteroom's sales ledger. An Active row with some sold reads "1 of 3 sold"."""
    quantity: int | None = None
    """The most units the item was offered with."""
    sold_at: str | None = None
    """When Anteroom's sales ledger last saw a unit of this item sell."""
    vendoo_listing_urls: dict[str, str] = {}
    """Each marketplace listing's own page, where the imported history recorded one."""
    vendoo_created_at: str | None = None
    """Imported time tracking: when the item was created."""
    vendoo_modified_at: str | None = None
    """Imported time tracking: when the item was last modified."""
    vendoo_listed_at: str | None = None
    """Imported time tracking: when the item last went live."""
    vendoo_listed_dates: dict[str, str] = {}
    """Imported listing date by marketplace."""
    vendoo_sold_dates: dict[str, str] = {}
    """Imported sale date by marketplace."""
    oldest_listed_at: str | None = None
    """When the item's longest-standing live listing went up, counting Anteroom's own listings:
    what "listed N days ago", the staleness filter and sort read."""
    unsent_edits: bool = False
    """Edited here since the item's live direct listings were written: Update is the step that is owed."""
    etsy_eligible: bool = True
    """False for modern resale: Etsy removes those."""
    missing_sale_data: list[str] = []
    """Sale details the sales ledger still needs from the seller."""
    favorite: bool = False
    """Starred by the seller. Starring is not an edit and leaves ``updated_at`` as it was."""
    edit_flag_reason: str | None = None
    """Null means unflagged. An empty string is a flag with no reason."""
    bundle_id: str | None = None
    """Bundle conversation ID when this item is linked as a component of a bundle."""
    bundle_title: str | None = None
    """Title of the bundle containing this component item."""
    is_bundle: bool = False
    """True when this listing is a bundle linked to multiple component items."""
    bundle_component_count: int = 0
    """Number of linked component items when ``is_bundle`` is True."""


class Conversation(ConversationSummary):
    """One listing with the seller's notes."""

    notes: str | None


class ConversationInput(ContractModel):
    """A new listing, or the fields of one to change. A field left out stays as it is;
    a null ``stock_location_id`` leaves the item with no stock location."""

    model_config = ConfigDict(extra="forbid", strict=True)

    title: str | None = Field(None, max_length=200)
    notes: str | None = Field(None, max_length=50000)
    note_changes: dict | None = None
    """Item Details' changed keys, merged into the notes as they are now, so keys
    the server wrote since the notes were read survive. Measurements merge per field."""
    # Transition window through 2027-01-07 for installed iOS builds still sending box_id; ignored by server.
    box_id: str | None = Field(None, max_length=100)
    stock_location_id: str | None = Field(None, max_length=100)


class FavoriteInput(ContractModel):
    """Star or unstar one item."""

    model_config = ConfigDict(extra="forbid", strict=True)

    favorite: bool


class FavoriteResult(ContractModel):
    id: str
    favorite: bool


class EditFlagsInput(ContractModel):
    """Flag selected items for edit, optionally setting their reason."""

    model_config = ConfigDict(extra="forbid", strict=True)

    ids: list[str] = Field(min_length=1)
    flagged: bool
    reason: str | None = Field(None, max_length=500, pattern=r"^[^\x00]*$")


class EditFlagResult(ContractModel):
    id: str
    edit_flag_reason: str | None


class DeleteConversationResult(ContractModel):
    ok: bool
    deleted_jobs: int
    deleted_photos: int


class ListingPhoto(ContractModel):
    """One photo of a listing. ``url`` carries a content version (``v=``) that
    changes when an edit renders a new file."""

    id: str
    conversation_id: str
    original_filename: str
    mime_type: str
    size_bytes: int
    display_order: int
    width: int | None
    height: int | None
    created_at: str
    url: str
    edits: PhotoEdits | None = None
    """The edits served in place of the kept original; null when unedited."""
    marketplace: str | None = None
    """Set for a photo added on one marketplace's form; only that marketplace can send it."""


class PhotoStudioReview(ContractModel):
    photo_versions: dict[str, str] = Field(min_length=1, max_length=MAX_BATCH)
    """The v query parameter the seller reviewed, keyed by photo ID. Empty for an unversioned photo."""
    scheduled_confirmed_at: str | None = None
    """The confirmation timestamp of the schedule the seller reviewed, if any."""


class PhotoStudioRequest(ContractModel):
    """AI Studio (Photoroom) on one or more of a listing's photos, all with the same options."""

    model_config = ConfigDict(use_attribute_docstrings=True, extra="forbid")

    photo_ids: list[str] = Field(min_length=1, max_length=MAX_BATCH)
    options: StudioOptions
    review: PhotoStudioReview | None = None
    """When present, apply to shared draft photos and enforce the reviewed versions."""


class PhotoStudioFailure(ContractModel):
    photo_id: str
    detail: str
    """Why this photo was not changed, for the seller; the others still saved."""
    needs_review: bool = False
    """The photo or draft changed. Refresh the review before trying again."""


class PhotoStudioResult(ContractModel):
    photos: list[ListingPhoto]
    """The photos AI Studio changed, each with its new ``url`` and ``edits.studio``."""
    errors: list[PhotoStudioFailure]
    provider_blocked: bool = False
    """The key or plan refused the edit. Pause the remaining bulk work."""


PHOTO_STUDIO_ERRORS: Responses = {
    status: {"model": ErrorDetail, "description": description}
    for status, description in (
        (404, "The listing does not exist for this seller."),
        (502, "Photoroom failed or could not be reached."),
        (504, "Photoroom did not answer in time."),
    )
}


class ListingDocument(ContractModel):
    """The listing's current revision, its revision pointer and its validation."""

    conversation_id: str
    current_revision_id: str | None
    """The revision a save must name as ``expected_revision_id``; null before the first save."""
    listing: dict
    revision_count: int
    can_send: bool
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    etsy_eligible: bool = True
    """False for modern resale, which Send leaves off Etsy."""


class ListingSave(ContractModel):
    """A seller's edit, saved only if the listing is still at ``expected_revision_id``."""

    model_config = ConfigDict(extra="forbid", strict=True)

    listing: dict
    expected_revision_id: str = Field(max_length=100)
    """Empty only when the editor has not yet saved a first revision."""


class ListingValidation(ContractModel):
    valid: bool
    errors: list[dict[str, str]]
    warnings: list[dict[str, str]]
    info: list[dict[str, str]]
    can_send: bool


class ListingSaveResult(ContractModel):
    ok: bool
    revision_id: str
    """The new current revision: the next save's ``expected_revision_id``."""
    listing: dict
    etsy_eligible: bool
    validation: ListingValidation


class FormRefreshInput(ContractModel):
    """Reload one marketplace's saved form at the listing's current revision."""

    model_config = ConfigDict(extra="forbid")

    revision_id: str = Field(min_length=1, max_length=100)
    """The saved revision whose marketplace fields to reload."""


class FormRefreshResult(ContractModel):
    """The saved listing revision that now holds the reloaded marketplace fields."""

    revision_id: str
    """The revision to use for List and the next save; unchanged when the fields already matched."""


class OfferAnalyticsMarketplace(ContractModel):
    marketplace: str
    confirmed_recipients: int | None
    confirmed_sends: int
    accepted_requests: int
    completed_jobs: int
    unverified: int
    unknown: int
    failed: int
    pending: int


class OfferAnalyticsResponse(ContractModel):
    start: str
    end: str
    timezone: str
    confirmed_conversions: int | None
    marketplaces: list[OfferAnalyticsMarketplace]


class OfferLogEntry(ContractModel):
    id: str
    marketplace: str
    title: str | None
    listing_id: str
    sent_at: str
    status: str
    """sent, sending, unconfirmed (no reply; check the marketplace), checked or failed."""
    price_cents: int | None
    offer_price_cents: int | None
    recipients: int | None
    """Buyers the marketplace said it sent the offer to; null when it did not say."""
    confirmation: str | None
    like_count: int | None
    """Likes (Depop: eligible likers) read before sending; not a recipient count."""
    note: str | None


class OfferLogResponse(ContractModel):
    entries: list[OfferLogEntry]
    next_before: str | None
    """Pass as ``before`` for the next, older page; null on the last page."""


class PreferredName(ContractModel):
    name: str
    """What the seller asked Anteroom to call them; empty until they say. The Assistant home greets them by it."""


class PreferredNameInput(ContractModel):
    name: str = Field(max_length=160)
    """Trimmed and collapsed to single spaces, then at most 40 characters; empty clears it."""


class ListingSheetMissing(ContractModel):
    """One field this marketplace still needs on this listing."""

    field: str
    label: str
    message: str = ""
    rejected: bool = False


class ListingSheetCell(ContractModel):
    """One display cell in a marketplace inventory sheet."""

    value: str = ""
    """Human-readable label for display in the grid or scan list."""
    raw: str = ""
    """Stored scalar value or ID."""
    required: bool = False
    missing: bool = False
    rejected: bool = False
    error: str = ""
    editable: bool = True
    """False when editing requires the full listing editor."""


class ListingSheetRow(ContractModel):
    """One listing's cached cells and readiness for one marketplace."""

    revision_id: str | None = None
    ready: bool = False
    needs_load: bool = False
    """True when this marketplace's full category form is not cached yet."""
    cells: dict[str, ListingSheetCell] = Field(default_factory=dict)
    missing: list[ListingSheetMissing] = Field(default_factory=list)


class ListingSheetResponse(ContractModel):
    """Cached marketplace sheet cells and readiness for the inventory rows on screen."""

    marketplace: Literal["ebay", "poshmark", "mercari", "depop", "etsy"]
    listings: dict[str, ListingSheetRow] = Field(default_factory=dict)



AttentionKind = Literal[
    "still_listed", "expired_session", "sale_check_stale", "failed_job", "unsent_edits", "pending_approval",
    "relist_gap", "duplicate_listing", "return_review", "scheduled_waiting",
]


class AttentionTarget(ContractModel):
    """Where the item's action opens."""

    view: Literal["listings", "settings", "automations"]
    conversation_id: str | None = None
    settings_section: Literal["connections", "listings"] | None = None
    target_id: str | None = None


class AttentionItem(ContractModel):
    """One Needs Attention alert. Snoozing or resolving it only hides it in Anteroom."""

    key: str
    kind: AttentionKind
    priority: Literal["high", "medium", "low"]
    title: str
    detail: str
    action_label: str
    target: AttentionTarget
    occurred_at: str | None = None
    fingerprint: str = ""
    """The state the alert reports. Resolve keeps it hidden only while this stays the same."""
    dismissed_at: str | None = None
    """Set on a snoozed item."""
    expires_at: str | None = None
    """When a snoozed item shows again if it still applies."""
    reappears_in_days: int | None = None
    resolved_at: str | None = None
    """Set on a resolved item."""


class AttentionCounts(ContractModel):
    active: int
    dismissed: int
    resolved: int
    by_kind: dict[str, int] = Field(default_factory=dict)


class AttentionInbox(ContractModel):
    """Needs Attention: what shows, what is snoozed, and what is resolved."""

    needs_attention: list[AttentionItem]
    dismissed: list[AttentionItem]
    """Snoozed items, back after 7 days if they still apply."""
    resolved: list[AttentionItem]
    """Resolved items. A duplicate pair stays resolved; anything else shows again when its state changes."""
    hidden_kinds: list[AttentionKind] = Field(default_factory=list)
    """Alert categories the seller chose to hide from Today → Needs attention."""
    counts: AttentionCounts


class AttentionPreferencesInput(ContractModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)
    hidden_kinds: list[AttentionKind] = Field(default_factory=list)
    """Alert categories to hide from Today → Needs attention."""


class AttentionPreferencesResult(ContractModel):
    ok: bool
    hidden_kinds: list[AttentionKind]
    inbox: AttentionInbox


class AttentionSnoozeInput(ContractModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)
    item_key: str = Field(min_length=1, max_length=200)
    kind: str = Field(default="general", max_length=40)


class AttentionResolveInput(ContractModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)
    item_key: str = Field(min_length=1, max_length=200)
    kind: str = Field(default="general", max_length=40)
    fingerprint: str = Field(default="", max_length=64)
    """The item's fingerprint as shown; required for every kind but a duplicate pair."""


class AttentionRestoreInput(ContractModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)
    item_key: str = Field(min_length=1, max_length=200)


class AttentionSnooze(ContractModel):
    item_key: str
    dismissed_at: str
    expires_at: str
    reappears_in_days: int


class AttentionSnoozeResult(ContractModel):
    ok: bool
    dismissal: AttentionSnooze


class AttentionResolution(ContractModel):
    item_key: str
    kind: str
    resolved_at: str


class AttentionResolveResult(ContractModel):
    ok: bool
    resolution: AttentionResolution


class AttentionRestoreResult(ContractModel):
    ok: bool
    restored: bool
    item_key: str


GoalPeriod = Literal["weekly", "monthly", "quarterly", "yearly"]
GoalMetric = Literal["profit", "sales", "listings", "sell_through_rate"]


class HomeToday(ContractModel):
    """Today's activity, counted in the seller's time zone."""

    date: str
    timezone: str
    units_listed: int
    drafts_created: int
    units_sold: int
    revenue: float
    profit: float | None = None
    """Null until a sale today has its cost recorded."""
    profit_known: int
    """How many of today's sales have their cost recorded."""
    fees_known: int = 0
    """How many of today's sales with recorded cost also have fees recorded."""
    shipping_known: int = 0
    """How many of today's sales with recorded cost also have shipping cost recorded."""
    shares_sent: int
    offers_sent: int
    automation_actions: int


class GoalProgress(ContractModel):
    """One goal and how far the current window is toward it."""

    id: str
    period: GoalPeriod
    metric: GoalMetric
    label: str
    custom_label: str | None = None
    target: float
    current: float
    remaining: float
    progress_percent: float
    expected_percent: float
    """Where the seller would be by now at an even pace."""
    pace: Literal["achieved", "ahead", "on", "under"]
    window_start: str
    window_end: str
    days_elapsed: int
    days_total: int
    days_remaining: int
    unit: Literal["currency", "percent", "count"]
    note: str | None = None


class HomeSummary(AttentionInbox):
    """Today: the day's activity, goals and Needs Attention."""

    today: HomeToday
    goals: list[GoalProgress]


class GoalInput(ContractModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)
    period: GoalPeriod
    metric: GoalMetric
    target: float = Field(gt=0, le=100_000_000)
    label: str | None = Field(default=None, max_length=80)


class GoalUpdate(ContractModel):
    """Only the fields sent change; a label sent as null clears it."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)
    period: GoalPeriod | None = None
    metric: GoalMetric | None = None
    target: float | None = Field(default=None, gt=0, le=100_000_000)
    label: str | None = Field(default=None, max_length=80)


class GoalChangeResult(ContractModel):
    ok: bool
    goal_id: str | None = None
    home: HomeSummary | None = None
    """Today after the change; missing when it could not be rebuilt, so the client reloads."""


class DraftSchedule(ContractModel):
    """A draft's Ready to list switch and its scheduled publish (Scheduled Draft Publishing).

    The scheduler publishes only the revision the seller confirmed, only to the
    marketplaces named here; saving any edit unschedules it."""

    conversation_id: str | None = None
    title: str | None = None
    ready_to_list: bool
    scheduled_publish_at: str | None = None
    """When the publish is due, in UTC; null when nothing is scheduled."""
    scheduled_marketplaces: list[str] = []
    scheduled_revision_id: str | None = None
    scheduled_confirmed_at: str | None = None
    """When the seller confirmed the marketplaces and time."""
    scheduled_status: str | None = None
    scheduled_error: str | None = None
    """Why the last scheduled publish failed or was cancelled."""
    scheduled_mode: Literal["specific", "cadence"] | None = None
    """Whether the publish time is pinned ("specific") or managed by the daily cadence ("cadence")."""
    scheduled_queue_position: int | None = None
    """Order in the publishing cadence queue when scheduled_mode is "cadence"."""
    draft_hold_reason: str | None = None
    """Why the draft is on hold (e.g. "Needs model photo"). While set, it can't be marked Ready to list or scheduled."""


class DraftHoldInput(ContractModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)
    reason: str | None = Field(default=None, max_length=120)
    """A short reason to put the draft on hold; null or blank clears the hold. Holding unschedules the draft."""


class ReadyToListInput(ContractModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)
    ready_to_list: bool


class DraftScheduleInput(ContractModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)
    publish_at: str | None = Field(default=None, min_length=1)
    """A future time, ISO 8601 with its offset. Required when mode is "specific"; omitted for "cadence"."""
    marketplaces: list[str] = Field(min_length=1, max_length=7)
    """Named marketplaces only; never "all"."""
    confirm: StrictBool = False
    """True only after the seller confirmed these marketplaces and this schedule."""
    confirmed_ebay_ad_rate: str | None = None
    """The saved eBay promotion percentage the seller confirmed, without a percent sign."""
    mode: Literal["specific", "cadence"] = "specific"
    """Choose "specific" for a pinned date/time or "cadence" to fill the next open cadence slot."""
    timezone: str | None = Field(default=None, max_length=64)
    """Optional IANA timezone used to initialize default cadence settings when none are saved yet."""


class DescriptionFormulaBlock(ContractModel):
    """One section available in the description formula builder."""

    id: str
    label: str
    detail: str
    snippet: str
    default: bool
    enabled: bool


class ListingFormulas(ContractModel):
    """Seller's optional title and description formulas used for AI generation."""

    ok: bool = True
    title: str
    description: str
    title_enabled: bool = False
    """True when the seller opted into a custom title formula; false uses the general title formula."""
    description_enabled: bool = False
    """True when the seller opted into a custom description formula; false uses the general description formula."""
    default_title: str
    default_description: str
    default_blocks: list[str] = Field(default_factory=list)
    empty_description: str = ""
    custom_description: bool = False
    blocks: list[DescriptionFormulaBlock] = Field(default_factory=list)


class ListingFormulasUpdate(ContractModel):
    """Partial update for custom title/description formulas and their opt-in flags."""

    title: str | None = None
    description: str | None = None
    blocks: list[str] | None = None
    title_enabled: bool | None = None
    description_enabled: bool | None = None


class BuyerInboxOffer(ContractModel):
    listing_price_cents: int | None = None
    offer_amount_cents: int
    floor_cents: int | None = None
    cost_cents: int | None = None
    estimated_fees_cents: int
    estimated_net_cents: int
    estimated_profit_cents: int | None = None
    below_floor: bool = False
    currency: str = "USD"
    can_accept: bool = False
    can_decline: bool = False
    can_counter: bool = False
    counter_min_cents: int | None = None
    counter_max_cents: int | None = None
    action_note: str | None = None


class BuyerInboxMessage(ContractModel):
    id: str
    external_message_id: str
    direction: str
    kind: str
    body: str | None = None
    offer_amount_cents: int | None = None
    currency: str | None = None
    unread: bool = False
    created_at: str
    offer: BuyerInboxOffer | None = None


class BuyerInboxSource(ContractModel):
    marketplace: str
    state: str
    error_code: str | None = None
    last_success_at: str | None = None
    last_attempt_at: str | None = None


class BuyerInboxThreadSummary(ContractModel):
    id: str
    marketplace: str
    buyer: str | None = None
    conversation_id: str | None = None
    listing_id: str | None = None
    listing_title: str | None = None
    unread_count: int = 0
    last_activity_at: str | None = None
    latest_message: BuyerInboxMessage | None = None
    latest_offer: BuyerInboxOffer | None = None


class BuyerInboxList(ContractModel):
    sources: list[BuyerInboxSource]
    threads: list[BuyerInboxThreadSummary]
    unread_total: int


class BuyerInboxThreadInfo(ContractModel):
    id: str
    marketplace: str
    buyer: str | None = None
    conversation_id: str | None = None
    listing_id: str | None = None
    listing_title: str | None = None
    unread_count: int = 0
    last_activity_at: str | None = None


class BuyerInboxReply(ContractModel):
    id: str
    client_request_id: str
    body: str
    status: str
    error_class: str | None = None
    external_message_id: str | None = None
    created_at: str
    sent_at: str | None = None


class BuyerInboxListing(ContractModel):
    conversation_id: str | None = None
    listing_id: str | None = None
    title: str
    price_cents: int | None = None
    cost_cents: int | None = None
    floor_cents: int | None = None
    notes: str = ""


class BuyerInboxOfferAction(ContractModel):
    id: str
    thread_id: str
    message_id: str
    marketplace: str
    action: str
    offer_amount_cents: int
    counter_amount_cents: int | None = None
    floor_cents: int | None = None
    listing_price_cents: int | None = None
    currency: str | None = None
    client_request_id: str
    status: str
    error_class: str | None = None
    external_receipt_id: str | None = None
    created_at: str
    finished_at: str | None = None


class BuyerOfferRuleView(ContractModel):
    marketplace: str
    configured: bool = False
    enabled: bool = False
    floor_cents: int | None = None
    counter_band_min_cents: int | None = None
    counter_band_max_cents: int | None = None
    below_band_action: Literal["decline", "leave_unanswered"] = "decline"
    confirmed_at: str | None = None
    updated_at: str | None = None


class BuyerOfferRuleList(ContractModel):
    rules: list[BuyerOfferRuleView]


class BuyerOfferRuleInput(ContractModel):
    model_config = ConfigDict(extra="forbid")
    floor_cents: int | None = Field(default=None, ge=1, le=100_000_000)
    counter_band_min_cents: int = Field(ge=1, le=100_000_000)
    counter_band_max_cents: int = Field(ge=1, le=100_000_000)
    below_band_action: Literal["decline", "leave_unanswered"] = "decline"
    enabled: StrictBool = False
    confirm: StrictBool = False


class BuyerOfferDecision(ContractModel):
    id: str
    rule_id: str
    thread_id: str
    message_id: str
    marketplace: str
    listing_id: str | None = None
    offer_amount_cents: int
    counter_amount_cents: int | None = None
    floor_cents: int | None = None
    listing_price_cents: int | None = None
    currency: str = "USD"
    recommendation: str
    reason: str
    detail: str | None = None
    created_at: str


class BuyerOfferApproval(ContractModel):
    id: str
    rule_id: str
    decision_id: str
    thread_id: str
    message_id: str
    marketplace: str
    conversation_id: str | None = None
    listing_id: str | None = None
    title: str | None = None
    action: str
    offer_amount_cents: int
    counter_amount_cents: int | None = None
    floor_cents: int | None = None
    listing_price_cents: int | None = None
    currency: str = "USD"
    reason: str
    detail: str | None = None
    status: str
    action_id: str | None = None
    linked_action: BuyerInboxOfferAction | None = None
    created_at: str
    decided_at: str | None = None


class BuyerOfferApprovalList(ContractModel):
    approvals: list[BuyerOfferApproval]


class BuyerOfferApprovalExecuteInput(ContractModel):
    model_config = ConfigDict(extra="forbid")
    client_request_id: str = Field(min_length=8, max_length=64)
    confirm: StrictBool = False


class BuyerOfferApprovalResult(ContractModel):
    approval: BuyerOfferApproval
    action: BuyerInboxOfferAction | None = None
    sent: bool = False


class BuyerInboxThreadDetail(ContractModel):
    thread: BuyerInboxThreadInfo
    messages: list[BuyerInboxMessage]
    replies: list[BuyerInboxReply]
    offer_actions: list[BuyerInboxOfferAction] = []
    offer_decisions: list[BuyerOfferDecision] = []
    listing: BuyerInboxListing


class BuyerInboxOfferActionInput(ContractModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["accept", "decline", "counter"]
    counter_amount_cents: int | None = Field(default=None, ge=1, le=100_000_000)
    client_request_id: str = Field(min_length=8, max_length=64)
    confirm: StrictBool = False


class BuyerInboxOfferActionResult(ContractModel):
    action: BuyerInboxOfferAction
    sent: bool = False


class BuyerInboxReplyInput(ContractModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=4000)
    client_request_id: str = Field(min_length=8, max_length=64)
    confirm: StrictBool = False


class BuyerInboxReplyResult(ContractModel):
    id: str
    status: str
    error_class: str | None = None
    external_message_id: str | None = None
    sent: bool = False


class BuyerInboxDraftInput(ContractModel):
    model_config = ConfigDict(extra="forbid")
    tone: str = Field(default="friendly", max_length=40)


class BuyerInboxDraftResult(ContractModel):
    draft: str


class BuyerInboxSyncResult(ContractModel):
    marketplace: str
    ok: bool
    threads: int = 0
    messages: int = 0
    state: str | None = None
    error_code: str | None = None
