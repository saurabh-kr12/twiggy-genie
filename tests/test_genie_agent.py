import json

import httpx
from fastapi.testclient import TestClient

from app.genie.llm import LLMResult


class _FakeLLM:
    """Deterministic scripted LLM to verify Genie's MCP loop and code gates without API calls."""

    def __init__(self, responses: list[dict]) -> None:
        self._responses = list(responses)
        self.seen_tool_names: list[list[str]] = []

    async def complete(self, messages, tools=None, allow_tools: bool = True) -> LLMResult:
        self.seen_tool_names.append([t["function"]["name"] for t in (tools or [])])
        msg = self._responses.pop(0)
        return LLMResult(
            message=msg,
            provider="fake",
            model="fake-model",
            prompt_tokens=100,
            completion_tokens=20,
            total_tokens=120,
        )


def _eval_headers(client: TestClient, profile: dict) -> dict[str, str]:
    resp = client.post("/api/eval/token", json=profile)
    assert resp.status_code == 201
    return {"Authorization": f"Bearer {resp.json()['token']}"}


def test_genie_end_to_end_gate_preview_confirm_and_sanitization(client: TestClient):
    # Wire in-process ASGI transport for /mcp during pytest so no real port is needed.
    client.app.state.mcp_client_transport = httpx.ASGITransport(app=client.app)
    headers = _eval_headers(
        client, {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}
    )

    # Turn 1: LLM adds D0001 (tries clear_cart=True which code must strip) and previews order.
    fake1 = _FakeLLM(
        [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {
                            "name": "add_to_cart",
                            "arguments": json.dumps({"dish_id": "D0001", "quantity": 1, "clear_cart": True}),
                        },
                    }
                ],
            },
            {
                "role": "assistant",
                "tool_calls": [
                    {"id": "c2", "type": "function", "function": {"name": "preview_order", "arguments": "{}"}}
                ],
            },
            {"role": "assistant", "content": "Preview ready: 1x Mysore Masala Dosa (Rs 343). Place order?"},
        ]
    )
    client.app.state.llm_client_override = fake1

    r1 = client.post("/api/chat", headers=headers, json={"message": "Order Mysore Masala Dosa from R001"})
    assert r1.status_code == 200
    d1 = r1.json()
    # place_order must NOT have been shown to the LLM on Turn 1.
    assert all("place_order" not in names for names in fake1.seen_tool_names)
    # clear_cart must have been stripped from add_to_cart args.
    assert "clear_cart" not in d1["tool_trace"][0]["arguments"]
    cstate = d1["confirmation_state"]
    assert cstate is not None and cstate["confirmation_id"].startswith("cfm_")
    assert cstate["requires_ack"] is False and cstate["shown_turn"] == 1

    # Turn 2: User says "yes". Even if LLM passes a FORGED confirmation_id, sanitize forces real ID!
    fake2 = _FakeLLM(
        [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "c3",
                        "type": "function",
                        "function": {
                            "name": "place_order",
                            "arguments": json.dumps({"confirmation_id": "FORGED_ID", "acknowledge_high_value": True}),
                        },
                    }
                ],
            },
            {"role": "assistant", "content": "Order placed!"},
        ]
    )
    client.app.state.llm_client_override = fake2

    r2 = client.post(
        "/api/chat",
        headers=headers,
        json={
            "message": "yes",
            "history": [
                {"role": "user", "content": "Order Mysore Masala Dosa from R001"},
                {"role": "assistant", "content": d1["reply"]},
            ],
            "confirmation_state": cstate,
        },
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert "place_order" in fake2.seen_tool_names[0]
    assert d2["tool_trace"][0]["arguments"]["confirmation_id"] == cstate["confirmation_id"]
    assert d2["tool_trace"][0]["arguments"]["acknowledge_high_value"] is False
    assert d2["latest_order"]["status"] == "PLACED"
    assert d2["confirmation_state"] is None


def test_genie_high_value_two_turn_confirmation_and_sse_stream(client: TestClient):
    client.app.state.mcp_client_transport = httpx.ASGITransport(app=client.app)
    headers = _eval_headers(
        client, {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500}
    )

    # Turn 1: Add 10x D0001 (Rs 3,430 > Rs 2,000) + preview_order.
    client.app.state.llm_client_override = _FakeLLM(
        [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "add_to_cart", "arguments": json.dumps({"dish_id": "D0001", "quantity": 10})},
                    }
                ],
            },
            {
                "role": "assistant",
                "tool_calls": [
                    {"id": "c2", "type": "function", "function": {"name": "preview_order", "arguments": "{}"}}
                ],
            },
            {"role": "assistant", "content": "Total is Rs 3,430. Confirm?"},
        ]
    )
    d1 = client.post("/api/chat", headers=headers, json={"message": "10 dosas from R001"}).json()
    cstate1 = d1["confirmation_state"]
    assert cstate1["requires_ack"] is True

    # Turn 2: User clicks confirm button -> gate short-circuits with second Rs 2,000 confirmation!
    r2 = client.post(
        "/api/chat/stream",
        headers=headers,
        json={
            "message": "",
            "history": [
                {"role": "user", "content": "10 dosas from R001"},
                {"role": "assistant", "content": d1["reply"]},
            ],
            "confirmation_state": cstate1,
            "action": {"type": "confirm", "confirmation_id": cstate1["confirmation_id"]},
        },
    )
    assert r2.status_code == 200
    events = [json.loads(line[5:]) for line in r2.text.splitlines() if line.startswith("data:")]
    done2 = next(e for e in events if e["type"] == "done")
    assert "2,000" in done2["reply"]
    assert done2["pending_confirmation"]["awaiting_second_confirmation"] is True
    cstate2 = done2["confirmation_state"]
    assert cstate2["ack_prompted_turn"] == 2

    # Turn 3: User confirms a second time -> place_order exposed with acknowledge_high_value=True!
    client.app.state.llm_client_override = _FakeLLM(
        [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "c3",
                        "type": "function",
                        "function": {"name": "place_order", "arguments": "{}"},
                    }
                ],
            },
            {"role": "assistant", "content": "High-value order placed!"},
        ]
    )
    d3 = client.post(
        "/api/chat",
        headers=headers,
        json={
            "message": "yes",
            "history": [
                {"role": "user", "content": "10 dosas from R001"},
                {"role": "assistant", "content": d1["reply"]},
                {"role": "user", "content": "yes"},
                {"role": "assistant", "content": done2["reply"]},
            ],
            "confirmation_state": cstate2,
        },
    ).json()
    assert d3["tool_trace"][0]["arguments"]["acknowledge_high_value"] is True
    assert d3["latest_order"]["total_amount"] == 3430

