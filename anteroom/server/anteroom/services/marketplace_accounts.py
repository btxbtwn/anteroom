"""Direct eBay and Etsy sign-in, through Anteroom's relay.

eBay and Etsy only send a sign-in back to an HTTPS address, and eBay's code
exchange needs the app's Cert ID, so the relay hosts the callback. It then sends
the seller's browser back to this Anteroom with a one-time claim, and hands over
the tokens only for that claim: someone who sends the seller a sign-in link they
started cannot collect the seller's tokens. They live in the Keychain from then on. Refreshes go
through the relay for the same reason; Etsy API calls go through it because
every one needs the app's shared secret.

Signing in links the account to this Mac on the relay, which is what routes
that account's sales here.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
import time
import webbrowser
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, cast

from sqlalchemy import CursorResult, delete, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from anteroom.database import SessionLocal, claim_in_worker_session, in_worker_session
from anteroom.models.marketplace_sign_in import MarketplaceSignIn
from anteroom.models.ownership import LOCAL_USER_ID
from anteroom.services import marketplace_connections, relay_client
from anteroom.services.keychain import (
    delete_connection_tokens,
    delete_marketplace_account,
    get_marketplace_accounts,
    get_relay_device,
    set_connection_tokens,
    set_marketplace_account,
    update_connection_tokens,
    update_marketplace_accounts,
)
from anteroom.services.marketplace_connections import DifferentSellerError
from anteroom.services.relay_client import RelayError, relay_request
from anteroom.services.marketplace_errors import marketplace_call

log = logging.getLogger("anteroom.marketplace_accounts")

MARKETPLACES = ("ebay", "etsy")
NAMES = {
    "ebay": "eBay",
    "etsy": "Etsy",
    "depop": "Depop",
    "poshmark": "Poshmark",
    "mercari": "Mercari",
}
# The relay forgets a sign-in after 15 minutes, so Anteroom does too.
SIGN_IN_TIMEOUT_S = 15 * 60
# A failed or expired sign-in error is shown only briefly; an abandoned tab must
# not keep Home asking for sign-in for days.
SIGN_IN_ERROR_WINDOW_S = 15 * 60
POLL_INTERVAL_S = 5
POLL_MAX_INTERVAL_S = 10
# Refresh a little before the marketplace says the token expires.
REFRESH_MARGIN_S = 120
# Where the iPhone app asks the relay to send the browser back.
APP_RETURN = "anteroom://marketplace-signin"


# Sign-ins in progress live in the database (MarketplaceSignIn), so any process
# can finish one. This only lets the process that started a sign-in stop
# watching it early; nothing depends on it being here.
_watchers: dict[tuple[str, str], asyncio.Task] = {}


def _seller() -> str:
    """Whose sign-ins these are. The Mac has one seller; the web app has many."""
    from anteroom.services.service_context import current

    context = current()
    return context.seller_id if context is not None else ""


def _on_web() -> bool:
    from anteroom.services.service_context import current

    return current() is not None


async def _accounts() -> dict:
    """Saved accounts, read in a worker thread: on the web this is a database read,
    and waiting for a pooled connection on the request loop stalls every request."""
    return await asyncio.to_thread(get_marketplace_accounts)


async def account_id(marketplace: str) -> str:
    """The connected account's id, or "" when none is connected. Choices saved for one
    account are never shown for another."""
    account = (await _accounts()).get(_check(marketplace)) or {}
    return str(account.get("accountId") or account.get("userId") or "")


def _check(marketplace: str) -> str:
    if marketplace not in MARKETPLACES:
        raise ValueError(f"Unknown marketplace: {marketplace}")
    return marketplace


def _account_record(result: dict) -> dict:
    tokens = result.get("tokens") or {}
    now = time.time()
    expires_in = tokens.get("expiresIn")
    refresh_in = tokens.get("refreshTokenExpiresIn")
    return {
        "accountId": result.get("accountId"),
        "label": result.get("username") or result.get("shopName"),
        "userId": result.get("userId"),
        "accessToken": tokens.get("accessToken"),
        "refreshToken": tokens.get("refreshToken"),
        "expiresAt": now + expires_in if expires_in else None,
        "refreshExpiresAt": now + refresh_in if refresh_in else None,
        "connectedAt": now,
    }


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(moment: datetime) -> datetime:
    # SQLite hands back UTC times without their zone.
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _owner() -> str:
    return _seller() or LOCAL_USER_ID


def _sign_in(marketplace: str):
    """This seller's sign-in for the marketplace. Row security scopes hosted sessions too."""
    return (MarketplaceSignIn.user_id == _owner()) & (MarketplaceSignIn.marketplace == marketplace)


def _save_sign_in(db: Session, marketplace: str, state: str, authorize_url: str) -> None:
    """Replace any earlier sign-in for this marketplace with the new one."""
    for attempt in range(2):
        now = _now()
        db.execute(delete(MarketplaceSignIn).where(_sign_in(marketplace)))
        db.add(MarketplaceSignIn(user_id=_owner(), marketplace=marketplace, state=state, authorize_url=authorize_url,
                                 started_at=now, expires_at=now + timedelta(seconds=SIGN_IN_TIMEOUT_S)))
        try:
            db.commit()
            return
        except IntegrityError:
            # Another start for this marketplace saved its row in between; the later one wins.
            db.rollback()
            if attempt:
                raise


