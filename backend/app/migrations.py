"""Idempotent schema migrations and safe data backfill."""
from datetime import datetime, timezone
import logging
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from .database import Base
from . import models

logger = logging.getLogger(__name__)


def _add_column_if_missing(
    engine: Engine, table: str, column: str, ddl_type: str
) -> None:
    inspector = inspect(engine)
    if table not in inspector.get_table_names():
        return
    existing = {col["name"] for col in inspector.get_columns(table)}
    if column in existing:
        return
    stmt = f"ALTER TABLE {table} ADD COLUMN {column} {ddl_type}"
    with engine.begin() as conn:
        conn.execute(text(stmt))
    logger.info("Applied safe migration: %s", stmt)


def run_safe_migrations(engine: Engine, db: Session) -> None:
    """Create new tables and add nullable/default columns without dropping existing data."""
    Base.metadata.create_all(bind=engine)

    is_mysql = engine.dialect.name == "mysql"
    dt_type = "DATETIME(6)" if is_mysql else "DATETIME"
    bool_true = "BOOLEAN NOT NULL DEFAULT TRUE" if is_mysql else "BOOLEAN NOT NULL DEFAULT 1"
    bool_false = "BOOLEAN NOT NULL DEFAULT FALSE" if is_mysql else "BOOLEAN NOT NULL DEFAULT 0"

    customer_columns = [
        ("password_hash", "VARCHAR(255) NULL"),
        ("phone", "VARCHAR(30) NULL"),
        ("sms_consent", bool_false),
        ("whatsapp_consent", bool_false),
        ("consent_updated_at", f"{dt_type} NULL"),
        ("role", "VARCHAR(30) NOT NULL DEFAULT 'CUSTOMER'"),
        ("is_active", bool_true),
        ("last_login_at", f"{dt_type} NULL"),
        ("updated_at", f"{dt_type} NULL"),
    ]
    for col, ddl in customer_columns:
        _add_column_if_missing(engine, "customers", col, ddl)

    order_columns = [
        ("customer_id", "BIGINT NULL"),
        ("customer_phone", "VARCHAR(30) NULL"),
        ("sms_consent", bool_false),
        ("whatsapp_consent", bool_false),
        ("notes", "VARCHAR(500) NULL"),
        ("updated_at", f"{dt_type} NULL"),
    ]
    for col, ddl in order_columns:
        _add_column_if_missing(engine, "orders", col, ddl)

    # Backfill order_status_history for existing orders without timeline entries
    existing_orders = db.query(models.Order).all()
    backfilled = 0
    for order in existing_orders:
        has_history = (
            db.query(models.OrderStatusHistory.id)
            .filter(models.OrderStatusHistory.order_id == order.order_id)
            .first()
        )
        if not has_history:
            db.add(
                models.OrderStatusHistory(
                    order_id=order.order_id,
                    from_status=None,
                    to_status=order.status or "PLACED",
                    changed_by="migration-backfill",
                    note="Initial order record status preserved during upgrade",
                    created_at=order.order_time
                    or datetime.now(timezone.utc).replace(tzinfo=None),
                )
            )
            backfilled += 1

        # Link customer_id safely if email matches an existing customer
        if order.customer_id is None and order.customer_email:
            cust = (
                db.query(models.Customer)
                .filter(models.Customer.email == order.customer_email)
                .first()
            )
            if cust:
                order.customer_id = cust.id

    if backfilled or existing_orders:
        db.commit()
    if backfilled:
        logger.info("Backfilled status history for %d existing order(s).", backfilled)