def test_genie_gate_opens_properly_after_more_than_six_turns(client: TestClient):
    """Regression: current_turn must count untrimmed history so long chats never plateau at turn 7."""
    client.app.state.mcp_client_transport = httpx.ASGITransport(app=client.app)
    headers = _eval_headers(
        client, {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500}
    )

    # 8 prior user/assistant turns (16 messages > MAX_HISTORY_TURNS=12).
    long_history = []
    for i in range(1, 9):
        long_history.append({"role": "user", "content": f"turn {i} question"})
        long_history.append({"role": "assistant", "content": f"turn {i} answer"})

    # Turn 9: Add D0001 and preview_order -> shown_turn must be 9 (not 7).
    client.app.state.llm_client_override = _FakeLLM(
        [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "add_to_cart", "arguments": json.dumps({"dish_id": "D0001", "quantity": 1})},
                    }
                ],
            },
            {
                "role": "assistant",
                "tool_calls": [
                    {"id": "c2", "type": "function", "function": {"name": "preview_order", "arguments": "{}"}}
                ],
            },
            {"role": "assistant", "content": "Preview ready. Place order?"},
        ]
    )
    d9 = client.post(
        "/api/chat",
        headers=headers,
        json={"message": "Order D0001", "history": long_history},
    ).json()
    cstate = d9["confirmation_state"]
    assert d9["turn"] == 9 and cstate["shown_turn"] == 9

    # Turn 10: Confirm -> current_turn must be 10 (> 9), opening place_order!
    long_history_turn10 = long_history + [
        {"role": "user", "content": "Order D0001"},
        {"role": "assistant", "content": d9["reply"]},
    ]
    fake10 = _FakeLLM(
        [
            {
                "role": "assistant",
                "tool_calls": [
                    {"id": "c3", "type": "function", "function": {"name": "place_order", "arguments": "{}"}}
                ],
            },
            {"role": "assistant", "content": "Placed!"},
        ]
    )
    client.app.state.llm_client_override = fake10
    d10 = client.post(
        "/api/chat",
        headers=headers,
        json={
            "message": "yes go ahead",
            "history": long_history_turn10,
            "confirmation_state": cstate,
        },
    ).json()
    assert d10["turn"] == 10
    assert "place_order" in fake10.seen_tool_names[0]
    assert d10["latest_order"]["status"] == "PLACED"

