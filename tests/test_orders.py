from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Restaurant, User
from app.services.errors import CommerceError
from app.services.orders import cancel_order, place_order, preview_order, track_order


def _eval_headers(client: TestClient, profile: dict) -> dict[str, str]:
    resp = client.post("/api/eval/token", json=profile)
    assert resp.status_code == 201
    return {"Authorization": f"Bearer {resp.json()['token']}"}


def test_guardrails_block_allergen_diet_and_closed_restaurant_in_add_to_cart(client: TestClient):
    headers = _eval_headers(
        client, {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}
    )
    # D0010 is Lemon Rice (veg, peanut allergen) at open R001.
    r_allergen = client.post("/api/cart/items", headers=headers, json={"dish_id": "D0010"})
    assert r_allergen.status_code == 400
    assert r_allergen.json()["detail"]["code"] == "dish_not_allowed"
    assert "peanut" in r_allergen.json()["detail"]["message"]

    # D0002 is Chettinad Chicken (nonveg) at open R001.
    r_diet = client.post("/api/cart/items", headers=headers, json={"dish_id": "D0002"})
    assert r_diet.status_code == 400
    assert r_diet.json()["detail"]["code"] == "dish_not_allowed"

    # D0305 is Pani Puri (veg, no peanut) at CLOSED R013.
    r_closed = client.post("/api/cart/items", headers=headers, json={"dish_id": "D0305"})
    assert r_closed.status_code == 400
    assert r_closed.json()["detail"]["code"] == "restaurant_closed"

    # Cart must still be empty after all three rejected attempts.
    assert client.get("/api/cart", headers=headers).json()["items"] == []


def test_backward_compatible_cart_edits_safe_swap_and_restaurant_switch(client: TestClient):
    headers = _eval_headers(
        client, {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}
    )
    # Default mode="add", quantity=1 -> D0001 (Mysore Masala Dosa at R001).
    c1 = client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001"}).json()
    assert c1["total_items"] == 1 and c1["restaurant_id"] == "R001"

    # "make it two" via mode="set", quantity=2.
    c2 = client.post(
        "/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 2, "mode": "set"}
    ).json()
    assert c2["total_items"] == 2 and c2["items"][0]["quantity"] == 2

    # Safe swap: add new dish D0005 first, then set old dish D0001 to 0.
    client.post("/api/cart/items", headers=headers, json={"dish_id": "D0005", "quantity": 1})
    c3 = client.post(
        "/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 0, "mode": "set"}
    ).json()
    assert [i["dish_id"] for i in c3["items"]] == ["D0005"]

    # Adding from a different restaurant (R019, D0451 Veg Hakka Noodles) fails naming current restaurant.
    diff = client.post("/api/cart/items", headers=headers, json={"dish_id": "D0451"})
    assert diff.status_code == 409
    assert diff.json()["detail"]["code"] == "different_restaurant"
    assert "Chaat Hub 1" in diff.json()["detail"]["message"]

    # Passing clear_cart=true switches cleanly.
    switched = client.post(
        "/api/cart/items", headers=headers, json={"dish_id": "D0451", "clear_cart": True}
    )
    assert switched.status_code == 200
    assert switched.json()["restaurant_id"] == "R019"
    assert [i["dish_id"] for i in switched.json()["items"]] == ["D0451"]


def test_full_order_flow_replay_protection_and_cancel(client: TestClient):
    headers = _eval_headers(
        client, {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 400}
    )
    # D0001 is Rs 343 at R001.
    client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 1})
    prev = client.post("/api/orders/preview", headers=headers)
    assert prev.status_code == 200
    preview = prev.json()
    cid = preview["confirmation_id"]
    assert cid.startswith("cfm_")
    assert preview["requires_high_value_ack"] is False
    assert preview["over_budget"] is False

    # Mutating cart invalidates the confirmation (without consuming it).
    client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 2, "mode": "set"})
    changed = client.post("/api/orders", headers=headers, json={"confirmation_id": cid})
    assert changed.status_code == 409
    assert changed.json()["detail"]["code"] == "cart_changed"

    # Re-preview for quantity=2 (Rs 686 > budget 400 -> note only, NOT a hard stop).
    prev2 = client.post("/api/orders/preview", headers=headers).json()
    assert prev2["over_budget"] is True and prev2["budget_note"] is not None
    cid2 = prev2["confirmation_id"]

    placed = client.post("/api/orders", headers=headers, json={"confirmation_id": cid2})
    assert placed.status_code == 201
    order = placed.json()
    assert order["status"] == "PLACED"
    assert order["total_amount"] == 686
    assert order["can_cancel"] is True
    assert client.get("/api/cart", headers=headers).json()["items"] == []

    # Replaying cid2 after cart was cleared MUST return already_used with the existing order_id.
    replay = client.post("/api/orders", headers=headers, json={"confirmation_id": cid2})
    assert replay.status_code == 409
    assert replay.json()["detail"]["code"] == "already_used"
    assert replay.json()["detail"]["order_id"] == order["id"]

    # Track and cancel while early.
    tracked = client.get(f"/api/orders/{order['id']}", headers=headers)
    assert tracked.status_code == 200 and tracked.json()["status"] in {"PLACED", "ACCEPTED"}

    cancelled = client.post(f"/api/orders/{order['id']}/cancel", headers=headers)
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "CANCELLED"

    # Second cancel fails.
    assert client.post(f"/api/orders/{order['id']}/cancel", headers=headers).status_code == 409


