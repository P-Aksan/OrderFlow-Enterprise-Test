"""Reliable Kafka consumer: validates events, prevents duplicates, updates Excel/JSONL/Sheets/SMTP."""
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import signal
import time
from typing import Any

from kafka import KafkaConsumer
from kafka.errors import CommitFailedError
from sqlalchemy.exc import IntegrityError

from .config import settings
from .database import Base, SessionLocal, engine
from .migrations import run_safe_migrations
from . import models
from .services.email_service import enqueue_admin_order_alert
from .services.excel_service import generate_excel_report
from .services.sheets_service import sync_order_to_google_sheets

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("orderflow.consumer")

REPORTS_DIR = Path(os.getenv("REPORTS_DIR", settings.reports_dir))
REPORTS_DIR.mkdir(parents=True, exist_ok=True)
JSONL_PATH = REPORTS_DIR / "orders.jsonl"
DLQ_PATH = REPORTS_DIR / "orders_dlq.jsonl"

_shutdown_requested = False


def _handle_signal(signum, _frame) -> None:
    global _shutdown_requested
    logger.info("Received signal %s; initiating graceful consumer shutdown...", signum)
    _shutdown_requested = True


def _safe_deserialize(raw: bytes | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else None
    except Exception as exc:
        logger.error("Malformed Kafka message payload: %s", exc)
        return None


def _write_dlq(payload: Any, reason: str, partition: int, offset: int) -> None:
    record = {
        "failed_at": datetime.now(timezone.utc).isoformat(),
        "partition": partition,
        "offset": offset,
        "reason": reason,
        "payload": payload,
    }
    with DLQ_PATH.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, default=str) + "\n")


