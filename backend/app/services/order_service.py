"""Order status transition rules, timeline history, and customer access helpers."""
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from .. import models

ALLOWED_STATUSES = (
    "PLACED",
    "CONFIRMED",
    "PROCESSING",
    "SHIPPED",
    "DELIVERED",
    "CANCELLED",
)

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "PLACED": {"CONFIRMED", "PROCESSING", "CANCELLED"},
    "CONFIRMED": {"PROCESSING", "SHIPPED", "CANCELLED"},
    "PROCESSING": {"SHIPPED", "CANCELLED"},
    "SHIPPED": {"DELIVERED"},
    "DELIVERED": set(),
    "CANCELLED": set(),
}


def validate_status_transition(current_status: str, target_status: str) -> None:
    cur = (current_status or "PLACED").upper()
    tgt = (target_status or "").upper()
    if tgt not in ALLOWED_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unsupported order status '{tgt}'.",
        )
    if cur == tgt:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Order is already in '{cur}' status.",
        )
    allowed = ALLOWED_TRANSITIONS.get(cur, set())
    if tgt not in allowed:
        allowed_str = ", ".join(sorted(allowed)) if allowed else "none (terminal state)"
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Invalid status transition from '{cur}' to '{tgt}'. Allowed transitions: {allowed_str}.",
        )


def transition_order_status(
    db: Session,
    order: models.Order,
    target_status: str,
    changed_by: str,
    note: str | None = None,
) -> tuple[models.Order, models.OrderStatusHistory]:
    current_status = (order.status or "PLACED").upper()
    new_status = target_status.upper()
    validate_status_transition(current_status, new_status)

    now = datetime.now(timezone.utc).replace(tzinfo=None)

    # Restore stock safely if cancelling an active order
    if new_status == "CANCELLED" and current_status != "CANCELLED":
        product = (
            db.query(models.Product)
            .filter(models.Product.sku == order.product_sku)
            .first()
        )
        if product:
            product.stock += int(order.quantity)

    order.status = new_status
    order.updated_at = now

    history = models.OrderStatusHistory(
        order_id=order.order_id,
        from_status=current_status,
        to_status=new_status,
        changed_by=changed_by,
        note=note.strip() if note else None,
        created_at=now,
    )
    db.add(history)
    db.commit()
    db.refresh(order)
    db.refresh(history)
    return order, history


def get_order_timeline(db: Session, order_id: str) -> list[dict[str, Any]]:
    rows = (
        db.query(models.OrderStatusHistory)
        .filter(models.OrderStatusHistory.order_id == order_id)
        .order_by(models.OrderStatusHistory.created_at.asc(), models.OrderStatusHistory.id.asc())
        .all()
    )
    return [
        {
            "from_status": r.from_status,
            "to_status": r.to_status,
            "changed_by": r.changed_by,
            "note": r.note,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]
