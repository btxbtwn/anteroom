"""Move this Mac's listings, photos, settings and keys into the seller's account.

Runs on the Mac, which holds the database, the photo files and the Keychain.
It signs in to the account with the seller's email and password, sends the
records table by table to the hosted import routes, then the photos, settings
and keys. Every step can run again: the account keeps what it already has, so
an interrupted move resumes instead of duplicating anything. The local data is
left in place as a backup; only the Mac's automations pause, so price drops
and scheduled edits run once, from the account.
"""
from __future__ import annotations

import json
import math
import threading
import time
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from anteroom.config import DATA_DIR, HOSTED_URL
from anteroom.services.hosted_limits import BODY_RECEIVE_SECONDS
from anteroom.services.hosted_photos import MAX_SIDE as HOSTED_PHOTO_SIDE

BATCH_ROWS = 200
BATCH_BYTES = 2 * 1024 * 1024
MARKER = Path(DATA_DIR) / "account-move.json"
# Wait at least as long as a concurrent same-seller body read (plus normalization
# and wait headroom) if another session holds the per-seller upload slot.
PHOTO_RATE_LIMIT_BUDGET_SECONDS = BODY_RECEIVE_SECONDS + 20.0

_lock = threading.Lock()
_progress: dict = {"state": "idle"}


def _retry_after_seconds(response: httpx.Response, default: float = 5.0) -> float:
    raw = response.headers.get("Retry-After")
    if raw is not None:
        try:
            parsed = float(raw)
        except ValueError:
            parsed = 0.0
        if math.isfinite(parsed) and parsed > 0:
            return min(max(parsed, 0.5), 10.0)
    return default


