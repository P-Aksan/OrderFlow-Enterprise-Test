"""Kafka producer client with schema validation, idempotence, and graceful shutdown."""
import json
import logging
from typing import Any

from kafka import KafkaProducer
from kafka.errors import KafkaError

from .config import settings

logger = logging.getLogger(__name__)
_producer: KafkaProducer | None = None

REQUIRED_ORDER_EVENT_FIELDS = {
    "event_version",
    "event_type",
    "order_id",
    "customer_name",
    "product_sku",
    "product_name",
    "quantity",
    "unit_price",
    "amount",
    "status",
    "order_time",
}


def validate_order_event(event: dict[str, Any]) -> None:
    missing = [f for f in REQUIRED_ORDER_EVENT_FIELDS if f not in event or event[f] is None]
    if missing:
        raise ValueError(f"Kafka event missing required fields: {', '.join(sorted(missing))}")
    if int(event["quantity"]) < 1:
        raise ValueError("Kafka event quantity must be >= 1")


def _get_producer() -> KafkaProducer:
    global _producer
    if _producer is None:
        # kafka-python 2.2.x requires max_in_flight_requests_per_connection=1 for enable_idempotence=True
        _producer = KafkaProducer(
            bootstrap_servers=[s.strip() for s in settings.kafka_bootstrap_servers.split(",") if s.strip()],
            key_serializer=lambda k: k.encode("utf-8") if k is not None else None,
            value_serializer=lambda v: json.dumps(v, default=str).encode("utf-8"),
            retries=5,
            acks="all",
            enable_idempotence=True,
            max_in_flight_requests_per_connection=1,
            request_timeout_ms=10000,
        )
    return _producer


def publish_order(event: dict[str, Any]) -> dict[str, Any] | None:
    if not settings.kafka_enabled:
        return None
    validate_order_event(event)
    try:
        producer = _get_producer()
        order_key = str(event["order_id"])
        record = producer.send(
            settings.kafka_topic_orders,
            key=order_key,
            value=event,
        ).get(timeout=10)
        logger.info(
            "Published %s for order %s to %s[partition=%d, offset=%d]",
            event["event_type"],
            order_key,
            record.topic,
            record.partition,
            record.offset,
        )
        return {
            "topic": record.topic,
            "partition": record.partition,
            "offset": record.offset,
        }
    except (KafkaError, Exception):
        logger.exception("Kafka publish failed for order %s", event.get("order_id"))
        raise


def publish_status_event(event: dict[str, Any]) -> dict[str, Any] | None:
    if not settings.kafka_enabled:
        return None
    if not event.get("order_id") or not event.get("to_status"):
        raise ValueError("Status event requires order_id and to_status")
    try:
        producer = _get_producer()
        order_key = str(event["order_id"])
        record = producer.send(
            settings.kafka_topic_orders,
            key=order_key,
            value=event,
        ).get(timeout=10)
        return {
            "topic": record.topic,
            "partition": record.partition,
            "offset": record.offset,
        }
    except (KafkaError, Exception):
        logger.warning("Kafka status publish failed for %s", event.get("order_id"), exc_info=True)
        return None


def close_producer() -> None:
    global _producer
    if _producer is not None:
        try:
            _producer.flush(timeout=10)
            _producer.close(timeout=10)
        except Exception:
            logger.debug("Error closing Kafka producer", exc_info=True)
        finally:
            _producer = None
