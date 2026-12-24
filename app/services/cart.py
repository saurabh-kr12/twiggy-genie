"""Per-user cart management with code-level diet, allergen, and closed-restaurant guardrails."""
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import Cart, CartItem, Dish, Restaurant, User
from app.schemas import CartItemOut, CartResponse
from app.services.errors import CommerceError
from app.services.eta import calculate_eta_minutes
from app.services.guardrails import is_dish_allowed

MAX_QTY_PER_DISH = 100
MAX_TOTAL_CART_ITEMS = 200


def load_user_cart(db: Session, user_id: str) -> Cart | None:
    stmt = (
        select(Cart)
        .options(selectinload(Cart.items).selectinload(CartItem.dish))
        .where(Cart.user_id == user_id)
    )
    return db.scalar(stmt)


def build_cart_response(db: Session, user: User, cart: Cart | None) -> CartResponse:
    if cart is None or not cart.items:
        return CartResponse(
            restaurant_id=None,
            restaurant_name=None,
            is_restaurant_open=None,
            items=[],
            total_items=0,
            total_amount=0,
            eta_minutes=None,
        )

    rest = db.get(Restaurant, cart.restaurant_id) if cart.restaurant_id else None
    items_out: list[CartItemOut] = []
    total_items = 0
    total_amount = 0
    max_prep = 0

    for item in sorted(cart.items, key=lambda ci: ci.dish_id):
        dish = item.dish
        line_total = dish.price * item.quantity
        total_items += item.quantity
        total_amount += line_total
        max_prep = max(max_prep, dish.prep_minutes)
        items_out.append(
            CartItemOut(
                dish_id=dish.id,
                name=dish.name,
                unit_price=dish.price,
                quantity=item.quantity,
                line_total=line_total,
                prep_minutes=dish.prep_minutes,
                veg_type=dish.veg_type,
                spice_level=dish.spice_level,
                allergens=list(dish.allergens),
            )
        )

    eta = (
        calculate_eta_minutes(rest.lat, rest.lng, user.lat, user.lng, max_prep)
        if rest is not None
        else None
    )
    return CartResponse(
        restaurant_id=rest.id if rest else cart.restaurant_id,
        restaurant_name=rest.name if rest else None,
        is_restaurant_open=rest.is_open if rest else None,
        items=items_out,
        total_items=total_items,
        total_amount=total_amount,
        eta_minutes=eta,
    )


def view_cart(db: Session, user: User) -> CartResponse:
    cart = load_user_cart(db, user.id)
    return build_cart_response(db, user, cart)


def add_to_cart(
    db: Session,
    user: User,
    *,
    dish_id: str,
    quantity: int = 1,
    mode: str = "add",
    clear_cart: bool = False,
) -> CartResponse:
    """Add, set quantity, or remove (mode='set', quantity=0) a dish in the user's cart."""
    if mode not in {"add", "set"}:
        raise CommerceError("invalid_mode", "mode must be 'add' or 'set'")
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 0:
        raise CommerceError("invalid_quantity", "quantity must be a non-negative integer")
    if mode == "add" and quantity == 0:
        raise CommerceError(
            "invalid_quantity",
            "quantity must be at least 1 when mode='add'; use mode='set' with quantity=0 to remove",
        )
    if quantity > MAX_QTY_PER_DISH:
        raise CommerceError(
            "quantity_limit", f"maximum quantity per dish is {MAX_QTY_PER_DISH}"
        )

    dish = db.scalar(
        select(Dish).options(selectinload(Dish.restaurant)).where(Dish.id == dish_id)
    )
    if dish is None:
        raise LookupError(f"dish '{dish_id}' not found")

    cart = load_user_cart(db, user.id)

    if mode == "set" and quantity == 0:
        if cart is not None:
            existing = next((ci for ci in cart.items if ci.dish_id == dish_id), None)
            if existing is not None:
                cart.items.remove(existing)
                db.delete(existing)
                db.flush()
            if not cart.items:
                cart.restaurant_id = None
            db.commit()
        return build_cart_response(db, user, load_user_cart(db, user.id))

    rest = dish.restaurant
    if not rest.is_open:
        raise CommerceError(
            "restaurant_closed",
            f"{rest.name} ({rest.id}) is currently closed and cannot take orders.",
            status_code=400,
        )

    allowed, reason = is_dish_allowed(user, dish)
    if not allowed:
        raise CommerceError(
            "dish_not_allowed",
            f"Cannot add {dish.name} ({dish.id}): {reason}.",
            status_code=400,
        )

    if cart is None:
        cart = Cart(user_id=user.id, restaurant_id=dish.restaurant_id)
        db.add(cart)
        db.flush()

    if cart.items and cart.restaurant_id != dish.restaurant_id:
        if clear_cart:
            for old_item in list(cart.items):
                cart.items.remove(old_item)
                db.delete(old_item)
            db.flush()
            cart.restaurant_id = dish.restaurant_id
        else:
            current_rest = db.get(Restaurant, cart.restaurant_id)
            current_name = current_rest.name if current_rest else cart.restaurant_id
            raise CommerceError(
                "different_restaurant",
                f"Your cart already has items from {current_name} ({cart.restaurant_id}). "
                f"Pass clear_cart=true to replace your cart with items from {rest.name} ({rest.id}).",
                status_code=409,
            )
    elif not cart.items:
        cart.restaurant_id = dish.restaurant_id

    existing = next((ci for ci in cart.items if ci.dish_id == dish.id), None)
    new_qty = (existing.quantity + quantity) if (mode == "add" and existing) else quantity
    if new_qty > MAX_QTY_PER_DISH:
        raise CommerceError(
            "quantity_limit",
            f"cannot exceed {MAX_QTY_PER_DISH} of {dish.name} (requested total: {new_qty})",
        )

    other_items_total = sum(ci.quantity for ci in cart.items if ci.dish_id != dish.id)
    if other_items_total + new_qty > MAX_TOTAL_CART_ITEMS:
        raise CommerceError(
            "quantity_limit",
            f"cart cannot exceed {MAX_TOTAL_CART_ITEMS} total items",
        )

    if existing is not None:
        existing.quantity = new_qty
    else:
        cart.items.append(CartItem(cart_id=cart.id, dish_id=dish.id, quantity=new_qty))

    db.commit()
    return build_cart_response(db, user, load_user_cart(db, user.id))