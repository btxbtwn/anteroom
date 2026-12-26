"""Local financial editing, reporting and exports. Never calls a marketplace."""
from datetime import UTC, date, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from anteroom.database import get_db
from anteroom.services import ledger_exports, sale_returns, sales_ledger

router = APIRouter(prefix="/api/sales-ledger", tags=["sales-ledger"])


def _run(operation):
    try:
        return operation()
    except sales_ledger.LedgerError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@router.get("")
def records(response: Response, start: date, end: date, marketplace: str | None = None, conversation_id: str | None = None,
            page: int = Query(1, ge=1), q: str = "", attention: str = "all", sort: str = "newest",
            timezone: str = Query("UTC", max_length=100), db: Session = Depends(get_db, scope="function")):
    response.headers["Cache-Control"] = "no-store"
    return _run(lambda: sales_ledger.list_sales(db, start, end, marketplace, conversation_id, page, q, attention, sort, tz_name=timezone))


# The hosted app answers GET /api/sales-ledger here, ahead of ``router``. The
# whole ledger reads every sale and item, and every open screen asks again
# after each change, so it is a snapshot kept per seller
# (hosted_read_snapshots): a repeat with nothing changed costs a version check.
# One item's sales stay a direct read. The Mac reads its own database.
hosted_router = APIRouter(prefix="/api/sales-ledger", tags=["sales-ledger"])


@hosted_router.get("")
async def hosted_records(request: Request, response: Response, start: date, end: date, marketplace: str | None = None,
                         conversation_id: str | None = None, page: int = Query(1, ge=1), q: str = "",
                         attention: str = "all", sort: str = "newest", timezone: str = Query("UTC", max_length=100)):
    from anteroom.services.hosted_database import in_seller_session

    response.headers["Cache-Control"] = "no-store"

    def load(db):
        return _run(lambda: sales_ledger.list_sales(db, start, end, marketplace, conversation_id, page, q, attention, sort,
                                                    tz_name=timezone, release=True))

    if conversation_id is not None:
        return await in_seller_session(request, load)
    # The kind of each answer stays in the name; the search text is never logged.
    return await request.app.state.seller_reads.read_response(
        request, f"ledger:{start}:{end}:{marketplace}:{page}:{attention}:{sort}:{timezone}:{q}", load,
    )


@router.get("/export/sales.csv")
def export_sales(start: date, end: date, marketplace: str | None = None, conversation_id: str | None = None,
                 q: str = "", attention: str = "all", sort: str = "newest",
                 timezone: str = Query("UTC", max_length=100),
                 db: Session = Depends(get_db, scope="request")):
    records = _run(lambda: sales_ledger.sale_records(db, start, end, marketplace, conversation_id, q, attention, sort, tz_name=timezone))
    return _download(ledger_exports.sales_csv(records), "sales")


@router.get("/export/inventory.csv")
def export_inventory(db: Session = Depends(get_db, scope="request")):
    return _download(ledger_exports.inventory_csv(db), "inventory")


def _download(chunks, kind):
    filename = f"anteroom-{kind}-{datetime.now(UTC):%Y-%m-%d}.csv"
    return StreamingResponse(chunks, media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store",
    })


@router.get("/{sale_id}")
def record(sale_id: str, response: Response, db: Session = Depends(get_db, scope="function")):
    response.headers["Cache-Control"] = "no-store"
    return _run(lambda: sales_ledger.get_sale(db, sale_id))


@router.post("/{sale_id}/return")
def record_return(sale_id: str, body: sale_returns.ReturnInput, response: Response,
                  db: Session = Depends(get_db, scope="function")):
    response.headers["Cache-Control"] = "no-store"
    return _run(lambda: sale_returns.record_return(db, sale_id, body))


@router.put("/{sale_id}/financials")
def save_financials(sale_id: str, body: sales_ledger.FinancialSave, response: Response,
                    timezone: str = Query("UTC", max_length=100), db: Session = Depends(get_db, scope="function")):
    response.headers["Cache-Control"] = "no-store"
    return _run(lambda: sales_ledger.save_financials(db, sale_id, body, tz_name=timezone))


@router.delete("/{sale_id}")
def delete_sale(sale_id: str, expected_revision: int = Query(ge=0), db: Session = Depends(get_db, scope="function")):
    """Delete a sale the seller recorded by mistake. Marketplace-reported sales are refused."""
    return _run(lambda: sales_ledger.delete_seller_sale(db, sale_id, expected_revision))
