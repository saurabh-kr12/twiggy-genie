"""Order preview, atomic placement, timestamp-derived tracking, and cancellation."""
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Order, Restaurant, User
from app.schemas import (
    CancelOrderResponse,
    OrderItemSnapshot,
    OrderResponse,
    PreviewOrderResponse,
)
from app.services.cart import build_cart_response, load_user_cart
from app.services.confirmations import (
    HIGH_VALUE_THRESHOLD,
    claim_confirmation,
    compute_cart_hash,
    issue_confirmation,
)
from app.services.errors import CommerceError
from app.services.eta import calculate_eta_minutes
from app.services.guardrails import is_dish_allowed
from app.services.lifecycle import can_cancel_order, derive_order_status

_EMPTY_CART_SENTINEL_HASH = "__empty_cart__"


def _validate_cart_ready_for_order(db: Session, user: User, cart) -> Restaurant:
    """Re-verify restaurant open state and diet/allergen safety on every item in the cart."""
    rest = db.get(Restaurant, cart.restaurant_id) if cart.restaurant_id else None
    if rest is None:
        raise CommerceError("restaurant_not_found", "restaurant in cart no longer exists")
    if not rest.is_open:
        raise CommerceError(
            "restaurant_closed",
            f"{rest.name} ({rest.id}) is currently closed and cannot take orders.",
            status_code=400,
        )
    for item in cart.items:
        allowed, reason = is_dish_allowed(user, item.dish)
        if not allowed:
            raise CommerceError(
                "dish_not_allowed",
                f"Cart contains unsafe item {item.dish.name} ({item.dish.id}): {reason}. "
                "Remove it before ordering.",
                status_code=400,
            )
    return rest


def _order_to_response(
    db: Session,
    order: Order,
    *,
    now: datetime | None = None,
    sim_speed: float | None = None,
) -> OrderResponse:
    speed = settings.sim_speed if sim_speed is None else sim_speed
    status = derive_order_status(
        order.placed_at, order.eta_minutes, order.cancelled_at, now=now, sim_speed=speed
    )
    cancellable, _ = can_cancel_order(
        order.placed_at, order.eta_minutes, order.cancelled_at, now=now, sim_speed=speed
    )
    rest = db.get(Restaurant, order.restaurant_id)
    return OrderResponse(
        id=order.id,
        restaurant_id=order.restaurant_id,
        restaurant_name=rest.name if rest else order.restaurant_id,
        status=status,
        items=[OrderItemSnapshot(**item) for item in order.items_snapshot],
        total_amount=order.total_amount,
        delivery_address=order.delivery_address,
        delivery_lat=order.delivery_lat,
        delivery_lng=order.delivery_lng,
        eta_minutes=order.eta_minutes,
        placed_at=order.placed_at,
        cancelled_at=order.cancelled_at,
        can_cancel=cancellable,
    )


def preview_order(
    db: Session,
    user: User,
    *,
    now: datetime | None = None,
) -> PreviewOrderResponse:
    """Validate cart, calculate ETA/total, and issue a single-use confirmation_id."""
    cart = load_user_cart(db, user.id)
    if cart is None or not cart.items:
        raise CommerceError(
            "empty_cart",
            "Your cart is empty; add at least one dish before previewing an order.",
        )

    rest = _validate_cart_ready_for_order(db, user, cart)
    cart_view = build_cart_response(db, user, cart)
    cart_hash = compute_cart_hash(
        rest.id, [(item.dish_id, item.quantity) for item in cart.items]
    )

    confirmation = issue_confirmation(
        db,
        user_id=user.id,
        restaurant_id=rest.id,
        cart_hash=cart_hash,
        total_amount=cart_view.total_amount,
        now=now,
    )
    db.commit()

    over_budget = cart_view.total_amount > user.budget
    budget_note = (
        f"Note: order total Rs {cart_view.total_amount} exceeds your default profile budget "
        f"of Rs {user.budget}."
        if over_budget
        else None
    )
    high_value_note = (
        f"High-value order (above Rs {HIGH_VALUE_THRESHOLD}): ask the user to confirm a second "
        "time, then pass acknowledge_high_value=true to place_order."
        if confirmation.requires_high_value_ack
        else None
    )

    return PreviewOrderResponse(
        confirmation_id=confirmation.id,
        expires_at=confirmation.expires_at,
        restaurant_id=rest.id,
        restaurant_name=rest.name,
        delivery_address=user.address,
        items=cart_view.items,
        total_amount=cart_view.total_amount,
        eta_minutes=cart_view.eta_minutes or 0,
        user_budget=user.budget,
        over_budget=over_budget,
        budget_note=budget_note,
        requires_high_value_ack=confirmation.requires_high_value_ack,
        high_value_note=high_value_note,
    )


