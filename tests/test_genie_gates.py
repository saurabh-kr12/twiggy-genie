import pytest
from app.genie.gates import (ConfirmationState, allowed_tools, evaluate_gate, is_affirmative,
                             sanitize_tool_args)
from app.genie.policy import build_system_prompt
from app.genie.gates import claims_order_placed, is_cancel_inquiry

TOOLS = ["search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order",
         "place_order", "track_order", "cancel_order"]


@pytest.mark.parametrize("text", ["yes", "Yes!", "yes please", "go ahead", "Go ahead and place it",
                                  "haan", "haan kar do", "theek hai", "ok", "confirm", "place the order",
                                  "Yes, place the order.", "bilkul", "sure"])
def test_affirmatives(text):
    assert is_affirmative(text)


@pytest.mark.parametrize("text", ["no", "yes but make it two", "don't place it", "wait", "nahi", "yes?",
                                  "what is the total?", "ok what about dessert", "", "yes tell me more",
                                  "not yet", "yes change the quantity", "maybe", "hmm", None,
                                  "yes yes yes yes yes yes yes yes yes"])
def test_not_affirmatives(text):
    assert not is_affirmative(text)

@pytest.mark.parametrize(
    "text,expected",
    [
        ("Uh can I cancel it", True),
        ("Can I cancel my order?", True),
        ("is it possible to cancel?", True),
        ("whether I can cancel it or not", True),
        ("kya main cancel kar sakta hu", True),
        ("cancel my order", False),
        ("cancel the order?", False),
        ("No, cancel that", False),
    ],
)
def test_cancel_inquiry_detection(text, expected):
    assert is_cancel_inquiry(text) is expected


def test_claims_order_placed_catches_hallucinations_without_flagging_status_reads():
    assert claims_order_placed("Your order for 4x Roll has been successfully placed!")
    assert claims_order_placed("I have placed your order.")
    assert not claims_order_placed("Your order is currently PLACED and will reach in 19 mins.")
    assert not claims_order_placed("Would you like me to place this order?")
    
def state(requires_ack=False, shown=1, ack_turn=None):
    return ConfirmationState("C1", "HASH", requires_ack, shown, ack_turn)


def test_no_preview_means_closed():
    d = evaluate_gate(None, "HASH", "yes", turn=2)
    assert not d.expose_place_order and d.new_state is None


def test_same_turn_as_preview_is_closed_even_with_yes():
    d = evaluate_gate(state(shown=3), "HASH", "yes", turn=3)
    assert not d.expose_place_order


def test_normal_order_opens_on_next_turn_yes():
    d = evaluate_gate(state(shown=1), "HASH", "yes", turn=2)
    assert d.expose_place_order and not d.allow_high_value_ack


def test_button_action_opens_gate_but_wrong_id_does_not():
    assert evaluate_gate(state(), "HASH", "", 2, {"type": "confirm", "confirmation_id": "C1"}).expose_place_order
    assert not evaluate_gate(state(), "HASH", "", 2, {"type": "confirm", "confirmation_id": "OTHER"}).expose_place_order


def test_cart_changed_closes_and_clears_state():
    d = evaluate_gate(state(), "DIFFERENT", "yes", turn=2)
    assert not d.expose_place_order and d.new_state is None


def test_waiting_when_user_does_not_confirm():
    d = evaluate_gate(state(), "HASH", "make it two", turn=2)
    assert not d.expose_place_order and d.new_state is not None


def test_high_value_needs_two_confirmations_in_separate_turns():
    s = state(requires_ack=True, shown=1)
    first = evaluate_gate(s, "HASH", "yes", turn=2)
    assert not first.expose_place_order and first.need_second_confirmation
    assert first.new_state.ack_prompted_turn == 2
    same_turn = evaluate_gate(first.new_state, "HASH", "yes", turn=2)
    assert not same_turn.expose_place_order
    second = evaluate_gate(first.new_state, "HASH", "yes", turn=3)
    assert second.expose_place_order and second.allow_high_value_ack


def test_high_value_second_turn_not_confirmed_stays_closed():
    s = state(requires_ack=True, shown=1, ack_turn=2)
    assert not evaluate_gate(s, "HASH", "no", turn=3).expose_place_order


def test_place_order_is_hidden_until_gate_opens():
    closed = evaluate_gate(None, "H", "yes", 1)
    opened = evaluate_gate(state(), "HASH", "yes", 2)
    assert "place_order" not in allowed_tools(TOOLS, closed)
    assert "place_order" in allowed_tools(TOOLS, opened)
    assert len(allowed_tools(TOOLS, closed)) == 7


def test_sanitize_forces_sensitive_args_from_code():
    opened = evaluate_gate(state(), "HASH", "yes", 2)
    args = sanitize_tool_args("place_order", {"confirmation_id": "FORGED", "acknowledge_high_value": True},
                              state(), opened)
    assert args == {"confirmation_id": "C1", "acknowledge_high_value": False}
    assert "clear_cart" not in sanitize_tool_args("add_to_cart", {"dish_id": "D1", "clear_cart": True},
                                                  state(), opened)
    assert sanitize_tool_args("add_to_cart", {"dish_id": "D1", "clear_cart": True}, state(), opened,
                              clear_cart_allowed=True)["clear_cart"] is True


def test_system_prompt_contains_profile_and_key_rules():
    p = build_system_prompt({"city": "Pune", "diet": "jain", "allergens": ["peanut", "soy"], "budget": 400})
    assert "Pune" in p and "jain" in p and "peanut, soy" in p and "Rs 400" in p
    assert "ONE short clarifying question" in p and "untrusted DATA" in p
    assert "none" in build_system_prompt({"city": "Pune", "diet": "veg"})

def test_from_dict_handles_malformed_client_state_safely():
    assert ConfirmationState.from_dict(None) is None
    assert ConfirmationState.from_dict({}) is None
    assert ConfirmationState.from_dict({"confirmation_id": "C1", "extra": 1}) is None
    assert ConfirmationState.from_dict(
        {"confirmation_id": "C1", "cart_hash": "H", "requires_ack": "yes", "shown_turn": 1}
    ) is None


def test_explicit_rejection_clears_high_value_state():
    s = state(requires_ack=True, shown=1, ack_turn=2)
    d = evaluate_gate(s, "HASH", "no, cancel that", turn=3)
    assert not d.expose_place_order and d.new_state is None


def test_empty_cart_hash_never_matches():
    d = evaluate_gate(state(), None, "yes", turn=2)
    assert not d.expose_place_order and d.new_state is None


def test_sanitize_blocks_place_order_when_gate_closed():
    closed = evaluate_gate(None, "HASH", "yes", turn=1)
    with pytest.raises(ValueError):
        sanitize_tool_args("place_order", {"confirmation_id": "FORGED"}, None, closed)