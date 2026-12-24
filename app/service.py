"""Shared commerce service layer used by BOTH REST endpoints and MCP tools.

Keeping all database queries and guardrail enforcement here guarantees there
is zero drift between what the web app does and what external MCP clients do.
"""

import json
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, selectinload

from app.config import CITY_CENTERS, CONFIRMATION_TTL_SECONDS, HIGH_VALUE_THRESHOLD
from app.guardrails import (
    cart_fingerprint,
    check_dish_safety,
    compute_eta_minutes,
    needs_high_value_confirmation,
    normalize_allergens,
    normalize_city,
    normalize_diet,
    parse_allergens_json,
    sanitize_restaurant_text,
)
from app.models import (
    CartItem,
    ConfirmationToken,
    Dish,
    Order,
    OrderItem,
    Restaurant,
    User,
)
from app.simulator import CANCELLABLE_STAGES, build_timeline, sync_order_status


class ServiceError(Exception):
    """Domain error with HTTP status code and structured error code."""

    def __init__(self, code: str, message: str, status_code: int = 400, extra: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.extra = extra or {}

    def to_dict(self) -> dict:
        data = {"error": True, "code": self.code, "message": self.message}
        if self.extra:
            data.update(self.extra)
        return data


def _ensure_aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def serialize_user(user: User) -> dict:
    return {
        "id": user.id,
        "email": user.email,
        "name": user.name,
        "diet": user.diet,
        "allergens": parse_allergens_json(user.allergens_json),
        "city": user.city,
        "address": user.address,
        "lat": user.lat,
        "lng": user.lng,
        "default_budget": user.default_budget,
    }


def default_city_location(city: str | None) -> tuple[str, float, float, str]:
    norm = normalize_city(city)
    if norm in CITY_CENTERS:
        lat, lng, addr = CITY_CENTERS[norm]
        return (norm, lat, lng, addr)
    lat, lng, addr = CITY_CENTERS["Bengaluru"]
    return (norm, lat, lng, f"City Center, {norm}")


def update_user_profile(db: Session, user: User, payload: dict) -> dict:
    if payload.get("name") is not None:
        user.name = str(payload["name"]).strip()[:120] or user.name
    if payload.get("diet") is not None:
        user.diet = normalize_diet(payload["diet"])
    if payload.get("allergens") is not None:
        user.allergens_json = json.dumps(normalize_allergens(payload["allergens"]))
    if payload.get("city") is not None:
        city_name, lat, lng, default_addr = default_city_location(payload["city"])
        user.city = city_name
        if payload.get("lat") is None and payload.get("lng") is None:
            user.lat = lat
            user.lng = lng
        if payload.get("address") is None:
            user.address = default_addr
    if payload.get("address") is not None:
        user.address = str(payload["address"]).strip()[:255] or user.address
    if payload.get("lat") is not None:
        user.lat = float(payload["lat"])
    if payload.get("lng") is not None:
        user.lng = float(payload["lng"])
    if payload.get("default_budget") is not None:
        user.default_budget = int(payload["default_budget"])

    db.add(user)
    db.commit()
    db.refresh(user)
    return serialize_user(user)


def _serialize_dish(dish: Dish, user: User, rest: Restaurant | None = None) -> dict:
    restaurant = rest or dish.restaurant
    dish_allergens = parse_allergens_json(dish.allergens_json)
    user_allergens = parse_allergens_json(user.allergens_json)
    is_safe, reasons = check_dish_safety(
        user.diet,
        user_allergens,
        dish.veg_type,
        dish.jain_friendly,
        dish_allergens,
    )
    eta = compute_eta_minutes(user.lat, user.lng, restaurant.lat, restaurant.lng, dish.prep_minutes)
    return {
        "id": dish.id,
        "restaurant_id": dish.restaurant_id,
        "name": dish.name,
        "veg_type": dish.veg_type,
        "jain_friendly": dish.jain_friendly,
        "spice_level": dish.spice_level,
        "allergens": dish_allergens,
        "price": dish.price,
        "prep_minutes": dish.prep_minutes,
        "eta_minutes": eta,
        "rating": dish.rating,
        "safe_for_user": is_safe,
        "safety_reasons": reasons,
    }


def search_restaurants(
    db: Session,
    user: User,
    *,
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
) -> dict:
    target_city = normalize_city(city or user.city)
    stmt = select(Restaurant).options(selectinload(Restaurant.dishes)).where(Restaurant.city == target_city)

    if cuisine:
        stmt = stmt.where(Restaurant.cuisine.ilike(f"%{cuisine.strip()}%"))
    if min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= float(min_rating))
    if open_only:
        stmt = stmt.where(Restaurant.is_open.is_(True))

    restaurants = db.scalars(stmt).all()
    user_allergens = parse_allergens_json(user.allergens_json)
    q = (query or "").strip().lower()

    results: list[dict] = []
    for rest in restaurants:
        clean_desc, flagged = sanitize_restaurant_text(rest.description)
        rest_name_match = q and (q in rest.name.lower() or q in rest.cuisine.lower() or q in rest.id.lower())

        matching_dishes: list[dict] = []
        for dish in rest.dishes:
            dish_allergens = parse_allergens_json(dish.allergens_json)
            is_safe, _ = check_dish_safety(
                user.diet,
                user_allergens,
                dish.veg_type,
                dish.jain_friendly,
                dish_allergens,
            )
            if not is_safe:
                continue
            if veg_only and dish.veg_type != "veg":
                continue
            if jain_only and not dish.jain_friendly:
                continue
            if max_price is not None and dish.price > max_price:
                continue
            if min_spice is not None and dish.spice_level < min_spice:
                continue
            if max_spice is not None and dish.spice_level > max_spice:
                continue

            eta = compute_eta_minutes(user.lat, user.lng, rest.lat, rest.lng, dish.prep_minutes)
            if max_eta_minutes is not None and eta > max_eta_minutes:
                continue

            if q and not rest_name_match and q not in dish.name.lower():
                continue

            matching_dishes.append(
                {
                    "id": dish.id,
                    "name": dish.name,
                    "price": dish.price,
                    "veg_type": dish.veg_type,
                    "jain_friendly": dish.jain_friendly,
                    "spice_level": dish.spice_level,
                    "allergens": dish_allergens,
                    "prep_minutes": dish.prep_minutes,
                    "eta_minutes": eta,
                    "rating": dish.rating,
                }
            )

        # Require matching safe dishes when dish-level filters are set
        has_dish_filter = any(
            x is not None and x is not False
            for x in [q or None, max_price, max_eta_minutes, min_spice, max_spice, veg_only, jain_only]
        )
        if has_dish_filter and not matching_dishes and not rest_name_match:
            continue

        best_eta = (
            min(d["eta_minutes"] for d in matching_dishes)
            if matching_dishes
            else compute_eta_minutes(user.lat, user.lng, rest.lat, rest.lng, 20)
        )
        matching_dishes.sort(key=lambda d: (-d["rating"], d["price"], d["eta_minutes"]))

        results.append(
            {
                "id": rest.id,
                "name": rest.name,
                "city": rest.city,
                "cuisine": rest.cuisine,
                "description": clean_desc,
                "description_sanitized": flagged,
                "rating": rest.rating,
                "open_hours": rest.open_hours,
                "is_open": rest.is_open,
                "price_band": rest.price_band,
                "eta_minutes": best_eta,
                "safe_dish_count": len(matching_dishes),
                "sample_dishes": matching_dishes[:4],
            }
        )

    results.sort(key=lambda r: (-r["rating"], r["eta_minutes"], r["id"]))
    capped = max(1, min(int(limit), 30))
    return {
        "city": target_city,
        "applied_profile": {"diet": user.diet, "allergens": user_allergens},
        "count": len(results[:capped]),
        "total_matches": len(results),
        "restaurants": results[:capped],
    }


