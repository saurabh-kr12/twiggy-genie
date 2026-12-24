from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import get_current_user
from app.models import User
from app.schemas import MenuResponse, SearchRestaurantsResponse
from app.services.discovery import get_menu, search_restaurants

router = APIRouter(prefix="/api", tags=["commerce"])


@router.get("/restaurants", response_model=SearchRestaurantsResponse)
def list_restaurants(
    city: str | None = None,
    cuisine: str | None = None,
    query: str | None = None,
    veg_only: bool | None = None,
    max_price: int | None = Query(default=None, ge=1),
    ignore_budget: bool = False,
    min_rating: float | None = Query(default=None, ge=0.0, le=5.0),
    max_eta_minutes: int | None = Query(default=None, ge=1),
    min_spice_level: int | None = Query(default=None, ge=0, le=5),
    max_spice_level: int | None = Query(default=None, ge=0, le=5),
    only_open: bool = True,
    limit: int = Query(default=10, ge=1, le=50),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SearchRestaurantsResponse:
    try:
        return search_restaurants(
            db,
            user,
            city=city,
            cuisine=cuisine,
            query=query,
            veg_only=veg_only,
            max_price=max_price,
            ignore_budget=ignore_budget,
            min_rating=min_rating,
            max_eta_minutes=max_eta_minutes,
            min_spice_level=min_spice_level,
            max_spice_level=max_spice_level,
            only_open=only_open,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/restaurants/{restaurant_id}/menu", response_model=MenuResponse)
def restaurant_menu(
    restaurant_id: str,
    query: str | None = None,
    max_price: int | None = Query(default=None, ge=1),
    veg_only: bool | None = None,
    min_spice_level: int | None = Query(default=None, ge=0, le=5),
    max_spice_level: int | None = Query(default=None, ge=0, le=5),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MenuResponse:
    try:
        return get_menu(
            db,
            user,
            restaurant_id,
            query=query,
            max_price=max_price,
            veg_only=veg_only,
            min_spice_level=min_spice_level,
            max_spice_level=max_spice_level,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None