def test_mid_turn_cart_mutation_locks_place_order_even_after_confirm(client: TestClient):
    """Regression: if LLM mutates cart in a confirmed turn, place_order must immediately lock."""
    client.app.state.mcp_client_transport = httpx.ASGITransport(app=client.app)
    headers = _eval_headers(
        client, {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500}
    )

    # Turn 1: Add D0001 and preview.
    client.app.state.llm_client_override = _FakeLLM(
        [
            {
                "role": "assistant",
                "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "add_to_cart", "arguments": json.dumps({"dish_id": "D0001", "quantity": 1})}}
                ],
            },
            {
                "role": "assistant",
                "tool_calls": [
                    {"id": "c2", "type": "function", "function": {"name": "preview_order", "arguments": "{}"}}
                ],
            },
            {"role": "assistant", "content": "Preview ready. Confirm?"},
        ]
    )
    d1 = client.post("/api/chat", headers=headers, json={"message": "Order D0001"}).json()
    cstate1 = d1["confirmation_state"]

    # Turn 2: User says "yes" (gate opens), but misbehaving LLM mutates cart -> previews -> tries place_order!
    fake2 = _FakeLLM(
        [
            {
                "role": "assistant",
                "tool_calls": [
                    {"id": "c3", "type": "function", "function": {"name": "add_to_cart", "arguments": json.dumps({"dish_id": "D0001", "quantity": 2, "mode": "set"})}}
                ],
            },
            {
                "role": "assistant",
                "tool_calls": [
                    {"id": "c4", "type": "function", "function": {"name": "preview_order", "arguments": "{}"}}
                ],
            },
            {
                "role": "assistant",
                "tool_calls": [
                    {"id": "c5", "type": "function", "function": {"name": "place_order", "arguments": "{}"}}
                ],
            },
            {"role": "assistant", "content": "Updated cart to 2x; please confirm again."},
        ]
    )
    client.app.state.llm_client_override = fake2
    d2 = client.post(
        "/api/chat",
        headers=headers,
        json={
            "message": "yes",
            "history": [
                {"role": "user", "content": "Order D0001"},
                {"role": "assistant", "content": d1["reply"]},
            ],
            "confirmation_state": cstate1,
        },
    ).json()
    # place_order must have been hidden after add_to_cart and blocked if attempted.
    assert "place_order" not in fake2.seen_tool_names[1]
    assert d2["latest_order"] is None
    assert any(t["name"] == "place_order" and not t["ok"] for t in d2["tool_trace"])

