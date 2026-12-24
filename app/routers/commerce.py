from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import get_current_user
from app.models import User
from app.schemas import (
    AddToCartRequest,
    CancelOrderResponse,
    CartResponse,
    MenuResponse,
    OrderResponse,
    PlaceOrderRequest,
    PreviewOrderResponse,
    SearchRestaurantsResponse,
)
from app.services.cart import add_to_cart, view_cart
from app.services.confirmations import ConfirmationError
from app.services.discovery import get_menu, search_restaurants
from app.services.errors import CommerceError
from app.services.orders import (
    cancel_order,
    list_orders,
    place_order,
    preview_order,
    track_order,
)

router = APIRouter(prefix="/api", tags=["commerce"])


def _raise_commerce_http(exc: CommerceError) -> None:
    raise HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": exc.message},
    ) from None


def _raise_confirmation_http(exc: ConfirmationError) -> None:
    detail: dict = {"code": exc.code, "message": exc.message}
    if exc.order_id is not None:
        detail["order_id"] = exc.order_id
    status_code = 409 if exc.code in {"already_used", "cart_changed"} else 400
    raise HTTPException(status_code=status_code, detail=detail) from None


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


@router.get("/cart", response_model=CartResponse)
def get_cart(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartResponse:
    return view_cart(db, user)


@router.post("/cart/items", response_model=CartResponse)
def mutate_cart(
    req: AddToCartRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartResponse:
    try:
        return add_to_cart(
            db,
            user,
            dish_id=req.dish_id,
            quantity=req.quantity,
            mode=req.mode,
            clear_cart=req.clear_cart,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except CommerceError as exc:
        _raise_commerce_http(exc)


@router.post("/orders/preview", response_model=PreviewOrderResponse)
def create_order_preview(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PreviewOrderResponse:
    try:
        return preview_order(db, user)
    except CommerceError as exc:
        _raise_commerce_http(exc)


@router.post("/orders", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
def create_order(
    req: PlaceOrderRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderResponse:
    try:
        return place_order(
            db,
            user,
            confirmation_id=req.confirmation_id,
            acknowledge_high_value=req.acknowledge_high_value,
        )
    except ConfirmationError as exc:
        _raise_confirmation_http(exc)
    except CommerceError as exc:
        _raise_commerce_http(exc)


@router.get("/orders", response_model=list[OrderResponse])
def get_orders(
    limit: int = Query(default=20, ge=1, le=50),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[OrderResponse]:
    return list_orders(db, user, limit=limit)


@router.get("/orders/{order_id}", response_model=OrderResponse)
def get_order_status(
    order_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderResponse:
    try:
        return track_order(db, user, order_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None


@router.post("/orders/{order_id}/cancel", response_model=CancelOrderResponse)
def cancel_user_order(
    order_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CancelOrderResponse:
    try:
        return cancel_order(db, user, order_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except CommerceError as exc:
        _raise_commerce_http(exc)