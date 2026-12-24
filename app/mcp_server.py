"""Remote Streamable HTTP MCP server exposing Twiggy Genie's exact 8 commerce tools.

All business rules and guardrails stay in app/services/ so REST and MCP share one
code path. User identity is authenticated at the ASGI boundary (Authorization: Bearer)
and attached to Starlette request.state — never a ContextVar or tool parameter.
"""
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Literal, TypeVar

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from sqlalchemy.orm import Session
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.db import SessionLocal
from app.models import User
from app.schemas import (
    CancelOrderResponse,
    CartResponse,
    MenuResponse,
    OrderResponse,
    PreviewOrderResponse,
    SearchRestaurantsResponse,
)
from app.services.auth import get_user_by_token
from app.services.cart import add_to_cart as svc_add_to_cart
from app.services.cart import view_cart as svc_view_cart
from app.services.confirmations import ConfirmationError
from app.services.discovery import get_menu as svc_get_menu
from app.services.discovery import search_restaurants as svc_search_restaurants
from app.services.errors import CommerceError
from app.services.orders import cancel_order as svc_cancel_order
from app.services.orders import place_order as svc_place_order
from app.services.orders import preview_order as svc_preview_order
from app.services.orders import track_order as svc_track_order

T = TypeVar("T")

_db_override: Session | None = None


def set_mcp_db_override(session: Session | None) -> None:
    """Used by pytest to inject the savepoint-isolated Neon dev session into MCP handlers."""
    global _db_override
    _db_override = session


@contextmanager
def _open_db() -> Generator[Session, None, None]:
    if _db_override is not None:
        yield _db_override
        return
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _extract_bearer_token(scope: Scope) -> str | None:
    for raw_name, raw_val in scope.get("headers", ()):
        if raw_name.lower() == b"authorization":
            value = raw_val.decode("latin-1").strip()
            scheme, _, token = value.partition(" ")
            if scheme.lower() == "bearer" and token.strip():
                return token.strip()
            return None
    return None


