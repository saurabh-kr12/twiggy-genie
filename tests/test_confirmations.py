from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import Session

from app.models import Order, OrderConfirmation, User
from app.services.confirmations import (
    ConfirmationError,
    claim_confirmation,
    compute_cart_hash,
    issue_confirmation,
)

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


def _make_user(db: Session, email: str) -> User:
    u = User(
        email=email,
        password_hash=None,
        address="Central Bengaluru",
        city="Bengaluru",
        lat=12.9716,
        lng=77.5946,
        diet="veg",
        allergens=[],
        budget=500,
    )
    db.add(u)
    db.flush()
    return u


def _add_confirmation(
    db: Session,
    user_id: str,
    *,
    cart_hash: str = "H",
    total: int = 500,
    expires: datetime | None = None,
) -> OrderConfirmation:
    c = issue_confirmation(
        db,
        user_id=user_id,
        restaurant_id="R001",
        cart_hash=cart_hash,
        total_amount=total,
        now=NOW,
    )
    if expires is not None:
        c.expires_at = expires
        db.flush()
    return c


def test_cart_hash_is_order_independent_and_rejects_invalid_inputs():
    a = compute_cart_hash("R001", [("D0001", 1), ("D0002", 2)])
    assert a == compute_cart_hash("R001", [("D0002", 2), ("D0001", 1)])
    assert a == compute_cart_hash("R001", [("D0001", 1), ("D0002", 1), ("D0002", 1)])
    assert a != compute_cart_hash("R001", [("D0001", 2), ("D0002", 2)])
    assert a != compute_cart_hash("R001", [("D0001", 1), ("D0003", 2)])
    assert a != compute_cart_hash("R002", [("D0001", 1), ("D0002", 2)])
    with pytest.raises(ValueError):
        compute_cart_hash("R001", [])
    with pytest.raises(ValueError):
        compute_cart_hash("R001", [("D0001", 0)])
    with pytest.raises(ValueError):
        compute_cart_hash("R001", [("D0001", True)])  # bool must not pass as int


def test_postgres_claim_happy_path_and_double_claim_rejected_with_order_id(db_session: Session):
    u = _make_user(db_session, "cfm1@example.com")
    c = _add_confirmation(db_session, u.id)

    claimed = claim_confirmation(db_session, c.id, u.id, "H", now=NOW)
    assert claimed["id"] == c.id
    assert claimed["restaurant_id"] == "R001"
    assert claimed["requires_high_value_ack"] is False

    order = Order(
        user_id=u.id,
        restaurant_id="R001",
        confirmation_id=c.id,
        items_snapshot=[],
        total_amount=500,
        delivery_address=u.address,
        delivery_lat=u.lat,
        delivery_lng=u.lng,
        eta_minutes=20,
        placed_at=NOW,
    )
    db_session.add(order)
    db_session.flush()

    with pytest.raises(ConfirmationError) as exc:
        claim_confirmation(db_session, c.id, u.id, "H", now=NOW)
    assert exc.value.code == "already_used"
    assert exc.value.order_id == order.id
    assert order.id in exc.value.message


def test_postgres_unknown_and_other_users_ids_look_identical(db_session: Session):
    u1 = _make_user(db_session, "cfm_u1@example.com")
    u2 = _make_user(db_session, "cfm_u2@example.com")
    c = _add_confirmation(db_session, u2.id)

    with pytest.raises(ConfirmationError) as e1:
        claim_confirmation(db_session, "cfm_nonexistent", u1.id, "H", now=NOW)
    with pytest.raises(ConfirmationError) as e2:
        claim_confirmation(db_session, c.id, u1.id, "H", now=NOW)
    assert e1.value.code == "not_found"
    assert e2.value.code == "not_found"


def test_postgres_expired_timestamptz_rejected(db_session: Session):
    u = _make_user(db_session, "cfm_exp@example.com")
    c = _add_confirmation(db_session, u.id, expires=NOW - timedelta(seconds=1))
    with pytest.raises(ConfirmationError) as exc:
        claim_confirmation(db_session, c.id, u.id, "H", now=NOW)
    assert exc.value.code == "expired"


def test_postgres_cart_changed_does_not_consume_confirmation(db_session: Session):
    u = _make_user(db_session, "cfm_chg@example.com")
    c = _add_confirmation(db_session, u.id, cart_hash="HASH_A")

    with pytest.raises(ConfirmationError) as exc:
        claim_confirmation(db_session, c.id, u.id, "HASH_B", now=NOW)
    assert exc.value.code == "cart_changed"

    assert claim_confirmation(db_session, c.id, u.id, "HASH_A", now=NOW)["id"] == c.id


def test_postgres_high_value_boolean_params_and_retry(db_session: Session):
    u = _make_user(db_session, "cfm_hv@example.com")
    c = _add_confirmation(db_session, u.id, total=2500)
    assert c.requires_high_value_ack is True

    with pytest.raises(ConfirmationError) as exc:
        claim_confirmation(db_session, c.id, u.id, "H", acknowledge_high_value=False, now=NOW)
    assert exc.value.code == "high_value_ack_required"

    claimed = claim_confirmation(
        db_session, c.id, u.id, "H", acknowledge_high_value=True, now=NOW
    )
    assert claimed["requires_high_value_ack"] is True