def _consume_sign_in(db: Session, marketplace: str, state: str) -> bool:
    """Take the sign-in to finish it. Only one caller ever does, and only before it expires."""
    taken = cast(CursorResult, db.execute(
        update(MarketplaceSignIn)
        .where(_sign_in(marketplace), MarketplaceSignIn.state == state,
               MarketplaceSignIn.finished_at.is_(None), MarketplaceSignIn.expires_at > _now())
        .values(finished_at=_now())
        .execution_options(synchronize_session=False)
    )).rowcount
    db.commit()
    return taken == 1


def _release_sign_in(db: Session, marketplace: str, state: str) -> None:
    """Give a taken sign-in back when the relay could not be reached, so the seller can retry."""
    db.execute(update(MarketplaceSignIn)
               .where(_sign_in(marketplace), MarketplaceSignIn.state == state, MarketplaceSignIn.error.is_(None))
               .values(finished_at=None)
               .execution_options(synchronize_session=False))
    db.commit()


def _end_sign_in(db: Session, marketplace: str, state: str, error: str, *, taken: bool = False) -> None:
    """Record why a sign-in ended, unless it already ended (or was taken by a finish) another way."""
    query = update(MarketplaceSignIn).where(_sign_in(marketplace), MarketplaceSignIn.state == state)
    if not taken:
        query = query.where(MarketplaceSignIn.finished_at.is_(None))
    db.execute(query.values(error=error, finished_at=_now()).execution_options(synchronize_session=False))
    db.commit()


def _stop_watching(marketplace: str) -> None:
    task = _watchers.pop((_seller(), marketplace), None)
    if task is not None and not task.done():
        # Safe from a worker thread too (cancel_sign_in runs in one).
        task.get_loop().call_soon_threadsafe(task.cancel)


def _next_poll_delay(previous: float) -> float:
    """Slow background polls (5 s then 10 s) while waiting for the browser."""
    cap = max(POLL_INTERVAL_S, POLL_MAX_INTERVAL_S)
    if previous <= 0:
        return POLL_INTERVAL_S
    return min(previous * 2, cap)


async def _wait_for_sign_in(marketplace: str, state: str) -> None:
    """Report a sign-in that failed or expired. Success arrives through finish_sign_in,
    on whichever process the seller's browser reaches."""
    deadline = time.monotonic() + SIGN_IN_TIMEOUT_S
    name = NAMES[marketplace]
    error = f"The {name} sign-in timed out. Try again."
    delay = POLL_INTERVAL_S
    try:
        while time.monotonic() < deadline:
            await asyncio.sleep(delay)
            resp = await relay_request("GET", "/studio/oauth/result", params={"state": state})
            if resp.status_code == 404:
                # Also what a finished sign-in looks like; then the finish already ended it.
                error = f"The {name} sign-in expired. Try again."
                break
            if resp.status_code == 200 and resp.json().get("error"):
                error = str(resp.json()["error"])
                break
            delay = _next_poll_delay(delay)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - surfaced in status
        log.warning("%s sign-in failed: %s", name, exc)
        error = f"{name} sign-in failed. Try again."
    try:
        await in_worker_session(_end_sign_in, marketplace, state, error)
    except Exception:  # noqa: BLE001 - status shows it as expired once its time is up
        log.warning("could not record how the %s sign-in ended", name, exc_info=True)


class SignInNotFound(RuntimeError):
    """The browser brought back a sign-in this Anteroom did not start, or one that ended."""


async def finish_sign_in(marketplace: str, state: str, claim: str) -> dict:
    """Collect the tokens for a sign-in this seller started, with the claim its browser brought back.

    Any process can finish it: the sign-in is read from the database, and taken
    there first, so a state is finished at most once.
    """
    _check(marketplace)
    name = NAMES[marketplace]
    async def give_back(taken: bool) -> None:
        if taken:
            await in_worker_session(_release_sign_in, marketplace, state)

    # A finish cancelled while the take is committing gives the sign-in back too.
    if not await claim_in_worker_session(_consume_sign_in, give_back, marketplace, state):
        raise SignInNotFound(f"This {name} sign-in was not started here, or it already ended. Start again from Connections.")
    try:
        resp = await relay_request("GET", "/studio/oauth/result", params={"state": state, "claim": claim})
    except BaseException:
        # No answer for this claim (unreachable, relay refused this device, or the request
        # was cancelled): give the sign-in back so the seller can retry the same link.
        # Shielded so a cancelled finish still releases it.
        await asyncio.shield(in_worker_session(_release_sign_in, marketplace, state))
        raise
    # The relay has answered for this claim: nothing is left to watch for.
    _stop_watching(marketplace)
    result = resp.json() if resp.status_code == 200 else {}
    if resp.status_code != 200 or result.get("error") or not (result.get("tokens") or {}).get("accessToken"):
        message = str(result.get("error") or f"{name} sign-in could not be confirmed. Try again.")
        await in_worker_session(partial(_end_sign_in, taken=True), marketplace, state, message)
        raise RelayError(message, resp.status_code)
    account = _account_record(result)
    current_accounts = await _accounts()
    def _record_connection(db: Session):
        marketplace_connections.sync_from_credentials(db, marketplace, accounts=current_accounts)
        return marketplace_connections.record_sign_in(db, marketplace, account)

    try:
        conn = await in_worker_session(_record_connection)
    except DifferentSellerError as exc:
        # Unlink the mismatched account from this device on the relay if an older relay linked it,
        # leaving the connected seller's relay link untouched.
        wrong_id = account.get("accountId")
        if wrong_id and await asyncio.to_thread(get_relay_device):
            try:
                await relay_request("DELETE", f"/studio/accounts/{marketplace}/{wrong_id}")
            except Exception as unlink_exc:  # noqa: BLE001 - best-effort cleanup
                log.warning("could not unlink mismatched %s account on the relay: %s", marketplace, unlink_exc)
        await in_worker_session(partial(_end_sign_in, taken=True), marketplace, state, str(exc))
        raise
    account_with_conn = {**account, "connectionId": conn.id}
    await asyncio.to_thread(set_connection_tokens, conn.id, account_with_conn)
    await asyncio.to_thread(set_marketplace_account, marketplace, account_with_conn)
    for warning in result.get("warnings") or []:
        log.warning("%s sign-in: %s", name, warning)
    start_listening()
    return {"marketplace": marketplace, "label": account["label"]}