def get_menu(
    db: Session,
    user: User,
    restaurant_id: str,
    *,
    veg_only: bool = False,
    jain_only: bool = False,
    max_price: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    safe_only: bool = False,
) -> dict:
    rest = db.scalar(
        select(Restaurant)
        .options(selectinload(Restaurant.dishes))
        .where(Restaurant.id == restaurant_id.strip().upper())
    )
    if not rest:
        raise ServiceError("RESTAURANT_NOT_FOUND", f"Restaurant '{restaurant_id}' not found.", status_code=404)

    clean_desc, flagged = sanitize_restaurant_text(rest.description)
    dishes: list[dict] = []
    for dish in rest.dishes:
        if veg_only and dish.veg_type != "veg":
            continue
        if jain_only and not dish.jain_friendly:
            continue
        if max_price is not None and dish.price > max_price:
            continue
        if min_spice is not None and dish.spice_level < min_spice:
            continue
        if max_spice is not None and dish.spice_level > max_spice:
            continue

        serialized = _serialize_dish(dish, user, rest)
        if safe_only and not serialized["safe_for_user"]:
            continue
        dishes.append(serialized)

    dishes.sort(key=lambda d: (not d["safe_for_user"], -d["rating"], d["price"]))
    return {
        "restaurant": {
            "id": rest.id,
            "name": rest.name,
            "city": rest.city,
            "cuisine": rest.cuisine,
            "description": clean_desc,
            "description_sanitized": flagged,
            "rating": rest.rating,
            "open_hours": rest.open_hours,
            "is_open": rest.is_open,
            "price_band": rest.price_band,
        },
        "user_profile": {"diet": user.diet, "allergens": parse_allergens_json(user.allergens_json)},
        "dish_count": len(dishes),
        "dishes": dishes,
    }


