"""Genie agent loop: fresh profile prompt, live MCP cart hash, code gates, and streaming events."""
import json
from collections.abc import AsyncGenerator
from typing import Any

from app.genie.gates import (
    ConfirmationState,
    GateDecision,
    allowed_tools,
    evaluate_gate,
    is_clear_cart_agreed,
    sanitize_tool_args,
    claims_order_placed,
    is_cancel_inquiry
)
from app.genie.llm import LLMError, OpenAICompatLLM
from app.genie.mcp_client import MCPHttpClient, MCPToolResult, mcp_tools_to_openai
from app.genie.policy import build_system_prompt
from app.services.confirmations import compute_cart_hash

MAX_TOOL_CALLS_PER_TURN = 8
MAX_HISTORY_TURNS = 12  


def _cart_hash_from_payload(payload: dict[str, Any] | None) -> str | None:
    """Compute exact cart hash from MCP view_cart or preview_order structured output."""
    if not isinstance(payload, dict):
        return None
    rest_id = payload.get("restaurant_id")
    items = payload.get("items") or []
    if not rest_id or not items:
        return None
    pairs = [(item["dish_id"], int(item["quantity"])) for item in items]
    return compute_cart_hash(rest_id, pairs)


def _trim_history_at_turn_boundaries(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep only clean user/assistant text turns and drop oldest complete turns to stay light."""
    clean = [
        {"role": m["role"], "content": str(m.get("content") or "")}
        for m in history
        if isinstance(m, dict) and m.get("role") in {"user", "assistant"} and m.get("content")
    ]
    if len(clean) <= MAX_HISTORY_TURNS:
        return clean
    trimmed = clean[-MAX_HISTORY_TURNS:]
    # Always start on a user turn so the LLM never sees an orphaned assistant turn first.
    while trimmed and trimmed[0]["role"] != "user":
        trimmed = trimmed[1:]
    return trimmed


def _trim_tool_result_for_llm(tool_name: str, res: MCPToolResult) -> str:
    """Compact tool JSON before sending to the LLM to preserve free-tier TPM budget."""
    if res.is_error or not isinstance(res.structured, dict):
        return res.text[:1200]

    data = res.structured
    if tool_name == "search_restaurants":
        compact = {
            "city": data.get("city"),
            "applied_max_price": data.get("applied_max_price"),
            "hidden_for_safety": data.get("hidden_for_safety", 0),
            "hidden_reasons": data.get("hidden_reasons", []),
            "note": data.get("note"),
            "did_you_mean": data.get("did_you_mean", [])[:5],
            "restaurants": [
                {
                    "id": r["id"],
                    "name": r["name"],
                    "cuisine": r["cuisine"],
                    "rating": r["rating"],
                    "eta_minutes": r["eta_minutes"],
                    "is_open": r["is_open"],
                    "description": r["description"],
                    "sample_dishes": [
                        {
                            "id": d["id"],
                            "name": d["name"],
                            "price": d["price"],
                            "veg_type": d["veg_type"],
                            "spice_level": d["spice_level"],
                            "eta_minutes": d["eta_minutes"],
                            "allergens": d["allergens"],
                        }
                        for d in (r.get("sample_dishes") or [])[:3]
                    ],
                }
                for r in (data.get("restaurants") or [])[:6]
            ],
        }
        return json.dumps(compact, separators=(",", ":"))

    if tool_name == "get_menu":
        rest = data.get("restaurant") or {}
        compact = {
            "restaurant": {
                "id": rest.get("id"),
                "name": rest.get("name"),
                "cuisine": rest.get("cuisine"),
                "is_open": rest.get("is_open"),
                "rating": rest.get("rating"),
                "description": rest.get("description"),
            },
            "hidden_for_safety": data.get("hidden_for_safety", 0),
            "hidden_reasons": data.get("hidden_reasons", []),
            "dishes": [
                {
                    "id": d["id"],
                    "name": d["name"],
                    "price": d["price"],
                    "veg_type": d["veg_type"],
                    "jain_friendly": d["jain_friendly"],
                    "spice_level": d["spice_level"],
                    "eta_minutes": d["eta_minutes"],
                    "allergens": d["allergens"],
                }
                for d in (data.get("dishes") or [])[:20]
            ],
        }
        return json.dumps(compact, separators=(",", ":"))

    return json.dumps(data, separators=(",", ":"))[:2500]


def _summarize_tool_result(tool_name: str, res: MCPToolResult) -> str:
    if res.is_error:
        return res.text[:140]
    d = res.structured or {}
    if tool_name == "search_restaurants":
        return f"{len(d.get('restaurants', []))} restaurant(s), {d.get('hidden_for_safety', 0)} hidden for safety"
    if tool_name == "get_menu":
        r = d.get("restaurant") or {}
        return f"{r.get('name', '')}: {len(d.get('dishes', []))} safe dish(es), open={r.get('is_open')}"
    if tool_name in {"add_to_cart", "view_cart"}:
        return f"{d.get('total_items', 0)} item(s), Rs {d.get('total_amount', 0)}"
    if tool_name == "preview_order":
        return f"Rs {d.get('total_amount', 0)}, ETA {d.get('eta_minutes', 0)}m, high_value={d.get('requires_high_value_ack')}"
    if tool_name == "place_order":
        return f"Order {d.get('id', '')} placed ({d.get('status', '')})"
    if tool_name == "track_order":
        return f"Order {d.get('id', '')}: {d.get('status', '')}"
    if tool_name == "cancel_order":
        return f"Order {d.get('id', '')}: {d.get('status', '')}"
    return "ok"


def _build_pending_confirmation_payload(
    state: ConfirmationState | None,
    cart: dict[str, Any] | None,
    preview_data: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """UI metadata so frontend renders the right Confirm / Second-Confirm button."""
    if state is None:
        return None
    total = (preview_data or cart or {}).get("total_amount")
    rest_name = (preview_data or cart or {}).get("restaurant_name")
    eta = (preview_data or cart or {}).get("eta_minutes")
    return {
        "confirmation_id": state.confirmation_id,
        "requires_ack": state.requires_ack,
        "awaiting_second_confirmation": state.requires_ack and state.ack_prompted_turn is not None,
        "total_amount": total,
        "restaurant_name": rest_name,
        "eta_minutes": eta,
    }


def _chunk_text(text: str, chunk_size: int = 32) -> list[str]:
    return [text[i : i + chunk_size] for i in range(0, len(text), chunk_size)] or [""]

def _format_unplaced_preview_reply(
    preview: dict[str, Any] | None,
    cart: dict[str, Any] | None,
) -> str:
    """Deterministic fallback when the LLM hallucinates order placement without place_order succeeding."""
    src = preview or cart
    if isinstance(src, dict) and src.get("items"):
        rest = src.get("restaurant_name") or "the restaurant"
        lines = [
            f"- {item.get('quantity', 1)}x {item.get('name', 'Item')} — Rs {item.get('line_total', 0)}"
            for item in src["items"]
        ]
        total = src.get("total_amount", 0)
        eta = src.get("eta_minutes")
        eta_str = f", ETA: {eta} minutes" if eta is not None else ""
        hv_note = (
            "\nNote: This order is above Rs 2,000 and requires two confirmations."
            if (preview or {}).get("requires_high_value_ack")
            else ""
        )
        return (
            f"Your cart from **{rest}** is updated and ready (not placed yet — please confirm first):\n"
            + "\n".join(lines)
            + f"\n- **Total Amount:** Rs {total}{eta_str}{hv_note}\n\n"
            "Would you like me to place this order?"
        )
    return "No order has been placed yet. Let me know which items you'd like to preview and confirm."

async def run_turn_stream(
    *,
    profile: dict[str, Any],
    user_message: str,
    history: list[dict[str, Any]],
    confirmation_state: dict[str, Any] | None,
    action: dict[str, Any] | None,
    mcp_client: MCPHttpClient,
    llm_client: OpenAICompatLLM | None = None,
    memory_summary: str | None = None,
    context_summary: str | None = None,
) -> AsyncGenerator[dict[str, Any], None]:
    """Execute one Genie turn through real MCP tools + code gates, yielding SSE event dicts."""
    llm = llm_client or OpenAICompatLLM()
    current_turn = (
        sum(1 for m in history if isinstance(m, dict) and m.get("role") == "user") + 1
    )
    trimmed_history = _trim_history_at_turn_boundaries(history)
    last_assistant = next(
        (m["content"] for m in reversed(trimmed_history) if m["role"] == "assistant"),
        None,
    )

    # Effective user message when the UI clicks a structured confirm button without typed text.
    effective_user_message = user_message.strip()
    if not effective_user_message and isinstance(action, dict) and action.get("type") in {
        "confirm",
        "confirm_high_value",
    }:
        effective_user_message = "Yes, confirm and place the order."

    # (a) Rebuild system prompt fresh from Postgres profile every turn.
    system_prompt = build_system_prompt(
        profile,
        memory_summary=memory_summary,
        context_summary=context_summary,
    )

    # (b) Fetch tool list and CURRENT cart via MCP, compute REAL cart hash, and evaluate gate.
    yield {"type": "status", "message": "Checking your cart and profile..."}
    mcp_tools = await mcp_client.list_tools()
    cart_res = await mcp_client.call_tool("view_cart", {})
    current_cart = cart_res.structured if not cart_res.is_error else None
    current_cart_hash = _cart_hash_from_payload(current_cart)

    prior_state = ConfirmationState.from_dict(confirmation_state)
    decision: GateDecision = evaluate_gate(
        prior_state,
        current_cart_hash,
        effective_user_message,
        turn=current_turn,
        action=action,
    )
    active_state: ConfirmationState | None = decision.new_state
    clear_cart_allowed = is_clear_cart_agreed(effective_user_message, last_assistant)

    usage_summary: dict[str, Any] = {
        "provider": None,
        "model": None,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "llm_calls": 0,
    }
    tool_trace: list[dict[str, Any]] = []
    latest_order: dict[str, Any] | None = None
    latest_preview: dict[str, Any] | None = None
    placed_this_turn = False       
    tracked_this_turn = False

    # (f) High-value first confirmation: immediately ask the mandatory Rs 2,000 second question!
    if decision.need_second_confirmation:
        total_amt = (current_cart or {}).get("total_amount")
        total_str = f" (Rs {total_amt})" if total_amt is not None else ""
        reply = (
            f"Just to double-check — your order total is above Rs 2,000{total_str}. "
            "Are you sure you want me to place this order? Reply 'yes' or click Confirm High-Value Order to proceed."
        )
        for chunk in _chunk_text(reply):
            yield {"type": "delta", "text": chunk}
        yield {
            "type": "done",
            "reply": reply,
            "turn": current_turn,
            "gate_reason": decision.reason,
            "confirmation_state": active_state.to_dict() if active_state else None,
            "pending_confirmation": _build_pending_confirmation_payload(active_state, current_cart),
            "cart": current_cart,
            "latest_order": None,
            "tool_trace": tool_trace,
            "usage": usage_summary,
        }
        return

    # (c) Expose ONLY allowed_tools(...) to the LLM (place_order is hidden unless gate opened).
    all_tool_names = [t["name"] for t in mcp_tools]
    visible_names = set(allowed_tools(all_tool_names, decision))
    cancel_inquiry = is_cancel_inquiry(effective_user_message)
    if cancel_inquiry:
        visible_names.discard("cancel_order")
    visible_mcp_tools = [t for t in mcp_tools if t["name"] in visible_names]
    llm_tools = mcp_tools_to_openai(visible_mcp_tools)

    # Inject a compact runtime hint so the LLM knows if the gate is open for immediate placement.
    runtime_messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    if decision.expose_place_order and active_state is not None:
        runtime_messages.append(
            {
                "role": "system",
                "content": (
                    f"The user has explicitly confirmed the current order preview "
                    f"(confirmation_id='{active_state.confirmation_id}', "
                    f"acknowledge_high_value={decision.allow_high_value_ack}). "
                    "Call place_order ONCE immediately using this exact confirmation_id. "
                    "Do NOT call view_cart, add_to_cart, preview_order, or search_restaurants first."
                ),
            }
        )
    if cancel_inquiry:
        runtime_messages.append(
            {
                "role": "system",
                "content": (
                    "The user is only asking WHETHER they can cancel their order — do NOT cancel it. "
                    "Call track_order to check can_cancel and answer clearly."
                ),
            }
        )
    runtime_messages.extend(trimmed_history)
    runtime_messages.append({"role": "user", "content": effective_user_message})

    final_reply = ""
    tool_calls_used = 0

    for _step in range(MAX_TOOL_CALLS_PER_TURN + 1):
        at_tool_limit = tool_calls_used >= MAX_TOOL_CALLS_PER_TURN
        if at_tool_limit:
            runtime_messages.append(
                {
                    "role": "system",
                    "content": (
                        "Stop calling tools and answer the user directly now using the results "
                        "already gathered. Do NOT mention internal tool limits."
                    ),
                }
            )
        yield {"type": "status", "message": "Thinking..."}
        try:
            llm_res = await llm.complete(runtime_messages, tools=llm_tools)
        except LLMError as exc:
            final_reply = (
                "I'm having trouble reaching the AI model right now. Please try again in a moment."
            )
            yield {"type": "error", "message": str(exc)}
            break

        usage_summary["provider"] = llm_res.provider
        usage_summary["model"] = llm_res.model
        usage_summary["prompt_tokens"] += llm_res.prompt_tokens
        usage_summary["completion_tokens"] += llm_res.completion_tokens
        usage_summary["total_tokens"] += llm_res.total_tokens
        usage_summary["llm_calls"] += 1

        assistant_msg = llm_res.message
        tool_calls = assistant_msg.get("tool_calls") or []

        if not tool_calls:
            final_reply = (assistant_msg.get("content") or "").strip()
            break

        # Append the raw assistant message (preserving Gemini thought_signature / extra_content).
        runtime_messages.append(assistant_msg)

        for tc in tool_calls:
            tc_id = tc.get("id") or f"call_{tool_calls_used + 1}"
            fn_obj = tc.get("function") or {}
            tool_name = fn_obj.get("name", "")
            raw_args = fn_obj.get("arguments") or "{}"
            try:
                parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except (json.JSONDecodeError, TypeError):
                parsed_args = {}

            if tool_calls_used >= MAX_TOOL_CALLS_PER_TURN:
                err_text = "[tool_limit] reached maximum tool calls for this turn; summarize findings now"
                runtime_messages.append({"role": "tool", "tool_call_id": tc_id, "content": err_text})
                continue

            if tool_name not in visible_names:
                err_text = f"[blocked_by_gate] tool '{tool_name}' is not allowed in this turn ({decision.reason})"
                tool_trace.append(
                    {"name": tool_name, "arguments": parsed_args, "ok": False, "latency_ms": 0.0, "summary": err_text}
                )
                yield {"type": "tool_end", "name": tool_name, "ok": False, "latency_ms": 0.0, "summary": err_text}
                runtime_messages.append({"role": "tool", "tool_call_id": tc_id, "content": err_text})
                continue

            # (d) & (g) Sanitize sensitive arguments (confirmation_id, acknowledge_high_value, clear_cart).
            try:
                safe_args = sanitize_tool_args(
                    tool_name,
                    parsed_args,
                    active_state,
                    decision,
                    clear_cart_allowed=clear_cart_allowed,
                )
            except ValueError as exc:
                err_text = f"[blocked_by_gate] {exc}"
                runtime_messages.append({"role": "tool", "tool_call_id": tc_id, "content": err_text})
                continue

            tool_calls_used += 1
            yield {"type": "tool_start", "name": tool_name, "arguments": safe_args}

            res = await mcp_client.call_tool(tool_name, safe_args)
            summary = _summarize_tool_result(tool_name, res)
            trace_entry = {
                "name": tool_name,
                "arguments": safe_args,
                "ok": not res.is_error,
                "latency_ms": res.latency_ms,
                "summary": summary,
            }
            tool_trace.append(trace_entry)
            yield {"type": "tool_end", **trace_entry}

            # Track cart, order, and ConfirmationState transitions accurately from MCP outputs.
            if not res.is_error and isinstance(res.structured, dict):
                if tool_name in {"add_to_cart", "view_cart"}:
                    current_cart = res.structured
                    if tool_name == "add_to_cart":
                        # Cart mutated -> any older preview is now stale until preview_order runs again.
                        # for the rest of this turn so modified items always require fresh confirmation.
                        active_state = None
                        latest_preview = None
                        decision = GateDecision(
                            False, False, False, "cart modified this turn; re-preview and confirm", None
                        )
                        visible_names.discard("place_order")
                        llm_tools = mcp_tools_to_openai(
                            [t for t in mcp_tools if t["name"] in visible_names]
                        )
                elif tool_name == "preview_order":
                    # (e) Record ConfirmationState using hash computed from preview items.
                    latest_preview = res.structured
                    preview_hash = _cart_hash_from_payload(latest_preview)
                    if preview_hash and latest_preview.get("confirmation_id"):
                        active_state = ConfirmationState(
                            confirmation_id=latest_preview["confirmation_id"],
                            cart_hash=preview_hash,
                            requires_ack=bool(latest_preview.get("requires_high_value_ack", False)),
                            shown_turn=current_turn,
                            ack_prompted_turn=None,
                        )
                elif tool_name == "place_order":
                    latest_order = res.structured
                    placed_this_turn = True
                    active_state = None
                    latest_preview = None
                    current_cart = {
                        "restaurant_id": None,
                        "restaurant_name": None,
                        "is_restaurant_open": None,
                        "items": [],
                        "total_items": 0,
                        "total_amount": 0,
                        "eta_minutes": None,
                    }
                    # Prevent a second place_order call in the same turn.
                    visible_names.discard("place_order")
                    llm_tools = mcp_tools_to_openai(
                        [t for t in mcp_tools if t["name"] in visible_names]
                    )
                elif tool_name in {"track_order", "cancel_order"}:
                    latest_order = res.structured
                    if tool_name == "track_order":   
                        tracked_this_turn = True
            elif res.is_error and tool_name == "place_order":
                # Dead/expired/rejected confirmation -> disarm gate so model doesn't loop retries.
                active_state = None
                latest_preview = None
                decision = GateDecision(
                    False, False, False, "place_order failed; re-preview required", None
                )
                visible_names.discard("place_order")
                llm_tools = mcp_tools_to_openai(
                    [t for t in mcp_tools if t["name"] in visible_names]
                )

            runtime_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc_id,
                    "content": _trim_tool_result_for_llm(tool_name, res),
                }
            )

    if not final_reply:
        final_reply = "I've updated everything based on the tools above. How would you like to proceed?"

    if not placed_this_turn and claims_order_placed(final_reply):                  
        if latest_preview is not None or not tracked_this_turn:                    
            final_reply = _format_unplaced_preview_reply(latest_preview, current_cart)  
            
    for chunk in _chunk_text(final_reply):
        yield {"type": "delta", "text": chunk}

    yield {
        "type": "done",
        "reply": final_reply,
        "turn": current_turn,
        "gate_reason": decision.reason,
        "confirmation_state": active_state.to_dict() if active_state else None,
        "pending_confirmation": _build_pending_confirmation_payload(
            active_state, current_cart, latest_preview
        ),
        "cart": current_cart,
        "latest_order": latest_order,
        "tool_trace": tool_trace,
        "usage": usage_summary,
    }


async def run_turn(**kwargs: Any) -> dict[str, Any]:
    """Non-streaming wrapper returning the final 'done' payload (used by POST /api/chat & evals)."""
    final_payload: dict[str, Any] | None = None
    async for event in run_turn_stream(**kwargs):
        if event.get("type") == "done":
            final_payload = event
    if final_payload is None:
        raise RuntimeError("Genie stream finished without a done event")
    return final_payload