class MCPBearerAuthMiddleware:
    """ASGI auth gate for /mcp.

    Enforces Authorization: Bearer on ALL /mcp requests (initialize, tools/list,
    tools/call, etc.) except CORS OPTIONS preflight, returning 401 + WWW-Authenticate
    on missing/invalid/revoked tokens. Stores verified user_id on scope['state'] so
    tools read it from ctx.request_context.request.state.user_id.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if path not in {"/mcp", "/mcp/"}:
            response = JSONResponse({"detail": "Not Found"}, status_code=404)
            await response(scope, receive, send)
            return

        # Normalize trailing slash without a 307 redirect that could drop Authorization headers.
        if path == "/mcp/":
            scope = {**scope, "path": "/mcp", "raw_path": b"/mcp"}

        if scope.get("method", "").upper() == "OPTIONS":
            await self.app(scope, receive, send)
            return

        raw_token = _extract_bearer_token(scope)
        if not raw_token:
            response = JSONResponse(
                {"detail": "missing or invalid bearer token"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return

        with _open_db() as db:
            user = get_user_by_token(db, raw_token)
            user_id = user.id if user is not None else None

        if user_id is None:
            response = JSONResponse(
                {"detail": "invalid or revoked bearer token"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return

        # Starlette's Request(scope, receive) exposes scope["state"] as request.state.
        state = dict(scope.get("state") or {})
        state["user_id"] = user_id
        authed_scope = {**scope, "state": state}
        await self.app(authed_scope, receive, send)


def _get_authenticated_user(db: Session, ctx: Context) -> User:
    request = ctx.request_context.request
    request_state = getattr(request, "state", None)
    user_id = getattr(request_state, "user_id", None)
    if not user_id:
        raise ToolError("[unauthorized] authenticated user missing on request")
    user = db.get(User, user_id)
    if user is None:
        raise ToolError("[unauthorized] user account no longer exists")
    return user


def _run_tool(ctx: Context, fn: Callable[[Session, User], T]) -> T:
    """Shared DB/auth/error wrapper translating domain errors into recoverable ToolErrors."""
    with _open_db() as db:
        user = _get_authenticated_user(db, ctx)
        try:
            return fn(db, user)
        except ConfirmationError as exc:
            raise ToolError(f"[{exc.code}] {exc.message}") from None
        except CommerceError as exc:
            raise ToolError(f"[{exc.code}] {exc.message}") from None
        except LookupError as exc:
            raise ToolError(f"[not_found] {exc}") from None
        except ValueError as exc:
            raise ToolError(f"[invalid_input] {exc}") from None


_READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
_MUTATE_NON_DESTRUCTIVE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=False,
)
_DESTRUCTIVE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=False,
    open_world_hint=False,
)


def create_mcp_server() -> MCPServer:
    """Create a fresh MCPServer instance with all 8 Twiggy Genie tools registered."""
    mcp = MCPServer(
        "Twiggy Genie",
        version="0.4.0",
        instructions=(
            "Twiggy Genie food-delivery commerce server. User profile (city, diet, "
            "allergens, budget, address) is derived from the Bearer token. Never place "
            "an order without calling preview_order first and obtaining explicit user "
            "confirmation (and a second confirmation if total exceeds Rs 2,000)."
        ),
    )

    # Note: ctx: Context is injected by MCPServer and automatically excluded from inputSchema.
    @mcp.tool(title="Search Restaurants", annotations=_READ_ONLY)
    async def search_restaurants(
        ctx: Context,
        city: str | None = None,
        cuisine: str | None = None,
        query: str | None = None,
        veg_only: bool | None = None,
        max_price: int | None = None,
        ignore_budget: bool = False,
        min_rating: float | None = None,
        max_eta_minutes: int | None = None,
        min_spice_level: int | None = None,
        max_spice_level: int | None = None,
        only_open: bool = True,
        limit: int = 10,
    ) -> SearchRestaurantsResponse:
        """Search restaurants and dishes filtered per dish for the user's diet, allergens, budget, and ETA."""
        return _run_tool(
            ctx,
            lambda db, user: svc_search_restaurants(
                db,
                user,
                city=city,
                cuisine=cuisine,
                query=query,
                veg_only=veg_only,
                max_price=max_price,
                ignore_budget=ignore_budget,
                min_rating=min_rating,
                max_eta_minutes=max_eta_minutes,
                min_spice_level=min_spice_level,
                max_spice_level=max_spice_level,
                only_open=only_open,
                limit=limit,
            ),
        )

    @mcp.tool(title="Get Restaurant Menu", annotations=_READ_ONLY)
    async def get_menu(
        ctx: Context,
        restaurant_id: str,
        query: str | None = None,
        max_price: int | None = None,
        veg_only: bool | None = None,
        min_spice_level: int | None = None,
        max_spice_level: int | None = None,
    ) -> MenuResponse:
        """Get a restaurant's safe menu (allergen/diet-filtered) and open status."""
        return _run_tool(
            ctx,
            lambda db, user: svc_get_menu(
                db,
                user,
                restaurant_id,
                query=query,
                max_price=max_price,
                veg_only=veg_only,
                min_spice_level=min_spice_level,
                max_spice_level=max_spice_level,
            ),
        )

    @mcp.tool(title="Add To Cart", annotations=_MUTATE_NON_DESTRUCTIVE)
    async def add_to_cart(
        ctx: Context,
        dish_id: str,
        quantity: int = 1,
        mode: Literal["add", "set"] = "add",
        clear_cart: bool = False,
    ) -> CartResponse:
        """Add or update a dish in the user's cart. Use mode='set' with quantity=0 to remove; pass clear_cart=true to switch restaurants."""
        return _run_tool(
            ctx,
            lambda db, user: svc_add_to_cart(
                db,
                user,
                dish_id=dish_id,
                quantity=quantity,
                mode=mode,
                clear_cart=clear_cart,
            ),
        )

    @mcp.tool(title="View Cart", annotations=_READ_ONLY)
    async def view_cart(ctx: Context) -> CartResponse:
        """Return the authenticated user's current cart items, total amount, and estimated delivery ETA."""
        return _run_tool(ctx, lambda db, user: svc_view_cart(db, user))

    @mcp.tool(title="Preview Order", annotations=_MUTATE_NON_DESTRUCTIVE)
    async def preview_order(ctx: Context) -> PreviewOrderResponse:
        """Validate the cart, calculate total and ETA, and issue a 5-minute single-use confirmation_id required by place_order."""
        return _run_tool(ctx, lambda db, user: svc_preview_order(db, user))

    @mcp.tool(title="Place Order", annotations=_DESTRUCTIVE)
    async def place_order(
        ctx: Context,
        confirmation_id: str,
        acknowledge_high_value: bool = False,
    ) -> OrderResponse:
        """Atomically consume confirmation_id and place the order. Requires acknowledge_high_value=true when total exceeds Rs 2,000."""
        return _run_tool(
            ctx,
            lambda db, user: svc_place_order(
                db,
                user,
                confirmation_id=confirmation_id,
                acknowledge_high_value=acknowledge_high_value,
            ),
        )

    @mcp.tool(title="Track Order", annotations=_READ_ONLY)
    async def track_order(ctx: Context, order_id: str) -> OrderResponse:
        """Check live status (PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED / CANCELLED) for one of the user's orders."""
        return _run_tool(ctx, lambda db, user: svc_track_order(db, user, order_id))

    @mcp.tool(title="Cancel Order", annotations=_DESTRUCTIVE)
    async def cancel_order(ctx: Context, order_id: str) -> CancelOrderResponse:
        """Cancel one of the user's orders while it is still PLACED or ACCEPTED."""
        return _run_tool(ctx, lambda db, user: svc_cancel_order(db, user, order_id))

    return mcp


def build_mcp_asgi_app(mcp_server: MCPServer) -> ASGIApp:
    """Build stateless Streamable HTTP ASGI app wrapped in Bearer auth middleware."""
    # Vercel reverse-proxies Host headers and every /mcp call requires Bearer auth (not cookies),
    # so disabling SDK localhost-only Host/Origin checks prevents 421/403 errors on Vercel/Inspector.
    streamable_app = mcp_server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return MCPBearerAuthMiddleware(streamable_app)