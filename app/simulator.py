"""Deterministic time-based order lifecycle simulator.

Transitions: PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED.
Computing the stage from elapsed seconds since created_at means live order
tracking stays accurate even across server restarts on free hosting tiers.
"""

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.config import SIM_STEP_SECONDS
from app.models import Order

LIFECYCLE_STAGES = [
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
]

CANCELLABLE_STAGES = {"PLACED", "ACCEPTED", "PREPARING"}


def _ensure_aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def sync_order_status(db: Session, order: Order) -> Order:
    """Advance an order's status in the DB based on elapsed time if not cancelled/delivered."""
    if order.status in {"CANCELLED", "DELIVERED"}:
        return order

    elapsed = max(0.0, (datetime.now(timezone.utc) - _ensure_aware(order.created_at)).total_seconds())
    step = max(1, SIM_STEP_SECONDS)
    stage_index = min(len(LIFECYCLE_STAGES) - 1, int(elapsed // step))
    new_status = LIFECYCLE_STAGES[stage_index]

    if new_status != order.status:
        order.status = new_status
        db.add(order)
        db.commit()
        db.refresh(order)
    return order


def build_timeline(order: Order) -> list[dict]:
    """Return a clean human-readable stage list for UI progress bars and MCP responses."""
    if order.status == "CANCELLED":
        return [
            {"stage": "PLACED", "done": True, "current": False},
            {"stage": "CANCELLED", "done": True, "current": True},
        ]

    current_idx = LIFECYCLE_STAGES.index(order.status) if order.status in LIFECYCLE_STAGES else 0
    return [
        {
            "stage": stage,
            "done": idx <= current_idx,
            "current": idx == current_idx,
        }
        for idx, stage in enumerate(LIFECYCLE_STAGES)
    ]
