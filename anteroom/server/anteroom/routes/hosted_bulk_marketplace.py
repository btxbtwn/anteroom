"""Seller-reviewed List, Delist, Relist, Update and Mark as not listed on the web.

The same reviewed actions as the Mac's sidebar bulk bar. Each request names the
marketplaces and carries ``confirm``; preview and perform run in the signed-in
seller's own database session, so another seller's item reads as missing.
"""
from fastapi import APIRouter, Depends

from anteroom.services import bulk_marketplace
from anteroom.services.hosted_database import get_seller_db

router = APIRouter(prefix='/api/listings/marketplace-actions', tags=['inventory'])


@router.post('/preview')
def preview(body: bulk_marketplace.PreviewRequest, db=Depends(get_seller_db, scope="function")):
    """Review only. Nothing is sent to a marketplace."""
    return bulk_marketplace.preview(db, body)


@router.post('/perform')
async def perform(body: bulk_marketplace.PerformRequest):
    """Perform one reviewed item's action on its named marketplaces. Requires confirm."""
    return await bulk_marketplace.perform(body)
