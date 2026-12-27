import json
from datetime import datetime, timezone

import httpx
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.genie.context import build_context_summary, get_meal_slot
from app.genie.memory import build_user_memory
from app.genie.policy import build_system_prompt
from app.models import User


def _eval_token_and_headers(client: TestClient, profile: dict) -> tuple[str, dict[str, str]]:
    resp = client.post("/api/eval/token", json=profile)
    assert resp.status_code == 201
    tok = resp.json()["token"]
    return tok, {"Authorization": f"Bearer {tok}"}


def test_g2_preference_memory_remembers_usuals_and_filters_new_allergens(
    client: TestClient, db_session: Session
):
    # Create a Bengaluru veg user with NO allergies and place an order containing peanut (D0010 = Lemon Rice)
    # and a peanut-free dish (D0001 = Mysore Masala Dosa) from R001.
    _, headers = _eval_token_and_headers(
        client, {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 1000}
    )
    user_id = client.get("/api/profile", headers=headers).json()["id"]

    # Place Order 1: D0001 (peanut-free) + D0010 (contains peanut)
    assert client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 1}).status_code == 200
    assert client.post("/api/cart/items", headers=headers, json={"dish_id": "D0010", "quantity": 1}).status_code == 200
    cid = client.post("/api/orders/preview", headers=headers).json()["confirmation_id"]
    placed = client.post("/api/orders", headers=headers, json={"confirmation_id": cid})
    assert placed.status_code == 201

    user = db_session.get(User, user_id)
    mem_before = build_user_memory(db_session, user)
    assert mem_before is not None
    assert "D0001" in mem_before and "D0010" in mem_before

    # Now user updates profile to add peanut allergy -> memory MUST drop D0010 (fail-closed) while keeping D0001!
    patch = client.patch("/api/profile", headers=headers, json={"allergens": ["peanut"]})
    assert patch.status_code == 200
    db_session.refresh(user)
    mem_after = build_user_memory(db_session, user)
    assert mem_after is not None
    assert "D0001" in mem_after
    assert "D0010" not in mem_after

    prompt = build_system_prompt({"city": "Bengaluru", "diet": "veg", "allergens": ["peanut"]}, memory_summary=mem_after)
    assert "PAST ORDER MEMORY" in prompt and "D0001" in prompt


def test_bonus_meal_slot_and_context_summary_fail_safe(monkeypatch):
    # 08:30 IST = 03:00 UTC -> breakfast; 20:30 IST = 15:00 UTC -> dinner
    assert get_meal_slot(datetime(2026, 12, 27, 3, 0, tzinfo=timezone.utc))[0] == "breakfast"
    assert get_meal_slot(datetime(2026, 12, 27, 15, 0, tzinfo=timezone.utc))[0] == "dinner"

    # Weather disabled -> still returns clean time-of-day context without external HTTP
    from app.config import settings
    monkeypatch.setattr(settings, "enable_weather_context", False)
    import asyncio
    ctx = asyncio.run(
        build_context_summary("Bengaluru", 12.97, 77.59, now_utc=datetime(2026, 12, 27, 15, 0, tzinfo=timezone.utc))
    )
    assert "dinner" in ctx and "IST" in ctx


def test_g3_order_sse_stream_auth_isolation_and_terminal_event(client: TestClient):
    client.app.state.mcp_client_transport = httpx.ASGITransport(app=client.app)

    # Unauthenticated stream request must fail with 401.
    assert client.get("/api/orders/does-not-exist/stream").status_code == 401

    _, h1 = _eval_token_and_headers(client, {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500})
    _, h2 = _eval_token_and_headers(client, {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500})

    assert client.post("/api/cart/items", headers=h1, json={"dish_id": "D0001", "quantity": 1}).status_code == 200
    cid = client.post("/api/orders/preview", headers=h1).json()["confirmation_id"]
    order_id = client.post("/api/orders", headers=h1, json={"confirmation_id": cid}).json()["id"]

    # Another user must NOT be able to stream User 1's order.
    assert client.get(f"/api/orders/{order_id}/stream?interval=0.2&max_seconds=0.6", headers=h2).status_code == 404

    # Cancel User 1's order -> SSE stream must emit CANCELLED and terminal=True immediately.
    assert client.post(f"/api/orders/{order_id}/cancel", headers=h1).status_code == 200
    resp = client.get(f"/api/orders/{order_id}/stream?interval=0.2&max_seconds=1.0", headers=h1)
    assert resp.status_code == 200
    events = [json.loads(line[5:]) for line in resp.text.splitlines() if line.startswith("data:")]
    assert events[0]["type"] == "order_status" and events[0]["order"]["status"] == "CANCELLED"
    assert any(e["type"] == "stream_end" and e["terminal"] is True for e in events)