def place_order(
    db: Session,
    user: User,
    *,
    confirmation_id: str,
    acknowledge_high_value: bool = False,
    now: datetime | None = None,
    sim_speed: float | None = None,
) -> OrderResponse:
    """Atomically claim confirmation_id, insert Order snapshot, and clear cart in ONE transaction."""
    now = now or datetime.now(timezone.utc)
    cart = load_user_cart(db, user.id)

    if cart is None or not cart.items:
        claim_confirmation(
            db,
            confirmation_id,
            user.id,
            _EMPTY_CART_SENTINEL_HASH,
            acknowledge_high_value=acknowledge_high_value,
            now=now,
        )
        raise CommerceError("empty_cart", "Your cart is empty.")

    rest = _validate_cart_ready_for_order(db, user, cart)
    current_hash = compute_cart_hash(
        rest.id, [(item.dish_id, item.quantity) for item in cart.items]
    )

    claim_confirmation(
        db,
        confirmation_id,
        user.id,
        current_hash,
        acknowledge_high_value=acknowledge_high_value,
        now=now,
    )

    snapshot: list[dict] = []
    total_amount = 0
    max_prep = 0
    for item in sorted(cart.items, key=lambda ci: ci.dish_id):
        dish = item.dish
        line_total = dish.price * item.quantity
        total_amount += line_total
        max_prep = max(max_prep, dish.prep_minutes)
        snapshot.append(
            {
                "dish_id": dish.id,
                "name": dish.name,
                "unit_price": dish.price,
                "quantity": item.quantity,
                "line_total": line_total,
                "veg_type": dish.veg_type,
                "allergens": list(dish.allergens),
            }
        )

    eta_minutes = calculate_eta_minutes(rest.lat, rest.lng, user.lat, user.lng, max_prep)
    order = Order(
        user_id=user.id,
        restaurant_id=rest.id,
        confirmation_id=confirmation_id,
        items_snapshot=snapshot,
        total_amount=total_amount,
        delivery_address=user.address,
        delivery_lat=user.lat,
        delivery_lng=user.lng,
        eta_minutes=eta_minutes,
        placed_at=now,
        cancelled_at=None,
    )
    db.add(order)

    for item in list(cart.items):
        cart.items.remove(item)
        db.delete(item)
    cart.restaurant_id = None

    db.commit()
    db.refresh(order)
    return _order_to_response(db, order, now=now, sim_speed=sim_speed)


def list_orders(
    db: Session,
    user: User,
    *,
    limit: int = 20,
    now: datetime | None = None,
    sim_speed: float | None = None,
) -> list[OrderResponse]:
    stmt = (
        select(Order)
        .where(Order.user_id == user.id)
        .order_by(Order.placed_at.desc())
        .limit(max(1, min(limit, 50)))
    )
    orders = db.scalars(stmt).all()
    return [_order_to_response(db, o, now=now, sim_speed=sim_speed) for o in orders]


def track_order(
    db: Session,
    user: User,
    order_id: str,
    *,
    now: datetime | None = None,
    sim_speed: float | None = None,
) -> OrderResponse:
    order = db.scalar(
        select(Order).where(Order.id == order_id, Order.user_id == user.id)
    )
    if order is None:
        raise LookupError(f"order '{order_id}' not found")
    return _order_to_response(db, order, now=now, sim_speed=sim_speed)


def cancel_order(
    db: Session,
    user: User,
    order_id: str,
    *,
    now: datetime | None = None,
    sim_speed: float | None = None,
) -> CancelOrderResponse:
    now = now or datetime.now(timezone.utc)
    speed = settings.sim_speed if sim_speed is None else sim_speed

    order = db.scalar(
        select(Order).where(Order.id == order_id, Order.user_id == user.id)
    )
    if order is None:
        raise LookupError(f"order '{order_id}' not found")

    ok, reason = can_cancel_order(
        order.placed_at, order.eta_minutes, order.cancelled_at, now=now, sim_speed=speed
    )
    if not ok:
        raise CommerceError("cannot_cancel", reason or "order cannot be cancelled", status_code=409)

    order.cancelled_at = now
    db.commit()
    db.refresh(order)
    return CancelOrderResponse(
        id=order.id,
        status="CANCELLED",
        cancelled_at=order.cancelled_at,
        message=f"Order {order.id} has been cancelled.",
    )