def _return_to(marketplace: str, client: str) -> str:
    """Where the relay sends the browser after the seller approves: back to this Anteroom."""
    if not _on_web():
        from anteroom.config import PORT

        return f"http://127.0.0.1:{PORT}/api/marketplace-accounts/{marketplace}/finish"
    if client == "app":
        return APP_RETURN
    from anteroom.config import HOSTED_URL

    return f"{HOSTED_URL}/"


async def start_sign_in(marketplace: str, features: list[str] | None = None, client: str = "web") -> dict:
    """Open the marketplace's sign-in page; finish in the background."""
    _check(marketplace)
    if marketplace == "ebay":
        # Listing on eBay reads the seller's business policies, which needs this grant.
        features = sorted({*(features or []), "listings"})
    _stop_watching(marketplace)
    params = {"features": ",".join(features)} if features else {}
    params["returnTo"] = _return_to(marketplace, client)
    current_accounts = await _accounts()
    def _expected_account(db: Session) -> str | None:
        marketplace_connections.sync_from_credentials(db, marketplace, accounts=current_accounts)
        conn = marketplace_connections.active_connection(db, marketplace)
        return conn.account_id if conn is not None else None

    expected_account_id = await in_worker_session(_expected_account)
    if expected_account_id:
        params["expectedAccountId"] = expected_account_id
    resp = await relay_request("POST", f"/studio/oauth/{marketplace}/start", params=params)
    if resp.status_code == 503:
        raise RelayError(f"{NAMES[marketplace]} sign-in isn't set up on Anteroom's relay yet.", 503)
    if resp.status_code != 200:
        raise RelayError(f"Could not start {NAMES[marketplace]} sign-in ({resp.status_code}).", resp.status_code)
    body = resp.json()
    state, authorize_url = str(body["state"]), str(body["authorizeUrl"])
    await in_worker_session(_save_sign_in, marketplace, state, authorize_url)
    _watchers[(_seller(), marketplace)] = asyncio.get_running_loop().create_task(_wait_for_sign_in(marketplace, state))
    if not _on_web():
        # On the web, the seller's own browser opens the page from the response.
        try:
            webbrowser.open(authorize_url)
        except Exception:  # noqa: BLE001 - the page shows the link too
            log.debug("could not open %s sign-in", marketplace, exc_info=True)
    return {"authorizeUrl": authorize_url}


def cancel_sign_in(marketplace: str) -> None:
    """Forget the sign-in in progress. Blocking: call from a worker thread or a plain route."""
    _check(marketplace)
    _stop_watching(marketplace)
    with SessionLocal() as db:
        db.execute(delete(MarketplaceSignIn).where(_sign_in(marketplace)))
        db.commit()


async def disconnect(marketplace: str) -> None:
    """Unlink the account on the relay and forget its tokens here."""
    _check(marketplace)
    await asyncio.to_thread(cancel_sign_in, marketplace)
    account = (await _accounts()).get(marketplace)
    def _mark_disconnected(db: Session) -> tuple[list[str], str | None]:
        conn = marketplace_connections.active_connection(db, marketplace)
        active_account_id = conn.account_id if conn is not None else None
        ids = marketplace_connections.mark_disconnected(db, marketplace)
        return ids, active_account_id

    disconnected_ids, db_account_id = await in_worker_session(_mark_disconnected)
    unlink_account_id = (account or {}).get("accountId") or db_account_id
    if unlink_account_id and await asyncio.to_thread(get_relay_device):
        try:
            await relay_request("DELETE", f"/studio/accounts/{marketplace}/{unlink_account_id}")
        except Exception as exc:  # noqa: BLE001 - forget locally regardless
            log.warning("could not unlink %s on the relay: %s", marketplace, exc)
    token_ids = set(disconnected_ids)
    if account and account.get("connectionId"):
        token_ids.add(str(account["connectionId"]))
    for conn_id in token_ids:
        await asyncio.to_thread(delete_connection_tokens, conn_id)
    await asyncio.to_thread(delete_marketplace_account, marketplace)
    if not await _accounts() and not _on_web():
        relay_client.stop_stream()


class SignInRequired(RuntimeError):
    pass