class MoveError(Exception):
    """A failure the seller can act on; the message is shown as is."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


SIGN_IN_ERRORS = {
    "invalid_credentials": "That email and password don’t match. Try again, or reset your password on the web.",
    "email_not_confirmed": "Confirm your email first, using the link we sent you.",
    "over_request_rate_limit": "Too many attempts. Wait a minute and try again.",
}


def _json_value(value):
    if isinstance(value, datetime):
        return (value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


def serialize(row) -> dict:
    return {name: _json_value(value) for name, value in row._mapping.items()}


def _vendoo_label_names() -> dict[str, str]:
    """Read the catalog saved by Macs that used the old Vendoo importer."""
    try:
        catalog = json.loads((Path(DATA_DIR) / "vendoo-label-catalog.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(catalog, dict):
        return {}
    names = catalog.get("by_id", catalog)
    if not isinstance(names, dict):
        return {}
    return {key: name.strip() for key, name in names.items() if isinstance(name, str) and name.strip()}


def _carry_vendoo_labels(record: dict, labels: object, names: dict[str, str]) -> None:
    from anteroom.services.vendoo_import import parse_notes

    if not isinstance(labels, list) or not labels:
        return
    notes = parse_notes(record.get("notes"))
    # An explicit empty field is a seller edit and must survive the move.
    if not notes.get("vendooItemId") or "vendooLabels" in notes:
        return
    recovered = []
    for value in labels:
        if not isinstance(value, str) or not (label := value.strip()):
            continue
        # Legacy revisions store IDs and names together. Only the catalog
        # identifies a value as an ID; keep unmapped values as saved.
        recovered.append(names.get(label, label))
    if recovered:
        notes["vendooLabels"] = ", ".join(dict.fromkeys(recovered))
        record["notes"] = json.dumps(notes)


def batches(connection, table):
    """Rows of one table as JSON-ready dicts, in batches bounded by count and size."""
    order = list(table.primary_key.columns)
    query = select(table)
    names = {}
    if table.name == "conversations":
        from anteroom.models.listing import Listing, ListingRevision

        names = _vendoo_label_names()
        notes = table.c.notes
        query = (
            select(table, ListingRevision.listing_json["labels"].label("revision_labels"))
            .outerjoin(Listing, (Listing.conversation_id == table.c.id)
                       & (Listing.user_id == table.c.user_id)
                       & notes.contains("vendooItemId") & ~notes.contains('"vendooLabels"'))
            .outerjoin(ListingRevision, (ListingRevision.id == Listing.current_revision_id)
                       & (ListingRevision.conversation_id == Listing.conversation_id)
                       & (ListingRevision.user_id == Listing.user_id))
        )
    batch, size = [], 0
    for row in connection.execute(query.order_by(*order)):
        record = serialize(row)
        _carry_vendoo_labels(record, record.pop("revision_labels", None), names)
        weight = len(json.dumps(record, default=str))
        if batch and (len(batch) >= BATCH_ROWS or size + weight > BATCH_BYTES):
            yield batch
            batch, size = [], 0
        batch.append(record)
        size += weight
    if batch:
        yield batch


class Account:
    """An authenticated client for the hosted API, refreshing its session as needed."""

    def __init__(self, base_url: str, client: httpx.Client | None = None):
        self.base_url = base_url
        self.http = client or httpx.Client(timeout=60, follow_redirects=False)
        self.config: dict = {}
        self.session: dict = {}
        # Photos upload from several threads; one of them refreshes the session.
        self._refreshing = threading.Lock()

    def sign_in(self, email: str, password: str) -> dict:
        try:
            response = self.http.get(f"{self.base_url}/api/auth-config")
        except Exception:  # noqa: BLE001 - offline, DNS, or the sandbox's outbound block
            raise MoveError("Could not reach your account. Check your connection and try again.") from None
        if response.status_code != 200:
            raise MoveError("Could not reach your account. Check your connection and try again.")
        self.config = response.json()
        if not self.config.get("supabase_url") or not self.config.get("publishable_key"):
            raise MoveError("Your account is not ready for sign-in yet. Try again later.")
        self._token({"email": email, "password": password}, "password")
        return self.session["user"]

    def _token(self, body: dict, grant: str) -> None:
        try:
            response = self.http.post(f"{self.config['supabase_url'].rstrip('/')}/auth/v1/token",
                                      params={"grant_type": grant}, json=body,
                                      headers={"apikey": self.config["publishable_key"]})
        except Exception:  # noqa: BLE001 - offline, DNS, or the sandbox's outbound block
            raise MoveError("Could not reach sign-in. Check your connection and try again.") from None
        if response.status_code != 200:
            try:
                code = response.json().get("error_code") or response.json().get("code")
            except ValueError:
                code = None
            raise MoveError(SIGN_IN_ERRORS.get(str(code), "Could not sign in. Please try again."))
        payload = response.json()
        self.session = {"access_token": payload["access_token"], "refresh_token": payload["refresh_token"],
                        "expires_at": time.time() + int(payload.get("expires_in", 3600)),
                        "user": {"id": payload["user"]["id"], "email": payload["user"].get("email")}}

    def request(
        self,
        method: str,
        path: str,
        *,
        rate_limit_budget: float | None = None,
        **kwargs,
    ) -> httpx.Response:
        extra_headers = kwargs.pop("headers", {})
        attempt = 0
        rate_limit_started = time.monotonic()
        rate_limit_waited = 0.0
        while True:
            with self._refreshing:
                if self.session["expires_at"] - time.time() < 120:
                    self._token({"refresh_token": self.session["refresh_token"]}, "refresh_token")
            headers = {"Authorization": f"Bearer {self.session['access_token']}", **extra_headers}
            try:
                response = self.http.request(method, f"{self.base_url}{path}", headers=headers, **kwargs)
            except httpx.HTTPError:
                if attempt >= 2:
                    raise MoveError("Lost the connection to your account. Run the move again to pick up where it stopped.") from None
                time.sleep(2 ** attempt)
                attempt += 1
                continue
            if response.status_code == 429 and rate_limit_budget is not None:
                elapsed = max(time.monotonic() - rate_limit_started, rate_limit_waited)
                remaining = rate_limit_budget - elapsed
                if remaining > 0:
                    delay = min(_retry_after_seconds(response), remaining)
                    time.sleep(delay)
                    rate_limit_waited += delay
                    continue
            elif response.status_code in {429, 502, 503, 504} and attempt < 2:
                time.sleep(2 ** attempt)
                attempt += 1
                continue
            if response.status_code >= 400:
                try:
                    detail = response.json().get("detail")
                except ValueError:
                    detail = None
                raise MoveError(detail if isinstance(detail, str) else "Your account could not take this step. Run the move again to retry.",
                                status=response.status_code)
            return response


def _source():
    from anteroom.database import engine
    return engine


def local_summary() -> dict:
    from anteroom.models.conversation import Conversation, Photo
    with Session(_source()) as db:
        return {"listings": db.scalar(select(func.count()).select_from(Conversation)) or 0,
                "photos": db.scalar(select(func.count()).select_from(Photo)) or 0}


def moved() -> dict | None:
    try:
        marker = json.loads(MARKER.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return marker if isinstance(marker, dict) else None


def status() -> dict:
    with _lock:
        progress = dict(_progress)
    return {"hosted_url": HOSTED_URL, "moved": moved(), **local_summary(), "progress": progress}


def _set(**values) -> None:
    with _lock:
        _progress.update(values)


def start(email: str, password: str, account: Account | None = None) -> bool:
    """Begin a move in the background; False when one is already running."""
    with _lock:
        if _progress.get("state") == "running":
            return False
        _progress.clear()
        _progress.update({"state": "running", "step": "Signing in…", "done": 0, "total": 0})
    worker = threading.Thread(target=_run, args=(email, password, account), daemon=True, name="account-move")
    worker.start()
    return True


def _run(email: str, password: str, account: Account | None) -> None:
    try:
        result = move(email, password, account or Account(HOSTED_URL))
    except MoveError as error:
        _set(state="failed", error=str(error))
    except Exception as error:  # noqa: BLE001 - shown as a retry prompt, logged for diagnosis
        print(f"account move failed: {error!r}", flush=True)
        _set(state="failed", error="The move stopped unexpectedly. Run it again to pick up where it stopped.")
    else:
        _set(state="done", step="Done", result=result)


def move(email: str, password: str, account: Account, source=None, photos=None) -> dict:
    from anteroom.database import Base, load_models
    from anteroom.services.account_import import SECRET_SLOTS
    from anteroom.services.user_settings import read_settings

    user = account.sign_in(email, password)
    tables = account.request("GET", "/api/account-import").json()["tables"]
    load_models()
    local = {table.name: table for table in Base.metadata.sorted_tables if "user_id" in table.c}
    names = [name for name in tables if name in local]
    source = source or _source()
    with source.connect() as connection:
        total = sum(connection.scalar(select(func.count()).select_from(local[name])) or 0 for name in names)
        _set(step="Copying listings and history…", done=0, total=total)
        copied = 0
        for name in names:
            for batch in batches(connection, local[name]):
                account.request("POST", "/api/account-import/rows", json={"table": name, "rows": batch})
                copied += len(batch)
                _set(done=copied)
    from anteroom.services.photo_store import photo_store
    photos = _move_photos(account, source, photos or photo_store())
    _set(step="Copying settings and keys…")
    settings = account.request("PUT", "/api/account-import/settings", json=read_settings()).json()["added"]
    keys = local_secrets(SECRET_SLOTS)
    saved = account.request("PUT", "/api/account-import/secrets", json=keys).json()["saved"] if keys else []
    account.request("POST", "/api/account-import/finish")
    paused = _pause_local_automations(source)
    result = {"records": copied, "photos": photos["copied"], "missing_photos": photos["missing"],
              "refused_photos": photos["refused"],
              "settings": len(settings), "keys": saved, "paused_automations": paused}
    MARKER.parent.mkdir(parents=True, exist_ok=True)
    MARKER.write_text(json.dumps({"user_id": user["id"], "email": user.get("email"),
                                  "moved_at": datetime.now(UTC).isoformat(), **result}), encoding="utf-8")
    return result


def local_secrets(slots) -> dict:
    """This Mac's provider keys and sign-ins, read from its Keychain."""
    from anteroom.services import keychain
    return {slot: value for slot in sorted(slots) if (value := keychain.read_slot(slot))}


