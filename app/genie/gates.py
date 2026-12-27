"""Code-level gates around Genie's tool loop. The model cannot talk its way past these.

Three jobs:
 1. evaluate_gate():      may the model even SEE place_order this turn?
 2. allowed_tools():      remove place_order from the tool list unless the gate is open.
 3. sanitize_tool_args(): force the sensitive arguments (confirmation_id, acknowledge_high_value,
                          clear_cart) from code, never from the model.
"""
import re
from dataclasses import asdict, dataclass

# ---------- reading the user's "yes" / "no" / cart-replace agreement ----------

_AFFIRM_CORE_WORDS = {
    "yes", "y", "yeah", "yep", "yup", "ok", "okay", "sure", "confirm", "confirmed",
    "proceed", "done", "haan", "han", "haa", "ha", "bilkul",
}
_AFFIRM_PHRASES = [
    "go ahead", "place it", "place the order", "do it", "order it", "go for it",
    "kar do", "karo", "theek hai", "thik hai", "sounds good",
]
_FILLER_WORDS = {
    "please", "pls", "plz", "the", "it", "order", "now", "this", "that", "go", "ahead",
    "place", "do", "and", "kar", "de", "hai", "theek", "thik", "bhai", "ji", "just",
    "thanks", "thank", "you", "karo", "for", "sounds", "good",
}
_NEGATIONS = {
    "no", "not", "dont", "nahi", "nahin", "nai", "mat", "cancel", "stop", "wait", "hold",
    "later", "never", "ruko", "nope",
}
_MODIFIERS = {
    "but", "instead", "change", "swap", "replace", "remove", "add", "also", "another",
    "different", "except", "without", "make",
}
_CLEAR_CART_PHRASES = (
    "clear cart", "clear my cart", "empty cart", "empty my cart",
    "replace cart", "replace my cart", "replace the cart",
    "switch restaurant", "start fresh", "start over",
)
_ASSISTANT_REPLACE_HINTS = ("replace your cart", "clear your cart", "different restaurant", "switch restaurant")


def _norm_tokens(text: str) -> list[str]:
    if not isinstance(text, str):
        return []
    normalised = re.sub(r"[^a-z0-9 ]", " ", text.lower().replace("'", ""))
    return normalised.split()


def is_affirmative(text: str) -> bool:
    """True only for a short, clean confirmation ('yes', 'go ahead', 'haan kar do').

    Deliberately strict: anything with a question mark, a negation, a change request or extra
    content is NOT a confirmation ('yes but make it two' must not place the order).
    """
    if not isinstance(text, str) or "?" in text:
        return False
    tokens = _norm_tokens(text)
    if not tokens or len(tokens) > 8:
        return False
    if any(t in _NEGATIONS or t in _MODIFIERS for t in tokens):
        return False
    padded = f" {' '.join(tokens)} "
    has_core = any(t in _AFFIRM_CORE_WORDS for t in tokens) or any(
        f" {p} " in padded for p in _AFFIRM_PHRASES
    )
    only_known_words = all(t in _AFFIRM_CORE_WORDS or t in _FILLER_WORDS for t in tokens)
    return has_core and only_known_words


def is_rejection(text: str) -> bool:
    """True when the user explicitly declines/cancels a pending confirmation."""
    tokens = _norm_tokens(text)
    if not tokens or len(tokens) > 10:
        return False
    return any(t in _NEGATIONS for t in tokens)


def is_clear_cart_agreed(user_message: str, last_assistant_message: str | None = None) -> bool:
    """True only if user explicitly asked to replace/clear cart, or affirmed a replace prompt."""
    low = (user_message or "").lower()
    if any(phrase in low for phrase in _CLEAR_CART_PHRASES):
        return True
    if last_assistant_message:
        prev_low = last_assistant_message.lower()
        if any(hint in prev_low for hint in _ASSISTANT_REPLACE_HINTS) and is_affirmative(user_message):
            return True
    return False

_CANCEL_INQUIRY_RE = re.compile(
    r"\b(?:can\s+i|could\s+i|am\s+i\s+able\s+to|is\s+it\s+possible\s+to|"
    r"possible\s+to|allowed\s+to|whether\s+i\s+can|can\s+(?:this|the\s+order)\s+be|"
    r"still\s+cancel|kya\s+main\s+cancel|cancel\s+ho\s+sakta)\b"
)
_ORDER_PLACED_CLAIM_RE = re.compile(
    r"\b(?:has|have)\s+been\s+(?:successfully\s+)?placed\b|"
    r"\bsuccessfully\s+placed\b|"
    r"\border\s+(?:is|was)\s+(?:now\s+)?placed\b|"
    r"\bi(?:'ve|\s+have)\s+placed\s+(?:your|the)\s+order\b"
)