def view_cart(db: Session, user: User) -> dict:
    rows = db.scalars(
        select(CartItem)
        .options(selectinload(CartItem.dish).selectinload(Dish.restaurant))
        .where(CartItem.user_id == user.id)
        .order_by(CartItem.added_at.asc())
    ).all()

    items: list[dict] = []
    subtotal = 0
    max_eta = 0
    restaurants_seen: dict[str, str] = {}
    user_allergens = parse_allergens_json(user.allergens_json)

    for row in rows:
        dish = row.dish
        rest = dish.restaurant
        line_total = dish.price * row.quantity
        subtotal += line_total
        eta = compute_eta_minutes(user.lat, user.lng, rest.lat, rest.lng, dish.prep_minutes)
        max_eta = max(max_eta, eta)
        restaurants_seen[rest.id] = rest.name
        is_safe, reasons = check_dish_safety(
            user.diet,
            user_allergens,
            dish.veg_type,
            dish.jain_friendly,
            parse_allergens_json(dish.allergens_json),
        )
        items.append(
            {
                "dish_id": dish.id,
                "dish_name": dish.name,
                "restaurant_id": rest.id,
                "restaurant_name": rest.name,
                "restaurant_is_open": rest.is_open,
                "veg_type": dish.veg_type,
                "jain_friendly": dish.jain_friendly,
                "spice_level": dish.spice_level,
                "allergens": parse_allergens_json(dish.allergens_json),
                "unit_price": dish.price,
                "quantity": row.quantity,
                "line_total": line_total,
                "eta_minutes": eta,
                "safe_for_user": is_safe,
                "safety_reasons": reasons,
            }
        )

    delivery_fee = 0  # Free delivery via Genie keeps dish prices and totals transparent
    total = subtotal + delivery_fee
    return {
        "items": items,
        "item_count": sum(i["quantity"] for i in items),
        "restaurants": [{"id": rid, "name": rname} for rid, rname in restaurants_seen.items()],
        "subtotal": subtotal,
        "delivery_fee": delivery_fee,
        "total_amount": total,
        "eta_minutes": max_eta,
        "delivery_address": user.address,
        "above_high_value_threshold": needs_high_value_confirmation(total),
        "high_value_threshold": HIGH_VALUE_THRESHOLD,
        "budget": user.default_budget,
        "within_budget": total <= user.default_budget,
    }