# One refresh per account at a time, across event loops, processes and
# Machines. Etsy rotates its refresh token, so a second refresh sent with the
# old one would sign the seller out. The claim is saved with the account, in
# one short atomic update (a locked Vault transaction on the web, the Keychain
# lock on the Mac); the relay call itself runs with no transaction open. It
# outlives relay_request's 30 s deadline, so it cannot lapse mid-refresh.
REFRESH_CLAIM_S = 60
CLAIM_POLL_S = 0.5


def _claim_refresh(
    marketplace: str,
    claim: str,
    rejected: str | None,
    *,
    connection_id: str | None = None,
) -> tuple[dict | None, bool]:
    """The saved account, and whether this caller now holds its refresh.

    No claim is taken when the token is still fresh, cannot be refreshed, or
    another caller's claim has not run out.
    """
    outcome: dict = {"account": None, "claimed": False}

    if connection_id:
        def take_conn(saved: dict) -> None:
            if not saved:
                return
            account = outcome["account"] = dict(saved)
            if (account.get("authError") or not account.get("accessToken") or not account.get("refreshToken")
                    or _fresh(account, rejected)
                    or (account.get("refreshClaim") or {}).get("until", 0) > time.time()):
                return
            saved["refreshClaim"] = {"id": claim, "until": time.time() + REFRESH_CLAIM_S}
            outcome["account"] = dict(saved)
            outcome["claimed"] = True

        update_connection_tokens(connection_id, take_conn)
        return outcome["account"], outcome["claimed"]

    def take(accounts):
        account = outcome["account"] = accounts.get(marketplace)
        if (not account or account.get("authError") or not account.get("accessToken") or not account.get("refreshToken")
                or _fresh(account, rejected)
                or (account.get("refreshClaim") or {}).get("until", 0) > time.time()):
            return
        account = {**account, "refreshClaim": {"id": claim, "until": time.time() + REFRESH_CLAIM_S}}
        accounts[marketplace] = outcome["account"] = account
        outcome["claimed"] = True

    update_marketplace_accounts(take)
    return outcome["account"], outcome["claimed"]


def _store_refresh(
    marketplace: str,
    claim: str,
    used: dict,
    refreshed: dict,
    *,
    connection_id: str | None = None,
) -> bool:
    """Save refreshed tokens unless the connection changed since the claim."""
    outcome: dict[str, Any] = {"stored": False, "connectionId": connection_id, "saved": None}

    if connection_id:
        def store_conn(current: dict) -> None:
            if not current or any(
                current.get(key) != used.get(key) for key in ("accountId", "connectedAt", "refreshToken")
            ):
                return
            held = current.get("refreshClaim")
            saved = {**refreshed, "refreshClaim": held} if held and held.get("id") != claim else refreshed
            current.clear()
            current.update(saved)
            outcome["stored"] = True
            outcome["saved"] = dict(saved)

        update_connection_tokens(connection_id, store_conn)
        if outcome["stored"] and outcome["saved"] is not None:
            def mirror_legacy(accounts: dict) -> None:
                cur = accounts.get(marketplace)
                if cur and all(
                    cur.get(key) == used.get(key) for key in ("accountId", "connectedAt", "refreshToken")
                ):
                    accounts[marketplace] = outcome["saved"]

            try:
                update_marketplace_accounts(mirror_legacy)
            except (RuntimeError, OSError):
                log.debug("could not mirror refreshed tokens for %s to legacy slot", connection_id, exc_info=True)
        return bool(outcome["stored"])

    def store(accounts):
        current = accounts.get(marketplace)
        if not current or any(current.get(key) != used.get(key) for key in ("accountId", "connectedAt", "refreshToken")):
            return
        held = current.get("refreshClaim")
        saved = {**refreshed, "refreshClaim": held} if held and held.get("id") != claim else refreshed
        accounts[marketplace] = saved
        outcome["stored"] = True
        outcome["connectionId"] = saved.get("connectionId")
        outcome["saved"] = saved

    update_marketplace_accounts(store)
    if outcome["stored"] and outcome["connectionId"]:
        try:
            set_connection_tokens(str(outcome["connectionId"]), outcome["saved"])
        except Exception:  # noqa: BLE001 - active map already saved
            log.debug("could not mirror refreshed tokens for %s", outcome["connectionId"], exc_info=True)
    return bool(outcome["stored"])


def _release_refresh(marketplace: str, claim: str, *, connection_id: str | None = None) -> None:
    if connection_id:
        def release_conn(current: dict) -> None:
            if current and (current.get("refreshClaim") or {}).get("id") == claim:
                current.pop("refreshClaim", None)

        update_connection_tokens(connection_id, release_conn)
        return

    def release(accounts):
        current = accounts.get(marketplace)
        if current and (current.get("refreshClaim") or {}).get("id") == claim:
            accounts[marketplace] = {key: value for key, value in current.items() if key != "refreshClaim"}

    update_marketplace_accounts(release)


def relay_refused(resp) -> bool:
    """The relay itself refused this Mac, as opposed to the marketplace refusing the seller."""
    if resp.status_code != 401:
        return False
    try:
        return resp.json() == {"error": "unauthorized"}
    except ValueError:
        return False


RELAY_REFUSED = "Anteroom's relay did not recognize this Mac. Quit and reopen Anteroom, then try again."


def _fresh(account: dict, rejected: str | None) -> bool:
    expires_at = account.get("expiresAt")
    return bool(expires_at and expires_at - REFRESH_MARGIN_S > time.time() and account.get("accessToken") != rejected)


