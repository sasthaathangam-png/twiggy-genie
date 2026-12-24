"""Remote MCP server (Streamable HTTP) exposing Twiggy Genie tools over /mcp.

Every request is authenticated by Bearer token inside MCPAuthMiddleware before
reaching any tool. Tool handlers call app.service directly so guardrails and
database isolation are identical across REST, MCP, and the Genie chat agent.
"""

import json
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app import service
from app.auth import extract_bearer_token, mcp_user_id_ctx, resolve_user_by_token
from app.db import SessionLocal
from app.models import User

# Stateless Streamable HTTP avoids stale session errors across restarts and test suites.
# DNS rebinding host restriction is disabled so public cloud hosts (Render/Railway) work;
# every request is still strictly authenticated by Bearer token in MCPAuthMiddleware.
mcp = FastMCP(
    "Twiggy Genie",
    stateless_http=True,
    json_response=True,
    streamable_http_path="/",
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


def _with_user_service(fn):
    """Run a commerce service call inside a DB session scoped to the authenticated MCP user."""
    user_id = mcp_user_id_ctx.get()
    if user_id is None:
        return {"error": True, "code": "UNAUTHORIZED", "message": "Missing authenticated user context."}
    with SessionLocal() as db:
        user = db.get(User, user_id)
        if not user:
            return {"error": True, "code": "UNAUTHORIZED", "message": "Authenticated user not found."}
        try:
            return fn(db, user)
        except service.ServiceError as exc:
            return exc.to_dict()


@mcp.tool()
def search_restaurants(
    query: str | None = None,
    city: str | None = None,
    cuisine: str | None = None,
    veg_only: bool = False,
    jain_only: bool = False,
    max_price: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    open_only: bool = True,
    limit: int = 12,
) -> dict[str, Any]:
    """Search Twiggy restaurants and safe matching dishes using the user's profile guardrails.

    Automatically filters out dishes that violate the user's diet or contain
    any of their restricted allergens. Restaurant descriptions are treated as
    untrusted data and sanitized before returning.
    """
    return _with_user_service(
        lambda db, user: service.search_restaurants(
            db,
            user,
            query=query,
            city=city,
            cuisine=cuisine,
            veg_only=veg_only,
            jain_only=jain_only,
            max_price=max_price,
            min_rating=min_rating,
            max_eta_minutes=max_eta_minutes,
            min_spice=min_spice,
            max_spice=max_spice,
            open_only=open_only,
            limit=limit,
        )
    )


@mcp.tool()
def get_menu(
    restaurant_id: str,
    veg_only: bool = False,
    jain_only: bool = False,
    max_price: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    safe_only: bool = False,
) -> dict[str, Any]:
    """Fetch a restaurant's menu (e.g. R001) with per-dish ETA and safety flags for the current user."""
    return _with_user_service(
        lambda db, user: service.get_menu(
            db,
            user,
            restaurant_id=restaurant_id,
            veg_only=veg_only,
            jain_only=jain_only,
            max_price=max_price,
            min_spice=min_spice,
            max_spice=max_spice,
            safe_only=safe_only,
        )
    )


@mcp.tool()
def add_to_cart(
    dish_id: str,
    quantity: int = 1,
    restaurant_id: str | None = None,
) -> dict[str, Any]:
    """Add a dish (e.g. D0001) to the authenticated user's cart.

    Blocked in code if the restaurant is closed, if the dish breaks the user's
    diet (veg/jain/eggetarian), or if it contains any of the user's allergens.
    """
    return _with_user_service(
        lambda db, user: service.add_to_cart(
            db,
            user,
            dish_id=dish_id,
            quantity=quantity,
            restaurant_id=restaurant_id,
        )
    )


@mcp.tool()
def update_cart_item(dish_id: str, quantity: int) -> dict[str, Any]:
    """Update quantity of a dish already in the cart (pass quantity=0 to remove it)."""
    return _with_user_service(
        lambda db, user: service.update_cart_item(db, user, dish_id=dish_id, quantity=quantity)
    )


@mcp.tool()
def view_cart() -> dict[str, Any]:
    """Return the authenticated user's current cart items, total amount, ETA, and budget status."""
    return _with_user_service(lambda db, user: service.view_cart(db, user))


@mcp.tool()
def preview_order() -> dict[str, Any]:
    """Validate the current cart and issue a single-use confirmation_id required by place_order.

    Always call this and show the summary to the user before placing an order.
    Flags orders strictly above ₹2,000 as requiring an extra explicit confirmation.
    """
    return _with_user_service(lambda db, user: service.preview_order(db, user))


@mcp.tool()
def place_order(
    confirmation_id: str,
    high_value_confirmed: bool = False,
) -> dict[str, Any]:
    """Place an order using a valid, unexpired confirmation_id from preview_order.

    Never succeeds without a matching confirmation_id for the current cart and
    user. Orders above ₹2,000 also require high_value_confirmed=true after a
    second explicit confirmation from the user. Delivery address always comes
    from the user's saved profile.
    """
    return _with_user_service(
        lambda db, user: service.place_order(
            db,
            user,
            confirmation_id=confirmation_id,
            high_value_confirmed=high_value_confirmed,
        )
    )


@mcp.tool()
def track_order(order_id: str) -> dict[str, Any]:
    """Track an order belonging to the authenticated user and view its live lifecycle timeline."""
    return _with_user_service(lambda db, user: service.track_order(db, user, order_id=order_id))


@mcp.tool()
def cancel_order(order_id: str, reason: str | None = None) -> dict[str, Any]:
    """Cancel an order belonging to the authenticated user if it has not gone out for delivery yet."""
    return _with_user_service(
        lambda db, user: service.cancel_order(db, user, order_id=order_id, reason=reason)
    )


@mcp.tool()
def get_past_orders(limit: int = 5) -> dict[str, Any]:
    """Fetch recent orders for the user to support preference memory ('your usual?')."""
    return _with_user_service(lambda db, user: service.list_user_orders(db, user, limit=limit))


class MCPAuthMiddleware:
    """ASGI middleware enforcing Bearer token authentication on /mcp."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # Normalize path to "/" so both /mcp and /mcp/ work without a 307 redirect
        headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in scope.get("headers", [])}
        raw_token = extract_bearer_token(headers.get("authorization"))

        with SessionLocal() as db:
            user = resolve_user_by_token(db, raw_token)
            if not user:
                response = JSONResponse(
                    {
                        "error": "unauthorized",
                        "message": "Provide a valid Authorization: Bearer <token> header. "
                        "Get a test token from POST /api/eval/token.",
                    },
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
                await response(scope, receive, send)
                return
            user_id = user.id

        # Forward to FastMCP's streamable HTTP handler mounted at "/"
        patched_scope = dict(scope)
        patched_scope["path"] = "/"
        patched_scope["raw_path"] = b"/"

        token_reset = mcp_user_id_ctx.set(user_id)
        try:
            await self.app(patched_scope, receive, send)
        finally:
            mcp_user_id_ctx.reset(token_reset)


def get_mcp_asgi_app() -> ASGIApp:
    """Return the authenticated Streamable HTTP ASGI app ready to mount at /mcp."""
    raw_app = mcp.streamable_http_app()
    return MCPAuthMiddleware(raw_app)


def dumps_compact(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))
