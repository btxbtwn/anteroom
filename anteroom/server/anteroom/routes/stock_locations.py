from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from anteroom.database import get_db
from anteroom.services import stock_locations

router = APIRouter(prefix="/api/stock-locations", tags=["stock-locations"])


class StockLocationRow(BaseModel):
    id: str
    name: str
    postal_code: str
    items: int
    """How many items are stocked here."""


class StockLocationsResponse(BaseModel):
    locations: list[StockLocationRow]


class StockLocationInput(BaseModel):
    name: str = Field(max_length=200)
    postal_code: str = Field(max_length=20)


def _response(db: Session) -> StockLocationsResponse:
    counts = stock_locations.item_counts(db)
    return StockLocationsResponse(locations=[
        StockLocationRow(id=row.id, name=row.name, postal_code=row.postal_code, items=counts.get(row.id, 0))
        for row in stock_locations.list_locations(db)
    ])


@router.get("", response_model=StockLocationsResponse)
def list_stock_locations(db: Session = Depends(get_db, scope="function")):
    return _response(db)


@router.post("", response_model=StockLocationsResponse)
def create_stock_location(body: StockLocationInput, db: Session = Depends(get_db, scope="function")):
    try:
        stock_locations.create_location(db, body.name, body.postal_code)
    except stock_locations.StockLocationError as error:
        raise HTTPException(422, str(error)) from error
    return _response(db)


@router.patch("/{location_id}", response_model=StockLocationsResponse)
def update_stock_location(location_id: str, body: StockLocationInput, db: Session = Depends(get_db, scope="function")):
    location = stock_locations.get_location(db, location_id)
    if location is None:
        raise HTTPException(404, "Location not found")
    try:
        stock_locations.update_location(db, location, body.name, body.postal_code)
    except stock_locations.StockLocationError as error:
        raise HTTPException(422, str(error)) from error
    return _response(db)


@router.delete("/{location_id}", response_model=StockLocationsResponse)
def delete_stock_location(location_id: str, db: Session = Depends(get_db, scope="function")):
    location = stock_locations.get_location(db, location_id)
    if location is None:
        raise HTTPException(404, "Location not found")
    stock_locations.delete_location(db, location)
    return _response(db)
