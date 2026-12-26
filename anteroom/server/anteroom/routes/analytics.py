from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from anteroom.database import get_db
from anteroom.routes.api_contract import OfferAnalyticsResponse, OfferLogResponse
from anteroom.services.inventory_analytics import inventory_analytics

router = APIRouter(prefix="/api/analytics", tags=["analytics"])


class AnalyticsInventory(BaseModel):
    active: int
    draft: int
    sold: int
    failed: int
    working: int
    asking_value: float
    cost_value: float
    cost_known: int
    stale_count: int
    stale_value: float
    undated_count: int


class AnalyticsSales(BaseModel):
    count: int
    revenue: float
    profit: float | None
    profit_known: int
    fees_known: int
    shipping_known: int = 0
    revenue_known: int
    days_known: int
    average_price: float | None
    median_days: int | None
    margin: float | None


class AnalyticsPrevious(BaseModel):
    units_listed: int
    units_sold: int
    sell_through_rate: float | None
    start: str
    end: str
    sales: AnalyticsSales


class AnalyticsPeriod(AnalyticsSales):
    label: str


class AnalyticsGroup(AnalyticsSales):
    id: str
    label: str


class AnalyticsLabelGroup(AnalyticsGroup):
    color: str | None
    spent: float | None = None
    returned: float | None = None
    pool_profit: float | None = None
    roi: float | None = None
    cost_per_item: float | None = None
    item_count: int | None = None
    warnings: list[str] = []


class AnalyticsLabelPool(BaseModel):
    id: str
    label: str
    color: str | None = None
    currency: str
    currencies: list[str]
    mixed_currencies: bool
    expense_count: int
    total_spent_cents: int
    spent: float
    item_count: int
    total_units: int
    sold_units: int
    pooled_units: int
    overridden_units: int
    cost_per_item: float | None
    pool_exceeded: bool
    multi_label_item_count: int
    returned: float
    profit: float
    roi: float | None
    warnings: list[str] = []


class AnalyticsActiveListing(BaseModel):
    conversation_id: str
    title: str
    price: float
    days_listed: int | None


class AnalyticsAging(BaseModel):
    label: str
    count: int
    asking_value: float
    listings: list[AnalyticsActiveListing]


class AnalyticsStaleListing(BaseModel):
    conversation_id: str
    title: str
    days_listed: int
    price: float
    cost: float | None
    lowest_price: int | None
    discount_percent: int | None
    sale_price: float | None


class AnalyticsSale(BaseModel):
    conversation_id: str
    title: str
    price: float | None
    marketplace: str
    sold_at: str | None
    days_listed: int | None
    event: str | None
    profit: float | None


class AnalyticsOldListing(BaseModel):
    conversation_id: str
    title: str
    price: float
    days_listed: int


class AnalyticsIncompleteSale(BaseModel):
    id: str
    conversation_id: str | None
    title: str
    missing: list[str]


class AnalyticsAdMarketplace(BaseModel):
    id: str
    entries: int
    spend: float
    clicks: int | None
    orders: int | None
    revenue: float | None
    roas: float | None
    cost_per_click: float | None
    sales_revenue: float
    spend_percent: float | None
    profit: float | None
    profit_after_ads: float | None


class AnalyticsAds(BaseModel):
    spend: float
    profit: float | None
    profit_after_ads: float | None
    marketplaces: list[AnalyticsAdMarketplace]


class MissingCount(BaseModel):
    label: str
    count: int


class AnalyticsResponse(BaseModel):
    window_start: str | None
    window_end: str
    window_end_exclusive: str
    units_listed: int
    units_sold: int
    range: str
    incomplete_sales: list[AnalyticsIncompleteSale]
    # How many of those sales lack each amount; Sales records' summary uses the same counts.
    missing_counts: list[MissingCount]
    undated_sales: int
    periods_truncated: bool
    inventory: AnalyticsInventory
    sell_through_rate: float | None
    sales: AnalyticsSales
    previous: AnalyticsPrevious | None
    periods: list[AnalyticsPeriod]
    marketplaces: list[AnalyticsGroup]
    categories: list[AnalyticsGroup]
    brands: list[AnalyticsGroup]
    labels: list[AnalyticsLabelGroup]
    label_pools: list[AnalyticsLabelPool] = []
    price_tiers: list[AnalyticsGroup]
    aging: list[AnalyticsAging]
    stale: list[AnalyticsStaleListing]
    recent: list[AnalyticsSale]
    oldest: list[AnalyticsOldListing]
    ads: AnalyticsAds


@router.get("", response_model=AnalyticsResponse)
def get_analytics(
    span: str = Query("12m", alias="range"),
    start: date | None = None,
    end: date | None = None,
    timezone: str = Query("UTC", max_length=100),
    db: Session = Depends(get_db, scope="function"),
):
    return AnalyticsResponse.model_validate(_analytics(db, span, start, end, timezone))


def _analytics(db: Session, span: str, start: date | None, end: date | None, timezone: str, *, release: bool = False) -> dict:
    try:
        return inventory_analytics(db, range_id=span, start=start, end=end, tz_name=timezone, release=release)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Unknown analytics range, or a custom range without a start on or before its end.") from exc


