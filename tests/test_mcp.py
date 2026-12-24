import asyncio
import json

import httpx
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.db import get_db
from app.main import create_app
from app.mcp_server import set_mcp_db_override

MCP_PROTOCOL_VERSION = "2025-11-25"
EXPECTED_TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}


def _eval_token(client: TestClient, profile: dict) -> str:
    resp = client.post("/api/eval/token", json=profile)
    assert resp.status_code == 201
    return resp.json()["token"]


def _mcp_headers(token: str | None) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
    }
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _rpc(client: TestClient, token: str | None, method: str, params: dict | None = None, req_id: int = 1):
    payload: dict = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    return client.post("/mcp", headers=_mcp_headers(token), json=payload)


def _call_tool(client: TestClient, token: str, name: str, arguments: dict | None = None) -> dict:
    resp = _rpc(client, token, "tools/call", {"name": name, "arguments": arguments or {}})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "result" in body, body
    return body["result"]


def _result_text(result: dict) -> str:
    return "\n".join(part.get("text", "") for part in result.get("content", []))


def test_mcp_auth_required_on_all_methods_and_cors_preflight_allowed(client: TestClient):
    # 1) CORS OPTIONS preflight must pass without Authorization so browser MCP Inspector works.
    preflight = client.options(
        "/mcp",
        headers={
            "Origin": "http://localhost:6274",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization, content-type, mcp-protocol-version",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers.get("access-control-allow-origin") == "*"
    assert "authorization" in preflight.headers.get("access-control-allow-headers", "").lower()

    init_params = {
        "protocolVersion": MCP_PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "1.0"},
    }
    # 2) Missing token -> 401 + WWW-Authenticate on initialize, tools/list, and tools/call.
    for method, params in [
        ("initialize", init_params),
        ("tools/list", {}),
        ("tools/call", {"name": "view_cart", "arguments": {}}),
    ]:
        r = _rpc(client, None, method, params)
        assert r.status_code == 401
        assert r.headers.get("www-authenticate") == "Bearer"

    # 3) Invalid token -> 401.
    r_bad = _rpc(client, "twg_totally_fake", "tools/list", {})
    assert r_bad.status_code == 401
    assert r_bad.headers.get("www-authenticate") == "Bearer"

    # 4) Actual POST with Origin exposes Mcp-Session-Id; revoking token returns 401.
    tok = _eval_token(client, {"diet": "veg", "allergens": [], "city": "Bengaluru"})
    authed_cors = client.post(
        "/mcp",
        headers={**_mcp_headers(tok), "Origin": "http://localhost:6274"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
    )
    assert authed_cors.status_code == 200
    assert "Mcp-Session-Id" in authed_cors.headers.get("access-control-expose-headers", "")

    assert client.post("/api/auth/logout", headers={"Authorization": f"Bearer {tok}"}).status_code == 200
    r_revoked = _rpc(client, tok, "tools/list", {})
    assert r_revoked.status_code == 401
    assert r_revoked.headers.get("www-authenticate") == "Bearer"

def test_mcp_tools_list_exact_8_tools_schemas_and_annotations(client: TestClient):
    tok = _eval_token(client, {"diet": "veg", "allergens": [], "city": "Bengaluru"})
    # Verify initialize succeeds and trailing slash /mcp/ does not 307-redirect.
    init_resp = _rpc(
        client,
        tok,
        "initialize",
        {
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "1.0"},
        },
    )
    assert init_resp.status_code == 200
    assert init_resp.json()["result"]["serverInfo"]["name"] == "Twiggy Genie"

    slash_resp = client.post(
        "/mcp/",
        headers=_mcp_headers(tok),
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        follow_redirects=False,
    )
    assert slash_resp.status_code == 200

    tools = {t["name"]: t for t in slash_resp.json()["result"]["tools"]}
    assert set(tools.keys()) == EXPECTED_TOOLS

    for name, tool in tools.items():
        props = tool["inputSchema"].get("properties", {})
        assert "ctx" not in props, f"ctx leaked into {name} inputSchema"
        assert "user_id" not in props, f"user_id leaked into {name} inputSchema"
        assert "outputSchema" in tool, f"{name} missing typed outputSchema"

    # Check required parameter names match brief + dataset README.
    assert "restaurant_id" in tools["get_menu"]["inputSchema"]["properties"]
    assert {"dish_id", "quantity", "mode", "clear_cart"}.issubset(
        tools["add_to_cart"]["inputSchema"]["properties"]
    )
    assert {"confirmation_id", "acknowledge_high_value"}.issubset(
        tools["place_order"]["inputSchema"]["properties"]
    )
    assert "order_id" in tools["track_order"]["inputSchema"]["properties"]
    assert "order_id" in tools["cancel_order"]["inputSchema"]["properties"]

    # Check annotations.
    for ro in ("search_restaurants", "get_menu", "view_cart", "track_order"):
        assert tools[ro]["annotations"]["readOnlyHint"] is True
        assert tools[ro]["annotations"]["destructiveHint"] is False
    assert tools["add_to_cart"]["annotations"]["readOnlyHint"] is False
    assert tools["place_order"]["annotations"]["destructiveHint"] is True
    assert tools["cancel_order"]["annotations"]["destructiveHint"] is True


def test_mcp_guardrails_invalid_confirmation_and_replay_return_is_error(client: TestClient):
    tok = _eval_token(
        client, {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}
    )

    # 1) Allergen add (D0010 Lemon Rice has peanut) -> isError=True with actionable [code] message.
    bad_add = _call_tool(client, tok, "add_to_cart", {"dish_id": "D0010", "quantity": 1})
    assert bad_add.get("isError") is True
    assert "[dish_not_allowed]" in _result_text(bad_add)
    assert "peanut" in _result_text(bad_add).lower()

    # 2) place_order without a valid confirmation_id -> isError=True.
    bad_place = _call_tool(client, tok, "place_order", {"confirmation_id": "cfm_fake_id"})
    assert bad_place.get("isError") is True
    assert "[not_found]" in _result_text(bad_place)

    # 3) Plain add_to_cart("D0001", 1) -> preview_order -> place_order -> replay rejected.
    added = _call_tool(client, tok, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
    assert not added.get("isError")
    assert added["structuredContent"]["total_items"] == 1

    preview = _call_tool(client, tok, "preview_order")
    assert not preview.get("isError")
    cid = preview["structuredContent"]["confirmation_id"]

    placed = _call_tool(client, tok, "place_order", {"confirmation_id": cid})
    assert not placed.get("isError")
    order_id = placed["structuredContent"]["id"]
    assert placed["structuredContent"]["status"] == "PLACED"

    # Replaying the exact same confirmation_id must fail with isError=True + existing order_id.
    replay = _call_tool(client, tok, "place_order", {"confirmation_id": cid})
    assert replay.get("isError") is True
    replay_text = _result_text(replay)
    assert "[already_used]" in replay_text
    assert order_id in replay_text

    # Track and cancel over MCP.
    tracked = _call_tool(client, tok, "track_order", {"order_id": order_id})
    assert not tracked.get("isError")
    assert tracked["structuredContent"]["id"] == order_id

    cancelled = _call_tool(client, tok, "cancel_order", {"order_id": order_id})
    assert not cancelled.get("isError")
    assert cancelled["structuredContent"]["status"] == "CANCELLED"


def test_mcp_interleaved_concurrent_requests_never_cross_user_carts(db_session: Session):
    """Two tokens fire interleaved concurrent /mcp requests via asyncio.gather and see only their own carts."""
    test_app = create_app()

    def _override_get_db():
        yield db_session

    test_app.dependency_overrides[get_db] = _override_get_db
    set_mcp_db_override(db_session)

    async def _run_concurrent_check() -> None:
        async with test_app.state.mcp_server.session_manager.run():
            transport = httpx.ASGITransport(app=test_app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
                r1 = await ac.post(
                    "/api/eval/token",
                    json={"diet": "veg", "allergens": [], "city": "Bengaluru"},
                )
                r2 = await ac.post(
                    "/api/eval/token",
                    json={"diet": "veg", "allergens": [], "city": "Bengaluru"},
                )
                tok1, tok2 = r1.json()["token"], r2.json()["token"]

                # User 1 adds D0001 (R001); User 2 adds D0451 (R019).
                add1 = await ac.post(
                    "/mcp",
                    headers=_mcp_headers(tok1),
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": "add_to_cart", "arguments": {"dish_id": "D0001", "quantity": 1}},
                    },
                )
                add2 = await ac.post(
                    "/mcp",
                    headers=_mcp_headers(tok2),
                    json={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": "add_to_cart", "arguments": {"dish_id": "D0451", "quantity": 2}},
                    },
                )
                assert add1.status_code == 200 and not add1.json()["result"].get("isError")
                assert add2.status_code == 200 and not add2.json()["result"].get("isError")

                async def _view(tok: str, req_id: int) -> dict:
                    resp = await ac.post(
                        "/mcp",
                        headers=_mcp_headers(tok),
                        json={
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "method": "tools/call",
                            "params": {"name": "view_cart", "arguments": {}},
                        },
                    )
                    assert resp.status_code == 200
                    return resp.json()["result"]["structuredContent"]

                # Fire 10 interleaved concurrent view_cart calls (alternating User 1 and User 2).
                tasks = [
                    _view(tok1 if i % 2 == 0 else tok2, req_id=10 + i)
                    for i in range(10)
                ]
                results = await asyncio.gather(*tasks)

                for i, cart in enumerate(results):
                    dish_ids = [item["dish_id"] for item in cart["items"]]
                    if i % 2 == 0:
                        assert dish_ids == ["D0001"] and cart["total_items"] == 1
                    else:
                        assert dish_ids == ["D0451"] and cart["total_items"] == 2

    try:
        asyncio.run(_run_concurrent_check())
    finally:
        set_mcp_db_override(None)
        test_app.dependency_overrides.clear()