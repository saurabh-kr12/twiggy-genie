"""Confirmation ids: the code-level lock on place_order.

preview_order issues a one-time id bound to (user, restaurant, exact cart contents,
total, expiry). place_order must present it. claim_confirmation() verifies and
consumes it in ONE atomic SQL UPDATE, so two simultaneous requests cannot both win.

IMPORTANT: call claim_confirmation() and insert the order in the SAME database
transaction. If the order insert fails, the rollback un-consumes the id.
"""
import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models import OrderConfirmation

HIGH_VALUE_THRESHOLD = 2000  # Rs 2,000 hard stop requiring explicit second confirmation
CONFIRMATION_TTL_MINUTES = 5


class ConfirmationError(Exception):
    """Raised with a machine-readable code and a message the agent can act on."""

    def __init__(self, code: str, message: str, order_id: str | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.order_id = order_id


def compute_cart_hash(restaurant_id: str, items: list[tuple[str, int]]) -> str:
    """Fingerprint of the exact cart: same dishes + quantities + restaurant -> same hash.

    `items` is a non-empty list of (dish_id, quantity). Order does not matter. Any change
    (another dish, different quantity, different restaurant) changes the hash.
    """
    if not items:
        raise ValueError("cart cannot be empty")
    merged: dict[str, int] = {}
    for dish_id, quantity in items:
        # Reject bool explicitly because isinstance(True, int) is True in Python.
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            raise ValueError(f"invalid quantity for {dish_id}: {quantity!r}")
        merged[dish_id] = merged.get(dish_id, 0) + quantity
    canonical = json.dumps(
        {"restaurant_id": restaurant_id, "items": sorted(merged.items())},
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def issue_confirmation(
    db: Session,
    *,
    user_id: str,
    restaurant_id: str,
    cart_hash: str,
    total_amount: int,
    now: datetime | None = None,
    ttl_minutes: int = CONFIRMATION_TTL_MINUTES,
) -> OrderConfirmation:
    """Create and persist a short-lived, single-use confirmation record."""
    now = now or datetime.now(timezone.utc)
    confirmation = OrderConfirmation(
        id=f"cfm_{secrets.token_urlsafe(24)}",
        user_id=user_id,
        restaurant_id=restaurant_id,
        cart_hash=cart_hash,
        total_amount=total_amount,
        requires_high_value_ack=total_amount > HIGH_VALUE_THRESHOLD,
        expires_at=now + timedelta(minutes=ttl_minutes),
        used_at=None,
    )
    db.add(confirmation)
    db.flush()
    return confirmation


_CLAIM_SQL = text("""
    UPDATE order_confirmations
       SET used_at = :now
     WHERE id = :cid
       AND user_id = :uid
       AND used_at IS NULL
       AND expires_at > :now
       AND cart_hash = :cart_hash
       AND (NOT requires_high_value_ack OR :ack)
 RETURNING id, restaurant_id, cart_hash, total_amount, requires_high_value_ack
""")

_DIAGNOSE_SQL = text("""
    SELECT (used_at IS NOT NULL)        AS is_used,
           (expires_at <= :now)         AS is_expired,
           (cart_hash <> :cart_hash)    AS cart_changed,
           requires_high_value_ack      AS needs_ack
      FROM order_confirmations
     WHERE id = :cid AND user_id = :uid
""")

_ORDER_FOR_CONFIRMATION_SQL = text("SELECT id FROM orders WHERE confirmation_id = :cid")


def claim_confirmation(
    db,
    confirmation_id: str,
    user_id: str,
    current_cart_hash: str,
    acknowledge_high_value: bool = False,
    now: datetime | None = None,
) -> dict:
    """Atomically verify AND consume a confirmation id, or raise ConfirmationError.

    The single UPDATE only succeeds if the id: exists, belongs to this user, is unused,
    is unexpired, matches the CURRENT cart hash, and (for totals above Rs 2,000) the
    caller acknowledged. Because the checks are in the WHERE clause, a failed check
    consumes nothing, so the user can fix the problem and retry.
    """
    now = now or datetime.now(timezone.utc)
    params = {
        "cid": confirmation_id,
        "uid": user_id,
        "now": now,
        "cart_hash": current_cart_hash,
        "ack": bool(acknowledge_high_value),
    }
    row = db.execute(_CLAIM_SQL, params).mappings().first()
    if row is not None:
        return dict(row)

    info = db.execute(
        _DIAGNOSE_SQL,
        {"cid": confirmation_id, "uid": user_id, "now": now, "cart_hash": current_cart_hash},
    ).mappings().first()

    if info is None:
        raise ConfirmationError(
            "not_found", "confirmation_id not found; call preview_order to get one"
        )
    if info["is_used"]:
        existing = db.execute(_ORDER_FOR_CONFIRMATION_SQL, {"cid": confirmation_id}).first()
        order_id = existing[0] if existing else None
        raise ConfirmationError(
            "already_used",
            f"confirmation_id was already used (order {order_id}); "
            "call preview_order to place a new order",
            order_id=order_id,
        )
    if info["is_expired"]:
        raise ConfirmationError(
            "expired", "confirmation_id has expired; call preview_order again"
        )
    if info["cart_changed"]:
        raise ConfirmationError(
            "cart_changed",
            "the cart changed after the preview; call preview_order again and re-confirm",
        )
    if info["needs_ack"] and not acknowledge_high_value:
        raise ConfirmationError(
            "high_value_ack_required",
            "total is above Rs 2,000: ask the user to confirm again, "
            "then call place_order with acknowledge_high_value=true",
        )
    raise ConfirmationError(
        "not_claimable", "confirmation_id could not be claimed; call preview_order again"
    )