class OverviewFigures(BaseModel):
    count: int
    revenue: float
    revenue_known: int
    profit: float | None
    profit_known: int
    fees_known: int
    shipping_known: int = 0
    median_days: int | None
    # Removal note: replaced by median_days; kept until 2027-02-01 for iPhone builds that read it.
    average_days: float | None
    days_known: int
    sell_through: float | None


class OverviewPrevious(OverviewFigures):
    start: str
    end: str


class OverviewWeek(BaseModel):
    start: str
    count: int
    revenue: float
    revenue_known: int


class OverviewMarketplace(BaseModel):
    id: str
    count: int
    revenue: float
    revenue_known: int


class OverviewResponse(BaseModel):
    start: str | None
    end: str
    undated_sales: int
    current: OverviewFigures
    previous: OverviewPrevious | None
    weeks: list[OverviewWeek]
    weeks_truncated: bool
    marketplaces: list[OverviewMarketplace]


@router.get("/overview", response_model=OverviewResponse)
def get_overview(
    end: date,
    response: Response,
    start: date | None = None,
    marketplace: str | None = None,
    timezone: str = Query("UTC", max_length=100),
    db: Session = Depends(get_db, scope="function"),
):
    """Sales figures for whole calendar days in ``timezone`` from ``start`` (all time when absent) through ``end``."""
    _check_overview(start, end, marketplace)
    response.headers["Cache-Control"] = "no-store"
    return OverviewResponse.model_validate(_overview(db, start, end, marketplace, timezone))


def _check_overview(start: date | None, end: date, marketplace: str | None) -> None:
    from anteroom.services.sales_ledger import SALE_MARKETPLACES

    if marketplace is not None and marketplace not in SALE_MARKETPLACES:
        raise HTTPException(status_code=400, detail="Choose a supported marketplace.")
    if start is not None and start > end:
        raise HTTPException(status_code=400, detail="Choose a start on or before the end.")


def _overview(db: Session, start: date | None, end: date, marketplace: str | None, timezone: str) -> dict:
    from anteroom.services.inventory_analytics import load_rows
    from anteroom.services.sales_overview import sales_overview

    return sales_overview(load_rows(db), start=start, end=end, marketplace=marketplace, tz_name=timezone)


# The hosted app answers these two reads here, ahead of ``router``. Every open
# screen asks again after each change and each reads the whole shop, so the
# answers are snapshots kept per seller (hosted_read_snapshots): a repeat with
# nothing changed costs a version check. The Mac reads its own database.
hosted_router = APIRouter(prefix="/api/analytics", tags=["analytics"])


@hosted_router.get("", response_model=AnalyticsResponse)
async def get_hosted_analytics(
    request: Request,
    span: str = Query("12m", alias="range"),
    start: date | None = None,
    end: date | None = None,
    timezone: str = Query("UTC", max_length=100),
):
    # A range like the last 30 days moves with the clock, not only with changes.
    return await request.app.state.seller_reads.read_response(
        request, f"analytics:{span}:{start}:{end}:{timezone}",
        lambda db: _analytics(db, span, start, end, timezone, release=True),
        refresh_seconds=60,
    )


@hosted_router.get("/overview", response_model=OverviewResponse)
async def get_hosted_overview(
    request: Request,
    end: date,
    response: Response,
    start: date | None = None,
    marketplace: str | None = None,
    timezone: str = Query("UTC", max_length=100),
):
    _check_overview(start, end, marketplace)
    response.headers["Cache-Control"] = "no-store"
    return await request.app.state.seller_reads.read_response(
        request, f"overview:{start}:{end}:{marketplace}:{timezone}",
        lambda db: _overview(db, start, end, marketplace, timezone),
    )


@router.get("/generation-timings")
def get_generation_timings(limit: int = Query(50, ge=1, le=500), db: Session = Depends(get_db, scope="function")):
    """Recent listing generations: seconds per stage, and the median of each stage."""
    from anteroom.services.generation_timing import recent_summary

    return recent_summary(db, limit=limit)


@router.get("/offers", response_model=OfferAnalyticsResponse)
def get_offer_analytics(
    start: date, end: date, response: Response,
    timezone: str = Query("UTC", max_length=100),
    db: Session = Depends(get_db, scope="function"),
):
    from zoneinfo import ZoneInfoNotFoundError
    from anteroom.services.offer_analytics import offer_analytics

    try:
        payload = offer_analytics(db, start=start, end=end, timezone=timezone)
    except (ValueError, ZoneInfoNotFoundError, OverflowError) as exc:
        raise HTTPException(status_code=400, detail="Choose valid dates within 366 days and a valid time zone.") from exc
    response.headers["Cache-Control"] = "no-store"
    return OfferAnalyticsResponse.model_validate(payload)


@router.get("/offers/log", response_model=OfferLogResponse)
def get_offer_log(
    response: Response,
    before: str | None = Query(None, max_length=200),
    limit: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db, scope="function"),
):
    """Every offer that reached a marketplace, newest first."""
    from anteroom.services.offer_analytics import offer_log

    try:
        payload = offer_log(db, limit=limit, before=before)
    except (ValueError, OverflowError) as exc:
        raise HTTPException(status_code=400, detail="Reload the offer log and try again.") from exc
    response.headers["Cache-Control"] = "no-store"
    return OfferLogResponse.model_validate(payload)