def _mark_sign_in_required(
    marketplace: str,
    used: dict,
    message: str,
    *,
    connection_id: str | None = None,
) -> None:
    """Remember a refused grant without invalidating a newer connection or its reviews."""
    if connection_id:
        def mark_conn(current: dict) -> None:
            if current and all(
                current.get(key) == used.get(key)
                for key in ("accountId", "connectedAt", "accessToken", "refreshToken")
            ):
                current["authError"] = message

        update_connection_tokens(connection_id, mark_conn)

        def mark_legacy(accounts: dict) -> None:
            current = accounts.get(marketplace)
            if current and all(
                current.get(key) == used.get(key)
                for key in ("accountId", "connectedAt", "accessToken", "refreshToken")
            ):
                accounts[marketplace] = {**current, "authError": message}

        try:
            update_marketplace_accounts(mark_legacy)
        except (RuntimeError, OSError):
            log.debug("could not mirror authError for %s to legacy slot", connection_id, exc_info=True)
        return

    conn_id: list[str | None] = [None]

    def mark(accounts):
        current = accounts.get(marketplace)
        if current and all(current.get(key) == used.get(key) for key in
                           ("accountId", "connectedAt", "accessToken", "refreshToken")):
            accounts[marketplace] = {**current, "authError": message}
            conn_id[0] = current.get("connectionId")

    update_marketplace_accounts(mark)
    if conn_id[0]:
        try:
            update_connection_tokens(str(conn_id[0]), lambda saved: saved.update({"authError": message}) if saved else None)
        except Exception:  # noqa: BLE001 - best-effort mirror
            log.debug("could not mirror authError for %s", conn_id[0], exc_info=True)


def _resolve_active_connection_slot(marketplace: str) -> tuple[str | None, dict | None]:
    """Resolve the active connection ID and load its token slot (closing DB before Vault reads)."""
    from anteroom.database import SessionLocal
    from anteroom.services import marketplace_connections

    try:
        with SessionLocal() as db:
            conn = marketplace_connections.resolve_connection(db, marketplace)
    except (SQLAlchemyError, OSError):
        return None, None
    if conn is None:
        return None, None
    tokens = marketplace_connections.load_connection_tokens(conn)
    if tokens and tokens.get("accessToken"):
        return conn.id, tokens
    return None, None


async def access_token(
    marketplace: str,
    *,
    rejected: str | None = None,
    connection_id: str | None = None,
) -> str:
    """A current access token, refreshed through the relay when it is about to expire.

    ``rejected`` is a token the marketplace just refused: refresh even though it
    has not expired, unless another caller already replaced it.
    """
    _check(marketplace)
    if connection_id:
        from anteroom.services import keychain as _keychain

        account = await asyncio.to_thread(_keychain.get_connection_tokens, connection_id)
    else:
        resolved_id, resolved_account = await asyncio.to_thread(_resolve_active_connection_slot, marketplace)
        if resolved_id is not None:
            connection_id = resolved_id
            account = resolved_account
        else:
            account = (await _accounts()).get(marketplace)
    if not account or not account.get("accessToken"):
        raise SignInRequired(f"{NAMES[marketplace]} isn't connected.")
    if account.get("authError"):
        raise SignInRequired(account["authError"])
    if _fresh(account, rejected):
        return account["accessToken"]
    claim = secrets.token_hex(16)
    # A claim always runs out, so waiting for another caller's refresh is bounded too.
    deadline = time.monotonic() + REFRESH_CLAIM_S + 15
    while True:
        # Whoever held the claim may have refreshed already; use what it stored.
        account, claimed = await asyncio.to_thread(
            _claim_refresh, marketplace, claim, rejected, connection_id=connection_id,
        )
        if not account or not account.get("accessToken"):
            raise SignInRequired(f"{NAMES[marketplace]} isn't connected.")
        if account.get("authError"):
            raise SignInRequired(account["authError"])
        if _fresh(account, rejected):
            return account["accessToken"]
        if not account.get("refreshToken"):
            raise SignInRequired(f"Sign in to {NAMES[marketplace]} again.")
        if claimed:
            break
        if time.monotonic() > deadline:
            raise RelayError(f"Refreshing the {NAMES[marketplace]} sign-in is taking too long. Try again in a minute.", 503)
        await asyncio.sleep(CLAIM_POLL_S)
    stored = False
    try:
        resp = await relay_request(
            "POST", f"/studio/oauth/{marketplace}/refresh", json_body={"refreshToken": account["refreshToken"]},
        )
        if relay_refused(resp):
            raise RelayError(RELAY_REFUSED, 401)
        if resp.status_code == 401:
            message = f"Reconnect {NAMES[marketplace]} in Settings → Connections. Its sign-in is no longer valid."
            await asyncio.to_thread(_mark_sign_in_required, marketplace, account, message, connection_id=connection_id)
            raise SignInRequired(message)
        if resp.status_code != 200:
            raise RelayError(f"Could not refresh the {NAMES[marketplace]} sign-in ({resp.status_code}).", resp.status_code)
        tokens = resp.json().get("tokens") or {}
        refreshed = {
            **{key: value for key, value in account.items() if key != "refreshClaim"},
            "accessToken": tokens.get("accessToken"),
            # eBay keeps its refresh token; Etsy issues a new one each time.
            "refreshToken": tokens.get("refreshToken") or account["refreshToken"],
            "expiresAt": time.time() + tokens["expiresIn"] if tokens.get("expiresIn") else None,
        }
        stored = await asyncio.to_thread(
            _store_refresh, marketplace, claim, account, refreshed, connection_id=connection_id,
        )
        if not stored:
            # Disconnect or a new sign-in during the request revokes this refresh.
            # Never recreate the connection using a response for its old grant.
            raise SignInRequired(f"The {NAMES[marketplace]} connection changed. Sign in again.")
        return refreshed["accessToken"]
    finally:
        if not stored:
            try:
                await asyncio.to_thread(_release_refresh, marketplace, claim, connection_id=connection_id)
            except Exception:  # noqa: BLE001 - the claim runs out on its own
                log.warning("could not release the %s refresh claim", marketplace)