def test_high_value_above_2000_hard_stop_and_second_confirmation(client: TestClient):
    headers = _eval_headers(
        client, {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 400}
    )
    # 10 x D0001 (Rs 343) = Rs 3,430 > Rs 2,000.
    add_resp = client.post(
        "/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 10}
    )
    assert add_resp.status_code == 200

    preview = client.post("/api/orders/preview", headers=headers).json()
    assert preview["total_amount"] == 3430
    assert preview["requires_high_value_ack"] is True
    cid = preview["confirmation_id"]

    # Without acknowledge_high_value=true -> rejected, confirmation NOT consumed.
    rejected = client.post("/api/orders", headers=headers, json={"confirmation_id": cid})
    assert rejected.status_code == 400
    assert rejected.json()["detail"]["code"] == "high_value_ack_required"

    # Retrying the SAME confirmation_id with acknowledge_high_value=true succeeds.
    accepted = client.post(
        "/api/orders",
        headers=headers,
        json={"confirmation_id": cid, "acknowledge_high_value": True},
    )
    assert accepted.status_code == 201
    assert accepted.json()["total_amount"] == 3430


def test_per_user_isolation_for_cart_confirmations_and_orders(client: TestClient):
    h1 = _eval_headers(client, {"diet": "veg", "allergens": [], "city": "Bengaluru"})
    h2 = _eval_headers(client, {"diet": "veg", "allergens": [], "city": "Bengaluru"})

    client.post("/api/cart/items", headers=h1, json={"dish_id": "D0001"})
    assert client.get("/api/cart", headers=h2).json()["items"] == []

    cid1 = client.post("/api/orders/preview", headers=h1).json()["confirmation_id"]

    # User 2 cannot steal User 1's confirmation_id even with an identical cart.
    client.post("/api/cart/items", headers=h2, json={"dish_id": "D0001"})
    steal = client.post("/api/orders", headers=h2, json={"confirmation_id": cid1})
    assert steal.status_code == 400
    assert steal.json()["detail"]["code"] == "not_found"

    # User 1 places order; User 2 cannot track or cancel it.
    order_id = client.post("/api/orders", headers=h1, json={"confirmation_id": cid1}).json()["id"]
    assert client.get(f"/api/orders/{order_id}", headers=h2).status_code == 404
    assert client.post(f"/api/orders/{order_id}/cancel", headers=h2).status_code == 404


def test_cancel_blocked_once_preparing_and_closed_restaurant_blocks_place_order(
    client: TestClient, db_session: Session
):
    h = _eval_headers(client, {"diet": "veg", "allergens": [], "city": "Bengaluru"})
    client.post("/api/cart/items", headers=h, json={"dish_id": "D0001"})
    profile = client.get("/api/profile", headers=h).json()
    user = db_session.get(User, profile["id"])

    t0 = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
    prev = preview_order(db_session, user, now=t0)

    # Simulate restaurant closing between preview and place_order.
    r1 = db_session.get(Restaurant, "R001")
    r1.is_open = False
    db_session.flush()
    with pytest.raises(CommerceError) as closed_exc:
        place_order(db_session, user, confirmation_id=prev.confirmation_id, now=t0)
    assert closed_exc.value.code == "restaurant_closed"

    # Re-open; confirmation was NOT consumed by the failed check, so placing succeeds.
    r1.is_open = True
    db_session.flush()
    order = place_order(db_session, user, confirmation_id=prev.confirmation_id, now=t0, sim_speed=1.0)

    # At 50% of ETA -> PREPARING -> cancel must fail.
    later = t0 + timedelta(minutes=order.eta_minutes * 0.5)
    assert track_order(db_session, user, order.id, now=later, sim_speed=1.0).status == "PREPARING"
    with pytest.raises(CommerceError) as cancel_exc:
        cancel_order(db_session, user, order.id, now=later, sim_speed=1.0)
    assert cancel_exc.value.code == "cannot_cancel"


def test_strict_allergens_on_signup_and_profile_vs_lenient_eval_token(client: TestClient):
    # Typo 'peanutt' rejected with 422 on signup.
    bad_signup = client.post(
        "/api/auth/signup",
        json={
            "email": "typo@example.com",
            "password": "secret-password",
            "address": "MG Road",
            "city": "Bengaluru",
            "allergens": ["peanutt"],
        },
    )
    assert bad_signup.status_code == 422

    # Eval token stays lenient on unknown strings.
    eval_resp = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": ["peanutt"], "city": "Bengaluru"},
    )
    assert eval_resp.status_code == 201
    tok = eval_resp.json()["token"]

    # Profile PATCH rejects typos with 422.
    bad_patch = client.patch(
        "/api/profile",
        headers={"Authorization": f"Bearer {tok}"},
        json={"allergens": ["peanutt"]},
    )
    assert bad_patch.status_code == 422