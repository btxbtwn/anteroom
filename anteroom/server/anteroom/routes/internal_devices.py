"""Process-to-process Mac and Chrome calls. Browsers do not call these routes."""
from math import ceil
from uuid import UUID
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from anteroom.services import hosted_photo_cache
from anteroom.services.device_routes import token_matches
from anteroom.services.hosted_browser_relay import LONGEST_WAIT_S, ChromeReadError, relay_for as chrome_for
from anteroom.services.hosted_storage import checked_photo_key
from anteroom.services.mac_inference import NO_REPLY, NOT_TAKEN, OPERATIONS, MacCallFailed, MacUnavailable, relay_for as mac_for
from anteroom.services.provider_deadlines import ProviderStalled
from anteroom.services.request_timing import note

router = APIRouter(prefix='/internal')


def _authorized(authorization: str | None) -> None:
    scheme, _, token = (authorization or '').partition(' ')
    if scheme.lower() != 'bearer' or not token_matches(token):
        raise HTTPException(404, 'Not found')


def _owner(user_id: str) -> str:
    try:
        return str(UUID(user_id))
    except ValueError:
        raise HTTPException(404, 'Not found') from None


class MacCall(BaseModel):
    model_config = ConfigDict(extra='forbid')
    user_id: str
    provider: Literal['chatgpt', 'claude']
    operation: str
    args: list = Field(default_factory=list)
    kwargs: dict = Field(default_factory=dict)


@router.post('/mac-inference/invoke')
async def invoke_mac(body: MacCall, authorization: str | None = Header(default=None)):
    _authorized(authorization)
    if body.operation not in OPERATIONS:
        raise HTTPException(404, 'Not found')
    try:
        result, model = await mac_for(_owner(body.user_id)).call(body.operation, body.args, body.kwargs, body.provider)
    except MacCallFailed as failure:
        return {'ok': False, 'error': failure.kind}
    except ProviderStalled:
        return {'ok': False, 'error': NO_REPLY}
    except MacUnavailable:
        return {'ok': False, 'error': NOT_TAKEN}
    return {'ok': True, 'result': result, 'model': model}


class ChromeSend(BaseModel):
    model_config = ConfigDict(extra='forbid')
    user_id: str
    message: dict


@router.post('/browser-relay/send')
async def send_chrome(body: ChromeSend, authorization: str | None = Header(default=None)):
    _authorized(authorization)
    sent = await chrome_for(_owner(body.user_id)).deliver_local(body.message)
    return {'ok': True, 'sent': bool(sent)}


class ChromeRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    user_id: str
    message: dict
    timeout: float = Field(ge=1, le=LONGEST_WAIT_S)


@router.post('/browser-relay/request')
async def request_chrome(body: ChromeRequest, authorization: str | None = Header(default=None)):
    _authorized(authorization)
    note(deadline_s=ceil(body.timeout))
    try:
        reply = await chrome_for(_owner(body.user_id)).request_local(body.message, body.timeout)
    except ChromeReadError as exc:
        text = str(exc)
        return {'ok': False, 'error': text if text and len(text) <= 200 else 'Chrome did not answer in time. Try again.'}
    return {'ok': True, 'reply': reply}


class ChromeRead(BaseModel):
    model_config = ConfigDict(extra='forbid')
    user_id: str
    command: str = Field(max_length=80)
    payload: dict
    timeout: float = Field(ge=1, le=LONGEST_WAIT_S)


@router.post('/browser-relay/read')
async def read_chrome(body: ChromeRead, authorization: str | None = Header(default=None)):
    _authorized(authorization)
    note(deadline_s=ceil(body.timeout))
    try:
        reply = await chrome_for(_owner(body.user_id)).read_local(body.command, body.payload, body.timeout)
    except (ChromeReadError, ValueError) as exc:
        text = str(exc)
        return {'ok': False, 'error': text if text and len(text) <= 200 else 'Chrome did not answer in time. Try again.'}
    return {'ok': True, 'reply': reply}


class CloudMarketplaceExecute(BaseModel):
    model_config = ConfigDict(extra='forbid')
    user_id: str
    marketplace: Literal['poshmark', 'mercari', 'depop']
    command: dict
    photos: list[dict] = Field(default_factory=list)
    approved_photos: list[dict] = Field(default_factory=list)
    # Sales history uses a 20-minute deadline to page through older orders.
    timeout: float = Field(default=180.0, ge=5.0, le=1200.0)


@router.post('/cloud-marketplace/execute')
async def execute_cloud_marketplace(body: CloudMarketplaceExecute, authorization: str | None = Header(default=None)):
    _authorized(authorization)
    note(deadline_s=ceil(body.timeout))
    from anteroom.services import cloud_marketplace
    from anteroom.services.cloud_sessions import CloudSessionDecryptForbidden
    from anteroom.services.hosted_context import for_seller
    from anteroom.services.service_context import use

    owner = _owner(body.user_id)
    with use(for_seller(owner)):
        try:
            result = await cloud_marketplace.execute_local(
                body.marketplace,
                body.command,
                photos=body.photos or None,
                approved_photos=body.approved_photos or None,
                timeout=body.timeout,
            )
        except CloudSessionDecryptForbidden:
            raise HTTPException(404, 'Not found') from None
    return {'ok': True, 'result': result}


class CloudMarketplaceVerifyUpload(BaseModel):
    model_config = ConfigDict(extra='forbid')
    user_id: str
    marketplace: Literal['poshmark', 'mercari', 'depop']
    cookies: list[dict] = Field(min_length=1, max_length=100)
    user_agent: str = Field(max_length=300)
    proxy_session_id: str = Field(max_length=64)


@router.post('/cloud-marketplace/verify-upload')
async def verify_cloud_marketplace_upload(
    body: CloudMarketplaceVerifyUpload, authorization: str | None = Header(default=None),
):
    _authorized(authorization)
    from anteroom.services import cloud_marketplace
    from anteroom.services.hosted_context import for_seller
    from anteroom.services.service_context import use

    with use(for_seller(_owner(body.user_id))):
        try:
            return await cloud_marketplace.verify_upload_local(
                body.marketplace, body.cookies, body.user_agent, body.proxy_session_id,
            )
        except cloud_marketplace.CloudExecutionUnavailable:
            raise HTTPException(503, 'Cloud marketplace verification is unavailable.') from None


class CloudMarketplaceCancel(BaseModel):
    model_config = ConfigDict(extra='forbid')
    user_id: str
    job_id: str = Field(max_length=128)


@router.post('/cloud-marketplace/cancel')
async def cancel_cloud_marketplace(body: CloudMarketplaceCancel, authorization: str | None = Header(default=None)):
    _authorized(authorization)
    from anteroom.services import cloud_marketplace

    cancelled = await cloud_marketplace.cancel_local(_owner(body.user_id), body.job_id)
    return {'ok': True, 'cancelled': bool(cancelled)}


@router.get('/photo-cache/{key:path}')
def read_photo_cache(
    key: str,
    authorization: str | None = Header(default=None),
    seller_id: str | None = Header(default=None, alias='X-Anteroom-Seller-Id'),
):
    """Serve a photo already held in this process's local disk cache; never touches Supabase."""
    _authorized(authorization)
    owner = _owner(seller_id or '')
    checked_photo_key(key, owner)
    data = hosted_photo_cache.cache().read(key, owner)
    if data is None:
        raise HTTPException(404, 'Not found')
    return Response(data, media_type='image/jpeg', headers={'Cache-Control': 'no-store'})