@marketplace_call("etsy")
async def etsy_api(
    method: str,
    path: str,
    *,
    expected_identity: tuple[str, str] | None = None,
    allow_not_found: bool = False,
    connection_id: str | None = None,
    **kwargs: Any,
) -> Any:
    """Call Etsy's API (``path`` under /v3/application/) through the relay.

    A 401 from Etsy means the call was refused before it ran, so it is sent once
    more with a refreshed token.
    """

    async def _check_identity() -> None:
        if expected_identity is None:
            return
        from anteroom.services.etsy_workspace import assert_identity

        await asyncio.to_thread(assert_identity, expected_identity, connection_id=connection_id)

    async def send(token: str):
        await _check_identity()
        for upload in (kwargs.get("files") or {}).values():
            handle = upload[1] if isinstance(upload, tuple) else None
            if handle is not None and hasattr(handle, "seek"):
                handle.seek(0)
        return await relay_request(
            method,
            f"/studio/etsy/v3/application/{path.lstrip('/')}",
            headers={"X-Etsy-Authorization": f"Bearer {token}"},
            **kwargs,
        )

    await _check_identity()
    token = await access_token("etsy", connection_id=connection_id)
    resp = await send(token)
    if resp.status_code == 401 and not relay_refused(resp):
        resp = await send(await access_token("etsy", rejected=token, connection_id=connection_id))
    await _check_identity()
    if relay_refused(resp):
        raise RelayError(RELAY_REFUSED, 401)
    if resp.status_code == 401:
        raise SignInRequired("Sign in to Etsy again.")
    if allow_not_found and resp.status_code == 404:
        return None
    resp.raise_for_status()
    # Deletes answer 204 with no body.
    return resp.json() if resp.content else {}


async def read_etsy_receipt(shop_id: str, receipt_id: str) -> dict:
    return await etsy_api("GET", f"shops/{shop_id}/receipts/{receipt_id}")


def _notify_sales(sale_ids: list[str], notes: dict[str, str] | None = None) -> None:
    from anteroom.database import SessionLocal
    from anteroom.desktop import notify
    from anteroom.models.conversation import Conversation
    from anteroom.models.marketplace_sale import MarketplaceSale

    notes = notes or {}
    with SessionLocal() as db:
        for sale in db.query(MarketplaceSale).filter(MarketplaceSale.id.in_(sale_ids)).all():
            conv = db.get(Conversation, sale.conversation_id) if sale.conversation_id else None
            title = conv.title if conv and conv.title else "An item"
            where = NAMES.get(sale.marketplace, sale.marketplace)
            extra = notes.get(sale.id) or "Open Anteroom to delist it elsewhere."
            notify(f"Sold on {where}: {title}. {extra}")


def _join_names(names: list[str]) -> str:
    labels = [NAMES.get(name, name) for name in names]
    if len(labels) <= 1:
        return labels[0] if labels else ""
    if len(labels) == 2:
        return f"{labels[0]} and {labels[1]}"
    return f"{', '.join(labels[:-1])}, and {labels[-1]}"


def _delist_sentence(done: list[str], failed: dict[str, str], stopped: list[str] | None = None) -> str:
    if stopped:
        # The sale changed or Delist the other marketplaces was turned off partway.
        text = f"Delisted from {_join_names(done)}. " if done else ""
        if failed:
            text += f"{_join_names(list(failed))} could not be delisted. "
        return text + f"{_join_names(stopped)} {'was' if len(stopped) == 1 else 'were'} left listed: the sale changed or automatic delisting was turned off."
    if done and not failed:
        return f"Delisted from {_join_names(done)}."
    if done:
        return f"Delisted from {_join_names(done)}. {_join_names(list(failed))} could not be delisted. You can delist it from the item."
    detail = next(iter(failed.values()), "The marketplace did not confirm the delete.")
    return f"Couldn't delist it elsewhere: {detail} You can delist it from the item."


def _run_in_session(session_factory, work, *args):
    with session_factory() as db:
        return work(db, *args)


async def _autodelist_db_step(session_factory, work, *args):
    from anteroom.database import in_worker_session, run_worker_db_step

    if session_factory is None:
        return await in_worker_session(work, *args)
    return await run_worker_db_step(_run_in_session, session_factory, work, *args)


