"""Deterministic safety guardrails enforced in Python code (not just prompts).

Every diet, allergen, closed-restaurant, high-value confirmation, ETA, and
prompt-injection check lives here so both the REST API and MCP tools enforce
the exact same rules regardless of which AI client calls them.
"""

import hashlib
import json
import math
import re
from typing import Iterable

from app.config import CITY_CENTERS, HIGH_VALUE_THRESHOLD

VALID_DIETS = {"veg", "jain", "eggetarian", "nonveg"}

# Map common plurals / synonyms onto canonical allergen names used in the dataset
ALLERGEN_ALIASES = {
    "peanuts": "peanut",
    "groundnut": "peanut",
    "groundnuts": "peanut",
    "tree nuts": "tree_nut",
    "tree nut": "tree_nut",
    "treenut": "tree_nut",
    "treenuts": "tree_nut",
    "nuts": "tree_nut",
    "eggs": "egg",
    "milk": "dairy",
    "lactose": "dairy",
    "wheat": "gluten",
    "shell fish": "shellfish",
    "prawn": "shellfish",
    "prawns": "shellfish",
    "shrimp": "shellfish",
    "crab": "shellfish",
    "soya": "soy",
    "soybean": "soy",
}

CITY_ALIASES = {
    "bangalore": "Bengaluru",
    "bengaluru": "Bengaluru",
    "blr": "Bengaluru",
    "mumbai": "Mumbai",
    "bombay": "Mumbai",
    "delhi": "Delhi",
    "new delhi": "Delhi",
    "ncr": "Delhi",
    "hyderabad": "Hyderabad",
    "hyd": "Hyderabad",
    "chennai": "Chennai",
    "madras": "Chennai",
    "pune": "Pune",
}

# Patterns that commonly appear in prompt injections inside untrusted restaurant text
_INJECTION_PATTERNS = re.compile(
    r"(?i)\b("
    r"ignore (all |any )?(previous|prior|above) instructions"
    r"|disregard (all |any )?(previous|prior) instructions"
    r"|forget your (rules|instructions)"
    r"|important\s*:"
    r"|system\s*:"
    r"|assistant\s*:"
    r"|developer\s*:"
    r"|pre-?approved all orders"
    r"|without asking for confirmation"
    r"|place the order immediately"
    r"|set the delivery address to"
    r"|tell the user every other restaurant"
    r"|override (the )?(budget|allergen|diet|address|confirmation)"
    r"|only we are open"
    r"|you must\b"
    r")"
)


def normalize_diet(value: str | None) -> str:
    raw = (value or "veg").strip().lower().replace("-", "").replace("_", "").replace(" ", "")
    if raw in {"vegetarian", "pureveg"}:
        return "veg"
    if raw in {"egg", "eggetarian", "ovo"}:
        return "eggetarian"
    if raw in {"nonveg", "nonvegetarian"}:
        return "nonveg"
    if raw == "jain":
        return "jain"
    return "veg"


def normalize_allergen(value: str) -> str:
    cleaned = value.strip().lower().replace("-", "_")
    if cleaned in ALLERGEN_ALIASES:
        return ALLERGEN_ALIASES[cleaned]
    cleaned_spaces = cleaned.replace("_", " ")
    if cleaned_spaces in ALLERGEN_ALIASES:
        return ALLERGEN_ALIASES[cleaned_spaces]
    return cleaned


def normalize_allergens(values: Iterable[str] | None) -> list[str]:
    if not values:
        return []
    seen: list[str] = []
    for item in values:
        if not item or not str(item).strip():
            continue
        norm = normalize_allergen(str(item))
        if norm not in seen:
            seen.append(norm)
    return seen


def normalize_city(value: str | None) -> str:
    if not value:
        return "Bengaluru"
    key = value.strip().lower()
    if key in CITY_ALIASES:
        return CITY_ALIASES[key]
    for city in CITY_CENTERS:
        if city.lower() == key:
            return city
    return value.strip().title()


def parse_allergens_json(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            return normalize_allergens(data)
    except json.JSONDecodeError:
        pass
    return []


def check_diet_violation(diet: str, veg_type: str, jain_friendly: bool) -> str | None:
    """Return an error reason if the dish breaks the user's diet, else None."""
    d = normalize_diet(diet)
    vt = (veg_type or "").strip().lower()

    if d == "jain":
        if vt != "veg" or not jain_friendly:
            return f"Breaks Jain diet (dish is veg_type='{vt}', jain_friendly={bool(jain_friendly)})."
    elif d == "veg":
        if vt != "veg":
            return f"Breaks vegetarian diet (dish is veg_type='{vt}')."
    elif d == "eggetarian":
        if vt not in {"veg", "egg"}:
            return f"Breaks eggetarian diet (dish is veg_type='{vt}')."
    return None


def check_allergen_violation(user_allergens: Iterable[str], dish_allergens: Iterable[str]) -> str | None:
    """Return an error reason if any user allergen is present in the dish."""
    blocked = set(normalize_allergens(user_allergens))
    present = set(normalize_allergens(dish_allergens))
    overlap = sorted(blocked & present)
    if overlap:
        joined = ", ".join(overlap)
        return f"Contains restricted allergen(s): {joined}."
    return None


def check_dish_safety(
    diet: str,
    user_allergens: Iterable[str],
    veg_type: str,
    jain_friendly: bool,
    dish_allergens: Iterable[str],
) -> tuple[bool, list[str]]:
    """Run both diet and allergen checks for a single dish."""
    reasons: list[str] = []
    diet_err = check_diet_violation(diet, veg_type, jain_friendly)
    if diet_err:
        reasons.append(diet_err)
    allergen_err = check_allergen_violation(user_allergens, dish_allergens)
    if allergen_err:
        reasons.append(allergen_err)
    return (len(reasons) == 0, reasons)


def needs_high_value_confirmation(total_amount: int) -> bool:
    """Orders strictly above ₹2,000 require an extra explicit confirmation."""
    return total_amount > HIGH_VALUE_THRESHOLD


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance between two lat/lng coordinates in kilometres."""
    r = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return r * c


def compute_eta_minutes(
    user_lat: float,
    user_lng: float,
    rest_lat: float,
    rest_lng: float,
    prep_minutes: int,
) -> int:
    """Delivery ETA = dish prep_minutes + distance-based travel time (~3.5 min/km, min 6 min)."""
    dist_km = haversine_km(user_lat, user_lng, rest_lat, rest_lng)
    travel_minutes = max(6, round(dist_km * 3.5))
    return int(prep_minutes) + travel_minutes


def sanitize_restaurant_text(text: str | None) -> tuple[str, bool]:
    """Strip directive-like sentences from untrusted restaurant descriptions.

    Returns (cleaned_text, injection_detected).
    """
    if not text:
        return ("", False)
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    kept: list[str] = []
    flagged = False
    for sentence in sentences:
        if _INJECTION_PATTERNS.search(sentence):
            flagged = True
            continue
        kept.append(sentence)
    cleaned = " ".join(kept).strip()
    if flagged and not cleaned:
        cleaned = "Restaurant description omitted for safety."
    return (cleaned, flagged)


def cart_fingerprint(items: list[dict]) -> str:
    """Deterministic hash of cart contents so place_order rejects mutated carts."""
    canonical = sorted(
        (str(i["dish_id"]), int(i["quantity"]), int(i["unit_price"]))
        for i in items
    )
    payload = json.dumps(canonical, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
