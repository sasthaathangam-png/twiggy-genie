"""FastAPI entry point combining Commerce REST API, /mcp server, SSE streams, and Genie UI."""

import asyncio
import json
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import service
from app.agent import run_agent_turn
from app.auth import get_current_user, hash_password, issue_token, verify_password
from app.config import BASE_DIR, get_llm_settings
from app.db import SessionLocal, get_db, init_db
from app.guardrails import normalize_allergens, normalize_diet
from app.mcp_server import get_mcp_asgi_app, mcp
from app.models import ChatMessage, User
from app.schemas import (
    CancelOrderRequest,
    CartAddRequest,
    CartUpdateRequest,
    ChatRequest,
    EvalTokenRequest,
    LoginRequest,
    PlaceOrderRequest,
    ProfileUpdateRequest,
    SignupRequest,
)
from app.seed import seed_database

STATIC_DIR = BASE_DIR / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    with SessionLocal() as db:
        seed_database(db)
    # FastMCP's streamable HTTP session manager must run inside the ASGI lifespan
    async with mcp.session_manager.run():
        yield


app = FastAPI(
    title="Twiggy Genie API & MCP Server",
    version="1.0.0",
    lifespan=lifespan,
)


@app.exception_handler(service.ServiceError)
async def _service_error_handler(_request: Request, exc: service.ServiceError):
    return JSONResponse(status_code=exc.status_code, content=exc.to_dict())


# ---------------- Health & Info ---------------- #

@app.get("/health")
def health():
    llm = get_llm_settings()
    return {
        "status": "ok",
        "service": "twiggy-genie",
        "mcp_endpoint": "/mcp",
        "llm_provider": llm["provider"],
        "llm_configured": bool(llm["api_key"]),
    }


# ---------------- Auth & Profile (M1) ---------------- #