async def autodelist_for_sales(sale_ids: list[str], *, session_factory=None) -> dict[str, str]:
    """Delist sold-out items or adjust multi-quantity stock after a sale when the seller opted in.

    The marketplace that sold is never delisted. Cancelled/refunded orders are never
    acted on, and multi-quantity items with remaining stock are never delisted: when
    ``sale_auto_adjust_quantity`` is enabled, remaining stock is decremented across
    live marketplaces (and relisted as a fresh single-quantity listing on Mercari
    when a Mercari sale leaves stock remaining).
    """
    from anteroom.services import sale_quantity_sync
    from anteroom.services.mac_workspace import account_shown
    from anteroom.services.user_settings import auto_adjust_quantity_enabled, autodelist_enabled

    do_delist = autodelist_enabled()
    do_adjust = do_delist and auto_adjust_quantity_enabled()
    # While the Mac's window shows the account, the account acts on its own copy of the sale.
    if not sale_ids or not do_delist or account_shown():
        return {}
    from anteroom.models.marketplace_sale import MarketplaceSale
    from anteroom.services.marketplace_delist import DelistError, delist
    from anteroom.services.sale_delist_followup import pin_first_delist

    def _classify_sales(db):
        from anteroom.services.sale_inventory import stocks_after_sales

        notes_local: dict[str, str] = {}
        groups_local: dict[str, list[str]] = {}
        order_local: list[str] = []
        adjust_local: list[tuple[str, int]] = []
        sales = db.query(MarketplaceSale).filter(MarketplaceSale.id.in_(sale_ids)).all()
        keys = [
            (sale.conversation_id, sale.marketplace, sale.listing_id)
            for sale in sales
            if sale.order_status in {"paid", "partially_refunded"} and sale.conversation_id
        ]
        stocks = stocks_after_sales(db, keys) if keys else {}
        for sale in sales:
            if sale.order_status not in {"paid", "partially_refunded"}:
                notes_local[sale.id] = "The order is cancelled, refunded, or awaiting cancellation review. Nothing was delisted."
                continue
            if not sale.conversation_id:
                notes_local[sale.id] = "Anteroom doesn't have this listing, so nothing else was delisted."
                continue
            stock = stocks[(sale.conversation_id, sale.marketplace, sale.listing_id)]
            if stock["status"] == "remaining" and type(stock.get("remaining")) is int and stock["remaining"] > 0:
                if do_adjust:
                    adjust_local.append((sale.id, int(stock["remaining"])))
                else:
                    notes_local[sale.id] = "Stock remains or could not be verified. Review quantities before delisting elsewhere."
                continue
            if stock["status"] != "sold_out":
                notes_local[sale.id] = "Stock remains or could not be verified. Review quantities before delisting elsewhere."
                continue
            if not do_delist:
                continue
            if sale.conversation_id not in groups_local:
                groups_local[sale.conversation_id] = []
                order_local.append(sale.conversation_id)
            groups_local[sale.conversation_id].append(sale.id)
        return notes_local, groups_local, order_local, adjust_local

    notes, groups, order, adjust_targets = await _autodelist_db_step(session_factory, _classify_sales)

    for sale_id, remaining in adjust_targets:
        try:
            adj = await sale_quantity_sync.adjust_quantities_for_sale(
                sale_id,
                remaining,
                session_factory=session_factory,
            )
            notes[sale_id] = str(adj.get("note") or "Updated remaining stock across marketplaces.")
        except Exception:  # noqa: BLE001 - sale is already recorded
            log.exception("could not adjust quantity after sale %s", sale_id)
            notes[sale_id] = "Couldn't adjust quantity on other marketplaces. Retry from the 60-day sale tracker."

    def _record_outcomes(db, sale_ids_group: list[str], conv_id_arg: str, live_targets_arg: dict, result_arg: dict) -> None:
        sale_quantity_sync.record_delist_outcomes(
            db,
            sale_ids=sale_ids_group,
            conv_id=conv_id_arg,
            live_targets=live_targets_arg,
            result=result_arg,
        )

    for conv_id in order:
        # The first delist runs the follow-up's guards: only the listings pinned for this sale,
        # and it stops when the sale changes or the seller turns the setting off.
        sale_id = groups[conv_id][0]
        try:
            live, targets = await _autodelist_db_step(session_factory, pin_first_delist, conv_id, groups[conv_id])
        except DelistError as exc:
            text = f"Couldn't delist it elsewhere: {exc}. You can delist it from the item."
        else:
            if not live:
                text = "It isn't listed anywhere else."
            elif not targets:
                text = "Nothing was delisted: it was listed again elsewhere after the sale. Check it on the item."
            else:
                from anteroom.services import cloud_sessions
                from anteroom.services.marketplace_delist import BROWSER_MARKETPLACES

                def _cloud_ready(db, target_names: tuple[str, ...]) -> set[str]:
                    return {
                        name for name in target_names
                        if name in BROWSER_MARKETPLACES and cloud_sessions.has_active_session(name, db)
                    }

                cloud_ready = await _autodelist_db_step(session_factory, _cloud_ready, tuple(targets))
                server_side = {
                    name: item for name, item in targets.items()
                    if name not in BROWSER_MARKETPLACES or name in cloud_ready
                }
                chrome_only = {
                    name: item for name, item in targets.items()
                    if name in BROWSER_MARKETPLACES and name not in cloud_ready
                }
                names = list(targets)
                combined_result: dict[str, dict] = {}
                last_error: str | None = None
                for group in (server_side, chrome_only):
                    if not group:
                        continue
                    group_names = list(group)
                    try:
                        group_res = await delist(conv_id, group_names, confirm=True, expected=group, sale_id=sale_id)
                    except DelistError as exc:
                        last_error = str(exc)
                        failed_map = {name: {"state": "failed", "error": str(exc)} for name in group_names}
                        await _autodelist_db_step(
                            session_factory, _record_outcomes, groups[conv_id], conv_id, dict(group), failed_map,
                        )
                        combined_result.update(failed_map)
                    else:
                        await _autodelist_db_step(
                            session_factory, _record_outcomes, groups[conv_id], conv_id, dict(group), group_res,
                        )
                        for name in group_names:
                            if name in group_res:
                                combined_result[name] = group_res[name]
                failed = {
                    name: str((combined_result.get(name) or {}).get("error") or "The marketplace did not confirm the delete.")
                    for name in names
                    if (combined_result.get(name) or {}).get("state") == "failed"
                }
                done = [name for name in names if (combined_result.get(name) or {}).get("state") == "deleted"]
                # A marketplace the delist stopped before is neither delisted nor failed.
                stopped = [name for name in names if name not in failed and name not in done]
                if not done and not stopped and last_error and len(failed) == len(names):
                    text = f"Couldn't delist it elsewhere: {last_error}. You can delist it from the item."
                else:
                    text = _delist_sentence(done, failed, stopped)
        for sale_id in groups[conv_id]:
            notes[sale_id] = text
    return notes