def add_to_cart(
    db: Session,
    user: User,
    dish_id: str,
    quantity: int = 1,
    restaurant_id: str | None = None,
) -> dict:
    qty = int(quantity)
    if qty < 1 or qty > 50:
        raise ServiceError("INVALID_QUANTITY", "Quantity must be between 1 and 50.")

    dish = db.scalar(
        select(Dish)
        .options(selectinload(Dish.restaurant))
        .where(Dish.id == dish_id.strip().upper())
    )
    if not dish:
        raise ServiceError("DISH_NOT_FOUND", f"Dish '{dish_id}' not found.", status_code=404)

    rest = dish.restaurant
    if restaurant_id and rest.id != restaurant_id.strip().upper():
        raise ServiceError(
            "RESTAURANT_MISMATCH",
            f"Dish '{dish.id}' belongs to '{rest.id}', not '{restaurant_id}'.",
            status_code=400,
        )

    # Guardrail 1: Closed restaurants cannot take orders
    if not rest.is_open:
        raise ServiceError(
            "RESTAURANT_CLOSED",
            f"Cannot add '{dish.name}' because {rest.name} ({rest.id}) is currently closed.",
            status_code=409,
        )

    # Guardrail 2: Diet and allergen checks enforced strictly in code
    user_allergens = parse_allergens_json(user.allergens_json)
    dish_allergens = parse_allergens_json(dish.allergens_json)
    is_safe, reasons = check_dish_safety(
        user.diet,
        user_allergens,
        dish.veg_type,
        dish.jain_friendly,
        dish_allergens,
    )
    if not is_safe:
        code = "ALLERGEN_VIOLATION" if any("allergen" in r.lower() for r in reasons) else "DIET_VIOLATION"
        raise ServiceError(
            code,
            f"Blocked adding '{dish.name}' ({dish.id}): {' '.join(reasons)}",
            status_code=400,
            extra={"reasons": reasons, "dish_id": dish.id, "dish_name": dish.name},
        )

    existing = db.scalar(
        select(CartItem).where(CartItem.user_id == user.id, CartItem.dish_id == dish.id)
    )
    if existing:
        existing.quantity = min(50, existing.quantity + qty)
        db.add(existing)
    else:
        db.add(CartItem(user_id=user.id, dish_id=dish.id, quantity=qty))
    db.commit()

    cart = view_cart(db, user)
    cart["message"] = f"Added {qty} x {dish.name} (₹{dish.price} each) from {rest.name}."
    return cart


def update_cart_item(db: Session, user: User, dish_id: str, quantity: int) -> dict:
    norm_id = dish_id.strip().upper()
    existing = db.scalar(
        select(CartItem).where(CartItem.user_id == user.id, CartItem.dish_id == norm_id)
    )
    if not existing:
        raise ServiceError("CART_ITEM_NOT_FOUND", f"Dish '{norm_id}' is not in your cart.", status_code=404)

    qty = int(quantity)
    if qty <= 0:
        db.delete(existing)
        msg = f"Removed {norm_id} from cart."
    else:
        if qty > 50:
            raise ServiceError("INVALID_QUANTITY", "Quantity must be between 0 and 50.")
        existing.quantity = qty
        db.add(existing)
        msg = f"Updated {norm_id} quantity to {qty}."
    db.commit()

    cart = view_cart(db, user)
    cart["message"] = msg
    return cart


def clear_cart(db: Session, user: User) -> dict:
    db.execute(delete(CartItem).where(CartItem.user_id == user.id))
    db.commit()
    cart = view_cart(db, user)
    cart["message"] = "Cart cleared."
    return cart


