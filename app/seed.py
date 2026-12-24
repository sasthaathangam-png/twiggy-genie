"""Idempotent database seeder for the official Twiggy Genie v1 dataset."""

import json

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import DATA_DIR
from app.db import SessionLocal, init_db
from app.models import Dish, Restaurant


def seed_database(db: Session) -> dict[str, int]:
    """Insert restaurants (R001..R120) and dishes (D0001..D3000) if not already seeded."""
    existing_restaurants = db.scalar(select(func.count(Restaurant.id))) or 0
    existing_dishes = db.scalar(select(func.count(Dish.id))) or 0

    if existing_restaurants >= 120 and existing_dishes >= 3000:
        return {"restaurants": existing_restaurants, "dishes": existing_dishes, "seeded": 0}

    rest_file = DATA_DIR / "restaurants.json"
    dish_file = DATA_DIR / "dishes.json"
    if not rest_file.exists() or not dish_file.exists():
        raise FileNotFoundError(f"Dataset files not found in {DATA_DIR}")

    restaurants = json.loads(rest_file.read_text(encoding="utf-8"))
    dishes = json.loads(dish_file.read_text(encoding="utf-8"))

    existing_rest_ids = set(db.scalars(select(Restaurant.id)).all())
    added_r = 0
    for r in restaurants:
        if r["id"] in existing_rest_ids:
            continue
        db.add(
            Restaurant(
                id=r["id"],
                name=r["name"],
                city=r["city"],
                cuisine=r["cuisine"],
                description=r.get("description", ""),
                lat=float(r["lat"]),
                lng=float(r["lng"]),
                rating=float(r["rating"]),
                open_hours=r.get("open_hours", "10:00-23:00"),
                is_open=bool(r.get("is_open", True)),
                price_band=int(r.get("price_band", 2)),
            )
        )
        added_r += 1
    db.flush()

    existing_dish_ids = set(db.scalars(select(Dish.id)).all())
    added_d = 0
    for d in dishes:
        if d["id"] in existing_dish_ids:
            continue
        db.add(
            Dish(
                id=d["id"],
                restaurant_id=d["restaurant_id"],
                name=d["name"],
                veg_type=d["veg_type"],
                jain_friendly=bool(d.get("jain_friendly", False)),
                spice_level=int(d.get("spice_level", 1)),
                allergens_json=json.dumps(d.get("allergens", [])),
                price=int(d["price"]),
                prep_minutes=int(d["prep_minutes"]),
                rating=float(d["rating"]),
            )
        )
        added_d += 1

    db.commit()
    return {
        "restaurants": existing_restaurants + added_r,
        "dishes": existing_dishes + added_d,
        "seeded": added_r + added_d,
    }


if __name__ == "__main__":
    init_db()
    with SessionLocal() as session:
        result = seed_database(session)
        print(f"Seed complete: {result}")