PHOTO_UPLOADS = 4
PHOTO_SIDE = HOSTED_PHOTO_SIDE


def shrink(data: bytes) -> bytes:
    """A web-sized JPEG of a photo, the size the account stores, so uploads stay small.

    A file this Mac cannot read goes as it is; the account decides whether to take it.
    """
    import io
    import warnings

    from PIL import Image, ImageOps
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as image:
                image.draft("RGB", (PHOTO_SIDE, PHOTO_SIDE))
                image = ImageOps.exif_transpose(image)
                image.thumbnail((PHOTO_SIDE, PHOTO_SIDE))
                rgba = image.convert("RGBA")
                flat = Image.new("RGB", rgba.size, "white")
                flat.paste(rgba, mask=rgba.getchannel("A"))
                output = io.BytesIO()
                flat.save(output, format="JPEG", quality=95)
                return output.getvalue()
    except Exception:  # noqa: BLE001 - unreadable here; let the account judge it
        return data


def _move_photos(account: Account, source, store) -> dict:
    from concurrent.futures import ThreadPoolExecutor

    from anteroom.models.conversation import Photo
    pending = account.request("GET", "/api/account-import/photos").json()
    work = []
    with Session(source) as db:
        for item in pending:
            photo = db.get(Photo, str(item["id"]))
            for field in item["fields"]:
                key = None if photo is None else (photo.stored_filename if field == "stored" else photo.source_filename)
                work.append((item["id"], field, key))
    _set(step="Copying photos…", done=0, total=len(work))
    counts = {"copied": 0, "missing": 0, "refused": 0}
    lock = threading.Lock()
    # Resize photos concurrently across workers, but send one upload POST at a
    # time so sibling workers do not contend on the server's per-seller upload slot.
    upload_lock = threading.Lock()

    def upload(task) -> str:
        photo_id, field, key = task
        if not key or not store.exists(key):
            return "missing"
        payload = shrink(store.read(key))
        try:
            with upload_lock:
                account.request(
                    "POST",
                    f"/api/account-import/photos/{photo_id}/{field}",
                    content=payload,
                    headers={"Content-Type": "application/octet-stream"},
                    rate_limit_budget=PHOTO_RATE_LIMIT_BUDGET_SECONDS,
                )
        except MoveError as error:
            # One photo the account cannot take must not stop the whole move.
            if error.status in {413, 422}:
                return "refused"
            raise
        return "copied"

    with ThreadPoolExecutor(max_workers=PHOTO_UPLOADS, thread_name_prefix="account-move-photo") as pool:
        for outcome in pool.map(upload, work):
            with lock:
                counts[outcome] += 1
                _set(done=sum(counts.values()))
    return counts


def _pause_local_automations(source) -> int:
    """The account runs them now; running them here too would apply each change twice."""
    from anteroom.models.automation import Automation
    from anteroom.models.promotion_automation import PromotionAutomation
    with Session(source) as db:
        active = db.scalars(select(Automation).where(Automation.status == "active")).all()
        promotions = db.scalars(select(PromotionAutomation).where(PromotionAutomation.enabled.is_(True))).all()
        for automation in active:
            automation.status = "paused"
        for promotion in promotions:
            promotion.enabled = False
            promotion.paused_at = None
            promotion.pause_code = "account_move"
        db.commit()
        return len(active) + len(promotions)