def is_cancel_inquiry(text: str) -> bool:
    """True when the user asks WHETHER they can cancel, rather than commanding cancellation."""
    if not isinstance(text, str):
        return False
    low = re.sub(r"[^a-z0-9 ]", " ", text.lower().replace("'", ""))
    low = " ".join(low.split())
    return "cancel" in low and bool(_CANCEL_INQUIRY_RE.search(low))


def claims_order_placed(text: str) -> bool:
    """True if an assistant reply claims a new order was placed (excludes status reads like 'currently PLACED')."""
    if not isinstance(text, str):
        return False
    return bool(_ORDER_PLACED_CLAIM_RE.search(text.lower()))
# ---------- the place_order gate ----------


@dataclass
class ConfirmationState:
    """What Genie remembers between turns about the preview it showed (kept client-side)."""

    confirmation_id: str
    cart_hash: str
    requires_ack: bool           
    shown_turn: int              
    ack_prompted_turn: int | None = None  

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict | None) -> "ConfirmationState | None":
        """Parse client-supplied state safely; malformed payloads return None instead of crashing."""
        if not isinstance(data, dict) or not data:
            return None
        cid = data.get("confirmation_id")
        chash = data.get("cart_hash")
        req_ack = data.get("requires_ack")
        shown = data.get("shown_turn")
        ack_turn = data.get("ack_prompted_turn")
        if (
            not isinstance(cid, str) or not cid
            or not isinstance(chash, str) or not chash
            or not isinstance(req_ack, bool)
            or isinstance(shown, bool) or not isinstance(shown, int) or shown < 0
        ):
            return None
        if ack_turn is not None and (
            isinstance(ack_turn, bool) or not isinstance(ack_turn, int) or ack_turn < 0
        ):
            return None
        return cls(
            confirmation_id=cid,
            cart_hash=chash,
            requires_ack=req_ack,
            shown_turn=shown,
            ack_prompted_turn=ack_turn,
        )


@dataclass
class GateDecision:
    expose_place_order: bool
    allow_high_value_ack: bool
    need_second_confirmation: bool   
    reason: str
    new_state: ConfirmationState | None  


def _closed(reason: str, state: ConfirmationState | None) -> GateDecision:
    return GateDecision(False, False, False, reason, state)


def evaluate_gate(
    state: ConfirmationState | None,
    current_cart_hash: str | None,
    user_message: str,
    turn: int,
    action: dict | None = None,
) -> GateDecision:
    """Decide whether place_order may be used this turn.

    Opens only if ALL hold: a preview was shown in an EARLIER turn; the cart is non-empty and
    unchanged since; the user confirmed (button action for this confirmation id, or a clean
    affirmative message); and, for totals above Rs 2,000, a SECOND confirmation arrived in a
    still later turn.
    """
    if state is None:
        return _closed("no preview has been shown yet", None)
    if not current_cart_hash or current_cart_hash != state.cart_hash:
        return _closed("the cart changed after the preview; show a new preview", None)
    if turn <= state.shown_turn:
        return _closed("the preview was shown this turn; wait for the user's reply", state)

    button_confirm = (
        isinstance(action, dict)
        and action.get("type") in {"confirm", "confirm_high_value"}
        and action.get("confirmation_id") == state.confirmation_id
    )
    if not button_confirm and is_rejection(user_message):
        # Clear pending state on explicit decline so a later casual "ok" cannot trigger ordering.
        return _closed("user declined confirmation; cleared pending preview", None)

    if not (button_confirm or is_affirmative(user_message)):
        return _closed("waiting for the user's explicit confirmation", state)

    if state.requires_ack:
        if state.ack_prompted_turn is None:
            asked = ConfirmationState(
                state.confirmation_id,
                state.cart_hash,
                True,
                state.shown_turn,
                ack_prompted_turn=turn,
            )
            return GateDecision(
                False,
                False,
                True,
                "total is above Rs 2,000: ask for a second confirmation",
                asked,
            )
        if turn <= state.ack_prompted_turn:
            return _closed("the second confirmation must come in a later turn", state)
        return GateDecision(True, True, False, "confirmed twice for a high-value order", state)

    return GateDecision(True, False, False, "confirmed", state)


def allowed_tools(tool_names: list[str], decision: GateDecision) -> list[str]:
    """The tool list the LLM is shown this turn. place_order is hidden until the gate opens."""
    return [n for n in tool_names if n != "place_order" or decision.expose_place_order]


def sanitize_tool_args(
    tool_name: str,
    args: dict,
    state: ConfirmationState | None,
    decision: GateDecision,
    clear_cart_allowed: bool = False,
) -> dict:
    """Force sensitive arguments from code. The model's values for them are never trusted."""
    safe = dict(args)
    if tool_name == "place_order":
        if not decision.expose_place_order or state is None:
            raise ValueError("place_order is blocked until the confirmation gate is open")
        safe["confirmation_id"] = state.confirmation_id  
        safe["acknowledge_high_value"] = decision.allow_high_value_ack
    elif tool_name == "add_to_cart" and not clear_cart_allowed:
        safe.pop("clear_cart", None)  
    return safe