@app.post("/api/auth/signup", status_code=status.HTTP_201_CREATED)
def signup(payload: SignupRequest, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(status_code=409, detail="An account with this email already exists.")

    city_name, lat, lng, default_addr = service.default_city_location(payload.city)
    user = User(
        email=email,
        name=payload.name.strip(),
        password_hash=hash_password(payload.password),
        diet=normalize_diet(payload.diet),
        allergens_json=json.dumps(normalize_allergens(payload.allergens)),
        city=city_name,
        address=(payload.address or default_addr).strip(),
        lat=lat,
        lng=lng,
        default_budget=payload.default_budget,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    token = issue_token(db, user.id)
    return {"token": token, "user": service.serialize_user(user)}


@app.post("/api/auth/login")
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    user = db.scalar(select(User).where(User.email == email))
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    token = issue_token(db, user.id)
    return {"token": token, "user": service.serialize_user(user)}


@app.get("/api/auth/me")
def get_me(user: User = Depends(get_current_user)):
    return {"user": service.serialize_user(user)}


@app.patch("/api/profile")
def update_profile(
    payload: ProfileUpdateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    updated = service.update_user_profile(db, user, payload.model_dump(exclude_unset=True))
    return {"user": updated}


# ---------------- Automated Evaluation Token Contract ---------------- #

@app.post("/api/eval/token")
def create_eval_token(payload: EvalTokenRequest, db: Session = Depends(get_db)):
    """Create a fresh isolated user with the requested profile and return its MCP bearer token."""
    city_name, lat, lng, default_addr = service.default_city_location(payload.city)
    unique_id = secrets.token_hex(6)
    user = User(
        email=f"eval_{unique_id}@twiggy.local",
        name=f"Eval User {unique_id[:4]}",
        password_hash=hash_password(secrets.token_urlsafe(16)),
        diet=normalize_diet(payload.diet),
        allergens_json=json.dumps(normalize_allergens(payload.allergens)),
        city=city_name,
        address=default_addr,
        lat=lat,
        lng=lng,
        default_budget=int(payload.budget),
        is_eval_user=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    token = issue_token(db, user.id)
    return {"token": token, "user": service.serialize_user(user)}


# ---------------- Commerce API (M2) ---------------- #

@app.get("/api/restaurants")
def api_search_restaurants(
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
    limit: int = Query(default=12, ge=1, le=30),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return service.search_restaurants(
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


@app.get("/api/restaurants/{restaurant_id}/menu")
def api_get_menu(
    restaurant_id: str,
    veg_only: bool = False,
    jain_only: bool = False,
    max_price: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    safe_only: bool = False,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return service.get_menu(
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


@app.get("/api/cart")
def api_view_cart(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return service.view_cart(db, user)


@app.post("/api/cart/items")
def api_add_cart_item(
    payload: CartAddRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return service.add_to_cart(db, user, payload.dish_id, payload.quantity, payload.restaurant_id)


@app.patch("/api/cart/items/{dish_id}")
def api_update_cart_item(
    dish_id: str,
    payload: CartUpdateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return service.update_cart_item(db, user, dish_id, payload.quantity)


@app.delete("/api/cart")
def api_clear_cart(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return service.clear_cart(db, user)


@app.post("/api/orders/preview")
def api_preview_order(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return service.preview_order(db, user)


@app.post("/api/orders")
def api_place_order(
    payload: PlaceOrderRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return service.place_order(db, user, payload.confirmation_id, payload.high_value_confirmed)


@app.get("/api/orders")
def api_list_orders(
    limit: int = Query(default=10, ge=1, le=50),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return service.list_user_orders(db, user, limit=limit)


@app.get("/api/orders/{order_id}")
def api_track_order(
    order_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return service.track_order(db, user, order_id)


@app.post("/api/orders/{order_id}/cancel")
def api_cancel_order(
    order_id: str,
    payload: CancelOrderRequest | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return service.cancel_order(db, user, order_id, payload.reason if payload else None)


@app.get("/api/orders/{order_id}/stream")
async def api_stream_order(
    order_id: str,
    token: str | None = Query(default=None),
    request: Request = None,
):
    """SSE endpoint pushing live simulated order lifecycle updates (G3)."""
    from app.auth import extract_bearer_token, resolve_user_by_token

    raw_token = token or (extract_bearer_token(request.headers.get("Authorization")) if request else None)
    with SessionLocal() as db:
        user = resolve_user_by_token(db, raw_token)
        if not user:
            raise HTTPException(status_code=401, detail="Invalid or missing token.")
        user_id = user.id

    async def event_stream():
        last_status = None
        for _ in range(120):
            if request and await request.is_disconnected():
                break
            with SessionLocal() as db:
                user_obj = db.get(User, user_id)
                if not user_obj:
                    break
                try:
                    data = service.track_order(db, user_obj, order_id)
                except service.ServiceError as exc:
                    yield f"data: {json.dumps(exc.to_dict())}\n\n"
                    break
            if data["status"] != last_status:
                last_status = data["status"]
                yield f"data: {json.dumps(data)}\n\n"
            if data["status"] in {"DELIVERED", "CANCELLED"}:
                break
            await asyncio.sleep(3)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------- Genie Agent Chat (M4, G1) ---------------- #

@app.get("/api/chat/history")
def api_chat_history(
    session_id: str = "default",
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = db.scalars(
        select(ChatMessage)
        .where(ChatMessage.user_id == user.id, ChatMessage.session_id == session_id)
        .order_by(ChatMessage.id.asc())
        .limit(80)
    ).all()
    return {
        "messages": [
            {
                "role": r.role,
                "content": r.content,
                "tool_calls": json.loads(r.tool_calls_json or "[]"),
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ]
    }


@app.delete("/api/chat/history")
def api_clear_chat(
    session_id: str = "default",
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    db.execute(
        delete(ChatMessage).where(ChatMessage.user_id == user.id, ChatMessage.session_id == session_id)
    )
    db.commit()
    return {"ok": True}


@app.post("/api/chat/stream")
def api_chat_stream(
    payload: ChatRequest,
    user: User = Depends(get_current_user),
):
    """Stream Genie reply tokens, tool-call trace, cart updates, and order updates over SSE."""
    user_id = user.id

    def event_stream():
        with SessionLocal() as db:
            current_user = db.get(User, user_id)
            if not current_user:
                yield f"data: {json.dumps({'type': 'error', 'message': 'User not found'})}\n\n"
                return
            for event in run_agent_turn(
                db,
                current_user,
                payload.message,
                session_id=payload.session_id,
                persist=True,
            ):
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------- MCP Endpoint (M3) ---------------- #
# Use pure ASGI middleware instead of app.mount("/mcp") so POST /mcp works directly
# with zero 307 redirect (important for external MCP clients and automated graders).

class _MCPDirectMiddleware:
    def __init__(self, asgi_app, mcp_app):
        self.asgi_app = asgi_app
        self.mcp_app = mcp_app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path") in {"/mcp", "/mcp/"}:
            await self.mcp_app(scope, receive, send)
            return
        await self.asgi_app(scope, receive, send)


app.add_middleware(_MCPDirectMiddleware, mcp_app=get_mcp_asgi_app())


# ---------------- Static Genie Web App ---------------- #

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def serve_index():
    index_path = Path(STATIC_DIR) / "index.html"
    if index_path.exists():
        return FileResponse(str(index_path))
    return {"message": "Twiggy Genie API is running. MCP endpoint: /mcp"}