def test_open_gate_passes_confirmation_id_to_llm_and_disarms_on_place_order_error(client: TestClient):
    """Regression: LLM receives active confirmation_id on open gate, and failed place_order disarms gate."""
    client.app.state.mcp_client_transport = httpx.ASGITransport(app=client.app)
    headers = _eval_headers(
        client, {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500}
    )

    # Turn 1: Add D0001 + preview.
    client.app.state.llm_client_override = _FakeLLM(
        [
            {"role": "assistant", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "add_to_cart", "arguments": json.dumps({"dish_id": "D0001", "quantity": 1})}}]},
            {"role": "assistant", "tool_calls": [{"id": "c2", "type": "function", "function": {"name": "preview_order", "arguments": "{}"}}]},
            {"role": "assistant", "content": "Preview ready. Place order?"},
        ]
    )
    d1 = client.post("/api/chat", headers=headers, json={"message": "Order D0001"}).json()
    cstate = d1["confirmation_state"]

    # Capture messages passed to LLM on Turn 2 and force a dead confirmation_id to simulate expiry/error.
    seen_messages: list[list[dict]] = []

    class _CapturingLLM(_FakeLLM):
        async def complete(self, messages, tools=None, allow_tools: bool = True) -> LLMResult:
            seen_messages.append(list(messages))
            return await super().complete(messages, tools=tools, allow_tools=allow_tools)

    dead_state = {**cstate, "confirmation_id": "cfm_expired_fake"}
    fake2 = _CapturingLLM(
        [
            {"role": "assistant", "tool_calls": [{"id": "c3", "type": "function", "function": {"name": "place_order", "arguments": json.dumps({"confirmation_id": "cfm_expired_fake"})}}]},
            {"role": "assistant", "content": "Your confirmation expired; let me preview again."},
        ]
    )
    client.app.state.llm_client_override = fake2

    d2 = client.post(
        "/api/chat",
        headers=headers,
        json={
            "message": "yes place it",
            "history": [
                {"role": "user", "content": "Order D0001"},
                {"role": "assistant", "content": d1["reply"]},
            ],
            "confirmation_state": dead_state,
        },
    ).json()

    # 1) Open-gate system hint must include the confirmation_id so the LLM doesn't hunt for it.
    sys_texts = "\n".join(m.get("content", "") for m in seen_messages[0] if m.get("role") == "system")
    assert "cfm_expired_fake" in sys_texts
    # 2) Failed place_order must disarm the gate and clear confirmation_state instead of looping.
    assert "place_order" not in fake2.seen_tool_names[1]
    assert d2["confirmation_state"] is None

def test_cancel_inquiry_hides_cancel_order_and_hallucinated_placement_is_overridden(client: TestClient):
    """Regression: 'can I cancel it?' hides cancel_order; fake 'order placed' after preview is rewritten."""
    client.app.state.mcp_client_transport = httpx.ASGITransport(app=client.app)
    headers = _eval_headers(
        client, {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500}
    )

    # 1) Hallucinated placement after preview_order without place_order succeeding must be rewritten.
    client.app.state.llm_client_override = _FakeLLM(
        [
            {"role": "assistant", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "add_to_cart", "arguments": json.dumps({"dish_id": "D0001", "quantity": 2})}}]},
            {"role": "assistant", "tool_calls": [{"id": "c2", "type": "function", "function": {"name": "preview_order", "arguments": "{}"}}]},
            {"role": "assistant", "content": "Your order has been successfully placed! Order ID: fake-old-id"},
        ]
    )
    d1 = client.post(
        "/api/chat", headers=headers, json={"message": "make it 2 and place the order"}
    ).json()
    assert d1["latest_order"] is None
    assert "not placed yet" in d1["reply"].lower()
    assert "fake-old-id" not in d1["reply"]
    assert d1["confirmation_state"] is not None

    # 2) Asking 'Uh can I cancel it' must hide cancel_order from the LLM tool list.
    fake_inq = _FakeLLM([{"role": "assistant", "content": "Yes, you can still cancel it."}])
    client.app.state.llm_client_override = fake_inq
    d2 = client.post("/api/chat", headers=headers, json={"message": "Uh can I cancel it"}).json()
    assert "cancel_order" not in fake_inq.seen_tool_names[0]
    assert "track_order" in fake_inq.seen_tool_names[0]