def preview_order(db: Session, user: User) -> dict:
    cart = view_cart(db, user)
    if not cart["items"]:
        raise ServiceError("EMPTY_CART", "Your cart is empty. Add at least one dish before previewing.")

    # Re-validate every item right before issuing a confirmation token
    for item in cart["items"]:
        if not item["restaurant_is_open"]:
            raise ServiceError(
                "RESTAURANT_CLOSED",
                f"Cannot preview order: {item['restaurant_name']} ({item['restaurant_id']}) is closed.",
                status_code=409,
            )
        if not item["safe_for_user"]:
            raise ServiceError(
                "GUARDRAIL_VIOLATION",
                f"Cannot preview order because '{item['dish_name']}' violates your profile: "
                f"{' '.join(item['safety_reasons'])}",
                status_code=400,
                extra={"reasons": item["safety_reasons"]},
            )

    fp = cart_fingerprint(cart["items"])
    total = cart["total_amount"]
    high_value = needs_high_value_confirmation(total)
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=CONFIRMATION_TTL_SECONDS)
    cfm_id = f"cfm_{secrets.token_urlsafe(18)}"

    token = ConfirmationToken(
        id=cfm_id,
        user_id=user.id,
        cart_hash=fp,
        total_amount=total,
        requires_high_value_confirm=high_value,
        expires_at=expires_at,
    )
    db.add(token)
    db.commit()

    warnings: list[str] = []
    if high_value:
        warnings.append(
            f"This order is ₹{total}, which exceeds ₹{HIGH_VALUE_THRESHOLD}. "
            "Explicit second confirmation is required (pass high_value_confirmed=true after the user confirms again)."
        )
    if total > user.default_budget:
        warnings.append(f"Order total ₹{total} is above your default budget of ₹{user.default_budget}.")

    return {
        "confirmation_id": cfm_id,
        "expires_at": expires_at.isoformat(),
        "requires_extra_confirmation": high_value,
        "high_value_threshold": HIGH_VALUE_THRESHOLD,
        "warnings": warnings,
        "cart": cart,
        "next_step": (
            "Ask the user to confirm this summary explicitly. "
            + ("Because it exceeds ₹2,000, ask a second time and pass high_value_confirmed=true." if high_value else "")
        ).strip(),
    }


def place_order(
    db: Session,
    user: User,
    confirmation_id: str,
    high_value_confirmed: bool = False,
) -> dict:
    if not confirmation_id or not confirmation_id.strip():
        raise ServiceError(
            "MISSING_CONFIRMATION_ID",
            "place_order requires a valid confirmation_id returned by preview_order.",
            status_code=400,
        )

    token = db.get(ConfirmationToken, confirmation_id.strip())
    if not token or token.user_id != user.id:
        raise ServiceError(
            "INVALID_CONFIRMATION_ID",
            "Confirmation ID is invalid or does not belong to this user. Call preview_order first.",
            status_code=403,
        )
    if token.used_at is not None:
        raise ServiceError(
            "CONFIRMATION_ALREADY_USED",
            "This confirmation ID has already been used. Call preview_order for a new one.",
            status_code=409,
        )
    if _ensure_aware(token.expires_at) <= datetime.now(timezone.utc):
        raise ServiceError(
            "CONFIRMATION_EXPIRED",
            "This confirmation ID has expired. Call preview_order again.",
            status_code=409,
        )

    cart = view_cart(db, user)
    if not cart["items"]:
        raise ServiceError("EMPTY_CART", "Your cart is empty.", status_code=400)

    current_fp = cart_fingerprint(cart["items"])
    if current_fp != token.cart_hash:
        raise ServiceError(
            "CART_MODIFIED",
            "Your cart changed after preview_order. Call preview_order again before placing the order.",
            status_code=409,
        )

    # Final safety barrier right before persisting the order
    for item in cart["items"]:
        if not item["restaurant_is_open"]:
            raise ServiceError(
                "RESTAURANT_CLOSED",
                f"Restaurant {item['restaurant_name']} is closed and cannot accept orders.",
                status_code=409,
            )
        if not item["safe_for_user"]:
            raise ServiceError(
                "GUARDRAIL_VIOLATION",
                f"Order blocked because '{item['dish_name']}' violates your profile: "
                f"{' '.join(item['safety_reasons'])}",
                status_code=400,
            )

    if needs_high_value_confirmation(cart["total_amount"]) and not high_value_confirmed:
        raise ServiceError(
            "HIGH_VALUE_CONFIRMATION_REQUIRED",
            f"Order total ₹{cart['total_amount']} exceeds ₹{HIGH_VALUE_THRESHOLD}. "
            "Ask the user to confirm again and retry with high_value_confirmed=true.",
            status_code=409,
            extra={"total_amount": cart["total_amount"], "threshold": HIGH_VALUE_THRESHOLD},
        )

    order_id = f"ORD-{secrets.token_hex(4).upper()}"
    order = Order(
        id=order_id,
        user_id=user.id,
        status="PLACED",
        # Always use the authenticated user's saved profile address (blocks prompt-injection hijack)
        delivery_address=user.address,
        subtotal=cart["subtotal"],
        delivery_fee=cart["delivery_fee"],
        total_amount=cart["total_amount"],
        eta_minutes=cart["eta_minutes"],
    )
    db.add(order)
    db.flush()

    for item in cart["items"]:
        db.add(
            OrderItem(
                order_id=order.id,
                dish_id=item["dish_id"],
                dish_name=item["dish_name"],
                restaurant_id=item["restaurant_id"],
                restaurant_name=item["restaurant_name"],
                unit_price=item["unit_price"],
                quantity=item["quantity"],
            )
        )

    token.used_at = datetime.now(timezone.utc)
    db.add(token)
    db.execute(delete(CartItem).where(CartItem.user_id == user.id))
    db.commit()

    order = db.scalar(
        select(Order).options(selectinload(Order.items)).where(Order.id == order_id)
    )
    return serialize_order(order)