async def announce_sales(sale_ids: list[str], *, session_factory=None) -> None:
    """Tell the seller about new sales. Delist or adjust quantities only when they opted in."""
    from anteroom.services.user_settings import autodelist_enabled

    from anteroom.database import SessionLocal
    from anteroom.services.marketplace_inventory import read_after_sales

    notes: dict[str, str] = {}
    try:
        # What is left of a multi-unit item decides whether it is delisted or quantity-adjusted elsewhere.
        await read_after_sales(sale_ids, session_factory=session_factory or SessionLocal)
    except Exception:  # noqa: BLE001 - the sale is already recorded
        log.exception("could not read stock after a sale")
    try:
        notes = await autodelist_for_sales(sale_ids, session_factory=session_factory)
    except Exception:  # noqa: BLE001 - the sale is already recorded
        log.exception("could not delist or sync quantities after a sale")
        if autodelist_enabled():
            notes = {sale_id: "Couldn't sync other marketplaces. Check the 60-day sale tracker." for sale_id in sale_ids}
    if _on_web():
        return  # The banner is the Mac's. Hosted, it would only print the item's title into the server log.
    try:
        notify = partial(_notify_sales, sale_ids, notes)
        await asyncio.to_thread(notify)
    except Exception:  # noqa: BLE001 - a missed banner must not drop the recorded sale
        log.debug("could not show the sale notification", exc_info=True)


def _handler():
    from anteroom.database import SessionLocal
    from anteroom.services.relay_sales import handle_event

    record = partial(handle_event, session_factory=SessionLocal, read_etsy_receipt=read_etsy_receipt)

    async def handle(event: dict) -> None:
        created = await record(event)
        if created:
            await announce_sales(created)

    return handle


def start_listening() -> None:
    """Listen for sales while any account is connected. Call on the server loop.

    Hosted sales use hosted_sales_scheduler with a separate context per seller;
    this process-wide stream belongs only to the desktop.
    """
    if _on_web():
        return
    if get_marketplace_accounts():
        relay_client.start_stream(_handler())


def _sign_ins() -> dict[str, tuple[str | None, str | None]]:
    """Each marketplace's sign-in: the page to open while it is in progress, or why it ended."""
    with SessionLocal() as db:
        rows = db.scalars(select(MarketplaceSignIn).where(MarketplaceSignIn.user_id == _owner())).all()
    now, out = _now(), {}
    window = timedelta(seconds=SIGN_IN_ERROR_WINDOW_S)
    for row in rows:
        if row.finished_at is not None:
            if now - _aware(row.finished_at) <= window:
                out[row.marketplace] = (None, row.error)
        elif _aware(row.expires_at) <= now:
            # Nobody is watching it any more (the process that started it is gone).
            if now - _aware(row.expires_at) <= window:
                out[row.marketplace] = (None, f"The {NAMES.get(row.marketplace, row.marketplace)} sign-in expired. Try again.")
        else:
            out[row.marketplace] = (row.authorize_url, None)
    return out


def status() -> dict:
    """Blocking: reads the database. Call from a worker thread or a plain route."""
    accounts = get_marketplace_accounts()
    with SessionLocal() as db:
        marketplace_connections.sync_from_credentials(db, accounts=accounts)
    sign_ins = _sign_ins()
    out = {}
    for marketplace in MARKETPLACES:
        account = accounts.get(marketplace)
        authorize_url, error = sign_ins.get(marketplace, (None, None))
        out[marketplace] = {
            "connected": bool(account and not account.get("authError")),
            "label": account.get("label") if account else None,
            "connectedAt": account.get("connectedAt") if account else None,
            "pending": authorize_url is not None,
            "authorizeUrl": authorize_url,
            "error": error or (account.get("authError") if account else None),
        }
    relay = relay_client.stream_state() if not _on_web() else {"running": False, "connected": False, "lastError": None, "skippedEvent": None, "lastEventAt": None}
    return {"accounts": out, "relay": relay}
