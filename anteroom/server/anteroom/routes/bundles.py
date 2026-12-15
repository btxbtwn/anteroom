"""Bundle draft listings."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from anteroom.database import get_db
from anteroom.services import bundles

router = APIRouter(prefix="/api/bundles", tags=["bundles"])


def _run(work):
    try:
        return work()
    except bundles.BundleError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@router.post("")
def create_bundle(body: bundles.BundleCreate, db: Session = Depends(get_db, scope="function")):
    return _run(lambda: bundles.create_bundle(db, body))


@router.get("/{bundle_id}")
def get_bundle(bundle_id: str, db: Session = Depends(get_db, scope="function")):
    return _run(lambda: bundles.bundle_view(db, bundle_id))


@router.post("/{bundle_id}/unbundle")
def unbundle(bundle_id: str, body: bundles.UnbundleRequest, db: Session = Depends(get_db, scope="function")):
    return _run(lambda: bundles.unbundle(db, bundle_id, body))