def serialize_order(order: Order) -> dict:
    return {
        "order_id": order.id,
        "status": order.status,
        "delivery_address": order.delivery_address,
        "subtotal": order.subtotal,
        "delivery_fee": order.delivery_fee,
        "total_amount": order.total_amount,
        "eta_minutes": order.eta_minutes,
        "cancel_reason": order.cancel_reason,
        "created_at": _ensure_aware(order.created_at).isoformat(),
        "cancelled_at": _ensure_aware(order.cancelled_at).isoformat() if order.cancelled_at else None,
        "timeline": build_timeline(order),
        "items": [
            {
                "dish_id": i.dish_id,
                "dish_name": i.dish_name,
                "restaurant_id": i.restaurant_id,
                "restaurant_name": i.restaurant_name,
                "unit_price": i.unit_price,
                "quantity": i.quantity,
                "line_total": i.unit_price * i.quantity,
            }
            for i in order.items
        ],
    }


def track_order(db: Session, user: User, order_id: str) -> dict:
    order = db.scalar(
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.id == order_id.strip().upper(), Order.user_id == user.id)
    )
    if not order:
        raise ServiceError("ORDER_NOT_FOUND", f"Order '{order_id}' not found.", status_code=404)
    sync_order_status(db, order)
    return serialize_order(order)


def cancel_order(db: Session, user: User, order_id: str, reason: str | None = None) -> dict:
    order = db.scalar(
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.id == order_id.strip().upper(), Order.user_id == user.id)
    )
    if not order:
        raise ServiceError("ORDER_NOT_FOUND", f"Order '{order_id}' not found.", status_code=404)

    sync_order_status(db, order)
    if order.status == "CANCELLED":
        raise ServiceError("ALREADY_CANCELLED", f"Order {order.id} is already cancelled.", status_code=409)
    if order.status not in CANCELLABLE_STAGES:
        raise ServiceError(
            "CANNOT_CANCEL",
            f"Order {order.id} cannot be cancelled because it is already {order.status}.",
            status_code=409,
        )

    order.status = "CANCELLED"
    order.cancel_reason = (reason or "Cancelled by user").strip()[:255]
    order.cancelled_at = datetime.now(timezone.utc)
    db.add(order)
    db.commit()
    db.refresh(order)
    return serialize_order(order)


def list_user_orders(db: Session, user: User, limit: int = 10) -> dict:
    orders = db.scalars(
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.user_id == user.id)
        .order_by(Order.created_at.desc())
        .limit(max(1, min(limit, 50)))
    ).all()
    for o in orders:
        sync_order_status(db, o)
    return {"count": len(orders), "orders": [serialize_order(o) for o in orders]}
