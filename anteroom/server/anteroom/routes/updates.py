from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from anteroom.database import in_worker_session
from anteroom.models.job import ACTIVE_JOB_STATUSES, Job
from anteroom.services import updates as update_service
from anteroom.services.chrome_bridge import ChromeBridgeError, install_bundled_extension, mark_extension_reload_pending
from anteroom.services.updates import UpdateBlocked

router = APIRouter(prefix="/api/updates", tags=["updates"])


def _cancel_leftover_jobs(db: Session) -> list[str]:
    jobs = db.query(Job).filter(Job.status.in_(ACTIVE_JOB_STATUSES)).all()
    cancelled: list[str] = []
    for job in jobs:
        job.status = "cancelled"
        job.current_step = None
        job.last_error = "Cancelled so Anteroom can update"
        cancelled.append(job.id)
    if jobs:
        db.commit()
    return cancelled


async def _after_app_replace(result: dict, cancelled_jobs: list[str]) -> dict:
    if result.get("updated"):
        generation = mark_extension_reload_pending()
        packaged = bool(result.get("packaged"))
        if not packaged:
            try:
                await asyncio.to_thread(install_bundled_extension)
            except ChromeBridgeError:
                pass
            from anteroom.services.extension_connection import request_extension_reload

            await request_extension_reload(generation)
        result["extension_reload"] = True
        update_service.schedule_restart(force=True)
        result["reloading"] = True
    if cancelled_jobs:
        result["cancelled_jobs"] = cancelled_jobs
    return result


@router.get("")
def update_status():
    return update_service.check_for_updates()


@router.post("/apply")
async def apply_update():
    try:
        result = await asyncio.to_thread(update_service.apply_update)
    except UpdateBlocked as exc:
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(500, str(exc)) from exc
    cancelled_jobs = await in_worker_session(_cancel_leftover_jobs) if result.get("updated") else []
    return await _after_app_replace(result, cancelled_jobs)


@router.get("/progress")
def update_progress():
    return update_service.update_progress()


@router.post("/download")
async def download_update():
    try:
        return await asyncio.to_thread(update_service.prepare_update)
    except UpdateBlocked as exc:
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(500, str(exc)) from exc


@router.post("/restart")
async def restart_with_update():
    if update_service.update_progress().get("status") != "downloaded":
        raise HTTPException(409, "Download the update before restarting to install it.")
    try:
        result = await asyncio.to_thread(update_service.install_prepared_update)
    except UpdateBlocked as exc:
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(500, str(exc)) from exc
    cancelled_jobs = await in_worker_session(_cancel_leftover_jobs) if result.get("updated") else []
    return await _after_app_replace(result, cancelled_jobs)


@router.post("/reinstall")
async def reinstall_app():
    try:
        result = await asyncio.to_thread(update_service.reinstall_app)
    except UpdateBlocked as exc:
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(500, str(exc)) from exc
    cancelled_jobs = await in_worker_session(_cancel_leftover_jobs) if result.get("updated") else []
    return await _after_app_replace(result, cancelled_jobs)


class InstallVersionRequest(BaseModel):
    tag: str
    snapshot: str | None = None


@router.get("/versions")
async def published_versions():
    return await asyncio.to_thread(update_service.list_versions)


@router.get("/versions/{tag}/plan")
async def version_plan(tag: str):
    try:
        return await asyncio.to_thread(update_service.version_plan, tag)
    except UpdateBlocked as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/versions/install")
async def install_version(payload: InstallVersionRequest):
    if not update_service.is_packaged():
        raise HTTPException(409, "Earlier versions can only be installed in the Mac app.")
    try:
        plan = await asyncio.to_thread(update_service.version_plan, payload.tag)
    except UpdateBlocked as exc:
        raise HTTPException(409, str(exc)) from exc
    if plan.get("action") == "blocked":
        raise HTTPException(409, plan.get("reason") or "That version cannot be installed.")
    cancelled_jobs = await in_worker_session(_cancel_leftover_jobs)
    try:
        result = await asyncio.to_thread(update_service.install_version, payload.tag, payload.snapshot)
    except UpdateBlocked as exc:
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(500, str(exc)) from exc
    return await _after_app_replace(result, cancelled_jobs)