def _jsonl_contains_order(order_id: str) -> bool:
    if not JSONL_PATH.exists():
        return False
    try:
        with JSONL_PATH.open("r", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                    if item.get("order_id") == order_id and item.get("event_type", "order.placed") == "order.placed":
                        return True
                except json.JSONDecodeError:
                    continue
    except Exception:
        return False
    return False


def _validate_placed_event(event: dict[str, Any]) -> tuple[bool, str]:
    required = [
        "order_id",
        "customer_name",
        "product_sku",
        "product_name",
        "quantity",
        "unit_price",
        "amount",
        "status",
        "order_time",
    ]
    for field in required:
        if field not in event or event[field] is None or event[field] == "":
            return False, f"Missing required field: {field}"
    try:
        if int(event["quantity"]) <= 0 or float(event["amount"]) < 0:
            return False, "Invalid quantity or amount"
    except (TypeError, ValueError):
        return False, "Non-numeric quantity or amount"
    return True, ""


def process_message(event: dict[str, Any] | None, partition: int, offset: int) -> bool:
    """Process a single Kafka message idempotently. Returns True if handled/skipped safely."""
    if not event:
        _write_dlq(None, "Empty or malformed JSON payload", partition, offset)
        return True

    event_type = str(event.get("event_type", ""))
    order_id = str(event.get("order_id", "")).strip()

    if event_type == "order.status_updated":
        if not order_id:
            return True
        event_key = f"order.status_updated:{order_id}:{event.get('to_status')}:{event.get('timestamp', '')}"
        db = SessionLocal()
        try:
            exists = (
                db.query(models.ProcessedEvent.id)
                .filter(models.ProcessedEvent.event_key == event_key)
                .first()
            )
            if not exists:
                db.add(
                    models.ProcessedEvent(
                        event_key=event_key[:120],
                        event_type=event_type,
                        order_id=order_id,
                        kafka_partition=partition,
                        kafka_offset=offset,
                        status="PROCESSED",
                        processed_at=datetime.now(timezone.utc).replace(tzinfo=None),
                    )
                )
                db.commit()
                generate_excel_report(db)
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
        return True

    if event_type != "order.placed":
        logger.warning("Ignoring unknown event_type=%s at partition=%d offset=%d", event_type, partition, offset)
        return True

    valid, reason = _validate_placed_event(event)
    if not valid:
        logger.warning("Invalid order.placed event for %s: %s", order_id or "unknown", reason)
        _write_dlq(event, reason, partition, offset)
        return True

    event_key = f"order.placed:{order_id}"
    db = SessionLocal()
    try:
        already_db = (
            db.query(models.ProcessedEvent.id)
            .filter(models.ProcessedEvent.event_key == event_key)
            .first()
        )
        if already_db:
            logger.info("Duplicate event skipped (DB idempotency): %s", order_id)
            return True

        # Ensure order exists in DB (consistency check)
        order_row = db.query(models.Order).filter(models.Order.order_id == order_id).first()
        if order_row and (order_row.kafka_partition is None or order_row.kafka_offset is None):
            order_row.kafka_partition = partition
            order_row.kafka_offset = offset
            db.commit()

        # Append JSONL if not already present (preserves existing JSONL entries)
        if not _jsonl_contains_order(order_id):
            with JSONL_PATH.open("a", encoding="utf-8") as fh:
                fh.write(
                    json.dumps({**event, "partition": partition, "offset": offset}, default=str)
                    + "\n"
                )

        # Regenerate formatted Excel workbook from live MySQL state
        generate_excel_report(db)

        # Sync to Google Sheets (safe no-op / NOT_CONFIGURED if disabled)
        sync_order_to_google_sheets(event, db=db)

        # Enqueue admin notification durably in email_outbox (non-blocking, duplicate-safe)
        enqueue_admin_order_alert(db, event)

        # Mark event processed in DB
        try:
            db.add(
                models.ProcessedEvent(
                    event_key=event_key,
                    event_type=event_type,
                    order_id=order_id,
                    kafka_partition=partition,
                    kafka_offset=offset,
                    status="PROCESSED",
                    processed_at=datetime.now(timezone.utc).replace(tzinfo=None),
                )
            )
            db.commit()
        except IntegrityError:
            db.rollback()
            logger.info("Concurrent duplicate event handled cleanly: %s", order_id)

        logger.info("Processed order %s (partition=%d offset=%d)", order_id, partition, offset)
        return True
    finally:
        db.close()


def main() -> None:
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    # Ensure schema migrations are applied before consuming
    Base.metadata.create_all(bind=engine)
    init_db = SessionLocal()
    try:
        run_safe_migrations(engine, init_db)
    finally:
        init_db.close()

    consumer = KafkaConsumer(
        settings.kafka_topic_orders,
        bootstrap_servers=[s.strip() for s in settings.kafka_bootstrap_servers.split(",") if s.strip()],
        group_id=settings.kafka_consumer_group,
        auto_offset_reset="earliest",
        enable_auto_commit=False,
        session_timeout_ms=30000,
        heartbeat_interval_ms=3000,
        consumer_timeout_ms=1000,
        value_deserializer=_safe_deserialize,
    )
    logger.info(
        "OrderFlow consumer listening on topic=%s group=%s",
        settings.kafka_topic_orders,
        settings.kafka_consumer_group,
    )

    try:
        while not _shutdown_requested:
            records = consumer.poll(timeout_ms=1000)
            for _tp, messages in records.items():
                for msg in messages:
                    if _shutdown_requested:
                        break
                    handled = False
                    for attempt in range(1, 4):
                        try:
                            handled = process_message(msg.value, msg.partition, msg.offset)
                            if handled:
                                break
                        except Exception as exc:
                            logger.warning(
                                "Retry %d/3 failed for partition=%d offset=%d: %s",
                                attempt,
                                msg.partition,
                                msg.offset,
                                exc,
                            )
                            time.sleep(attempt)
                    if not handled:
                        _write_dlq(
                            msg.value,
                            "Exhausted retries during processing",
                            msg.partition,
                            msg.offset,
                        )
                    try:
                        consumer.commit()
                    except CommitFailedError as exc:
                        logger.warning(
                            "Kafka offset commit skipped during rebalance (partition=%d offset=%d): %s",
                            msg.partition,
                            msg.offset,
                            exc,
                        )
    finally:
        logger.info("Closing OrderFlow Kafka consumer...")
        consumer.close()


if __name__ == "__main__":
    main()
