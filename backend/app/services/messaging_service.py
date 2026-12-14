import hashlib
import hmac
import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from .. import models
from ..config import settings
from .phone_utils import mask_phone, normalize_indian_phone, to_msg91_mobile, to_whatsapp_mobile

logger = logging.getLogger("orderflow.messaging")

RETRY_BACKOFF_SECONDS = (5, 15, 45, 120)
MAX_MESSAGE_ATTEMPTS = 5
STALE_PROCESSING_SECONDS = 120
REQUEST_TIMEOUT_SECONDS = 15.0

CHANNEL_SMS = "SMS"
CHANNEL_WHATSAPP = "WHATSAPP"

PROVIDER_MSG91 = "MSG91"
PROVIDER_META_WHATSAPP = "META_WHATSAPP"

_WORKER_STOP = threading.Event()
_WORKER_WAKE = threading.Event()
_WORKER_LOCK = threading.Lock()
_WORKER_THREAD: threading.Thread | None = None


class MessagingDeliveryError(Exception):
    def __init__(self, message: str, *, transient: bool = False):
        super().__init__(message)
        self.transient = transient


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _format_amount_inr(amount: Any) -> str:
    try:
        return f"INR {float(amount):,.2f}"
    except (TypeError, ValueError):
        return f"INR {amount}"


def get_msg91_status() -> dict[str, Any]:
    missing: list[str] = []
    if not (settings.msg91_auth_key or "").strip():
        missing.append("MSG91_AUTH_KEY")
    if not (settings.msg91_sender_id or "").strip():
        missing.append("MSG91_SENDER_ID")
    if not (settings.msg91_dlt_entity_id or "").strip():
        missing.append("MSG91_DLT_ENTITY_ID")
    if not (settings.msg91_dlt_template_id or "").strip():
        missing.append("MSG91_DLT_TEMPLATE_ID")
    configured = len(missing) == 0
    return {
        "provider": "MSG91",
        "configured": configured,
        "status": "CONFIGURED" if configured else "NOT_CONFIGURED",
        "sender_id": settings.msg91_sender_id if configured else None,
        "dlt_template_id": settings.msg91_dlt_template_id if configured else None,
        "webhook_secret_configured": bool((settings.msg91_webhook_secret or "").strip()),
        "missing_fields": missing,
    }


def get_whatsapp_status() -> dict[str, Any]:
    missing: list[str] = []
    if not (settings.whatsapp_access_token or "").strip():
        missing.append("WHATSAPP_ACCESS_TOKEN")
    if not (settings.whatsapp_phone_number_id or "").strip():
        missing.append("WHATSAPP_PHONE_NUMBER_ID")
    if not (settings.whatsapp_business_account_id or "").strip():
        missing.append("WHATSAPP_BUSINESS_ACCOUNT_ID")
    if not (settings.whatsapp_order_template_name or "").strip():
        missing.append("WHATSAPP_ORDER_TEMPLATE_NAME")
    configured = len(missing) == 0
    return {
        "provider": "META_WHATSAPP_CLOUD",
        "configured": configured,
        "status": "CONFIGURED" if configured else "NOT_CONFIGURED",
        "api_version": settings.whatsapp_api_version,
        "template_name": settings.whatsapp_order_template_name,
        "template_language": settings.whatsapp_template_language,
        "webhook_verify_configured": bool((settings.whatsapp_webhook_verify_token or "").strip()),
        "app_secret_configured": bool((settings.whatsapp_app_secret or "").strip()),
        "missing_fields": missing,
    }


def _record_integration_log(db: Session, integration: str, ref_id: str, status: str, message: str) -> None:
    try:
        db.add(
            models.IntegrationLog(
                integration=integration,
                reference_id=ref_id,
                status=status,
                message=(message or "")[:1000],
                created_at=_utcnow(),
            )
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Failed writing %s integration log for %s", integration, ref_id)


def _classify_http_status(status_code: int) -> bool:
    """Return True if HTTP error status is transient and safe to retry."""
    return status_code in (408, 425, 429) or status_code >= 500


def send_msg91_sms_via_api(recipient_phone: str, template_vars: dict[str, Any]) -> dict[str, Any]:
    """Send a DLT-compliant SMS via MSG91 Flow v5 API.

    Returns ACCEPTED status with provider request/message id on HTTP acceptance.
    Never treats HTTP acceptance as final carrier delivery.
    """
    if not settings.msg91_configured:
        raise MessagingDeliveryError("MSG91 configuration is incomplete.", transient=False)

    normalized = normalize_indian_phone(recipient_phone)
    if not normalized:
        raise MessagingDeliveryError("Invalid or non-normalizable mobile number for SMS.", transient=False)

    endpoint = "https://control.msg91.com/api/v5/flow"
    headers = {
        "authkey": settings.msg91_auth_key.strip(),
        "accept": "application/json",
        "content-type": "application/json",
    }
    payload = {
        "template_id": settings.msg91_dlt_template_id.strip(),
        "sender": settings.msg91_sender_id.strip(),
        "DLT_TE_ID": settings.msg91_dlt_template_id.strip(),
        "short_url": "0",
        "recipients": [
            {
                "mobiles": to_msg91_mobile(normalized),
                "var1": str(template_vars.get("customer_name") or "Customer")[:60],
                "var2": str(template_vars.get("order_id") or "")[:40],
                "var3": str(template_vars.get("product_name") or "")[:60],
                "var4": str(template_vars.get("amount_formatted") or "")[:30],
                "var5": str(template_vars.get("status") or "PLACED")[:30],
            }
        ],
    }

    try:
        with httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS) as client:
            response = client.post(endpoint, headers=headers, json=payload)
    except httpx.TimeoutException as exc:
        raise MessagingDeliveryError(f"MSG91 API request timed out: {exc}", transient=True) from exc
    except httpx.RequestError as exc:
        raise MessagingDeliveryError(f"MSG91 network error: {exc}", transient=True) from exc

    body: dict[str, Any] = {}
    try:
        parsed = response.json()
        if isinstance(parsed, dict):
            body = parsed
    except ValueError:
        body = {}

    if response.status_code >= 400:
        err_msg = body.get("message") or response.text[:300] or f"HTTP {response.status_code}"
        raise MessagingDeliveryError(
            f"MSG91 API error ({response.status_code}): {err_msg}",
            transient=_classify_http_status(response.status_code),
        )

    msg_type = str(body.get("type") or "").lower()
    if msg_type == "error":
        err_msg = str(body.get("message") or "MSG91 returned error response")
        lower_err = err_msg.lower()
        transient = "rate" in lower_err or "limit" in lower_err or "timeout" in lower_err or "temporar" in lower_err
        raise MessagingDeliveryError(f"MSG91 rejected request: {err_msg}", transient=transient)

    provider_msg_id = str(
        body.get("request_id")
        or body.get("requestId")
        or body.get("message")
        or ""
    ).strip()
    if not provider_msg_id:
        raise MessagingDeliveryError("MSG91 response did not return a request_id.", transient=False)

    return {
        "accepted": True,
        "provider": PROVIDER_MSG91,
        "provider_message_id": provider_msg_id,
        "provider_status": "accepted",
        "recipient_masked": mask_phone(normalized),
    }


def send_whatsapp_template_via_api(recipient_phone: str, template_vars: dict[str, Any]) -> dict[str, Any]:
    """Send a business-initiated Utility Template message via Meta WhatsApp Cloud API.

    Returns ACCEPTED status with wamid message id on HTTP acceptance.
    Delivery/read progression is updated via Meta webhooks.
    """
    if not settings.whatsapp_configured:
        raise MessagingDeliveryError("WhatsApp Cloud API configuration is incomplete.", transient=False)

    normalized = normalize_indian_phone(recipient_phone)
    if not normalized:
        raise MessagingDeliveryError("Invalid or non-normalizable mobile number for WhatsApp.", transient=False)

    api_version = (settings.whatsapp_api_version or "v21.0").strip()
    phone_number_id = settings.whatsapp_phone_number_id.strip()
    endpoint = f"https://graph.facebook.com/{api_version}/{phone_number_id}/messages"
    headers = {
        "Authorization": f"Bearer {settings.whatsapp_access_token.strip()}",
        "Content-Type": "application/json",
    }
    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": to_whatsapp_mobile(normalized),
        "type": "template",
        "template": {
            "name": settings.whatsapp_order_template_name.strip(),
            "language": {"code": (settings.whatsapp_template_language or "en").strip()},
            "components": [
                {
                    "type": "body",
                    "parameters": [
                        {"type": "text", "text": str(template_vars.get("customer_name") or "Customer")[:60]},
                        {"type": "text", "text": str(template_vars.get("order_id") or "")[:40]},
                        {"type": "text", "text": str(template_vars.get("product_name") or "")[:60]},
                        {"type": "text", "text": str(template_vars.get("amount_formatted") or "")[:30]},
                        {"type": "text", "text": str(template_vars.get("status") or "PLACED")[:30]},
                    ],
                }
            ],
        },
    }

    try:
        with httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS) as client:
            response = client.post(endpoint, headers=headers, json=payload)
    except httpx.TimeoutException as exc:
        raise MessagingDeliveryError(f"WhatsApp API request timed out: {exc}", transient=True) from exc
    except httpx.RequestError as exc:
        raise MessagingDeliveryError(f"WhatsApp network error: {exc}", transient=True) from exc

    body: dict[str, Any] = {}
    try:
        parsed = response.json()
        if isinstance(parsed, dict):
            body = parsed
    except ValueError:
        body = {}

    if response.status_code >= 400 or "error" in body:
        err_obj = body.get("error") if isinstance(body.get("error"), dict) else {}
        err_code = err_obj.get("code")
        err_msg = err_obj.get("message") or response.text[:300] or f"HTTP {response.status_code}"
        # Meta transient rate limit / temporary error codes: 1, 2, 4, 17, 130429, 131016, 131056
        transient_codes = {1, 2, 4, 17, 130429, 131016, 131056}
        transient = _classify_http_status(response.status_code) or (err_code in transient_codes)
        raise MessagingDeliveryError(
            f"WhatsApp API error ({response.status_code}): {err_msg}",
            transient=transient,
        )

    messages = body.get("messages") or []
    first_msg = messages[0] if isinstance(messages, list) and messages else {}
    provider_msg_id = str(first_msg.get("id") or "").strip() if isinstance(first_msg, dict) else ""
    if not provider_msg_id:
        raise MessagingDeliveryError("WhatsApp Cloud API response did not return a message ID.", transient=False)

    return {
        "accepted": True,
        "provider": PROVIDER_META_WHATSAPP,
        "provider_message_id": provider_msg_id,
        "provider_status": str(first_msg.get("message_status") or "accepted"),
        "recipient_masked": mask_phone(normalized),
    }


def _create_notification_record(
    db: Session,
    *,
    idempotency_key: str,
    channel: str,
    event_type: str,
    order_id: str,
    customer_id: int | None,
    customer_name: str,
    recipient_phone: str,
    template_name: str,
    payload_dict: dict[str, Any],
    provider: str,
    initial_status: str,
    last_error: str | None = None,
) -> models.MessageNotification:
    existing = (
        db.query(models.MessageNotification)
        .filter(models.MessageNotification.idempotency_key == idempotency_key)
        .first()
    )
    if existing:
        return existing

    now = _utcnow()
    row = models.MessageNotification(
        idempotency_key=idempotency_key,
        channel=channel,
        event_type=event_type,
        order_id=order_id,
        customer_id=customer_id,
        customer_name=customer_name[:120],
        recipient_phone=recipient_phone[:30],
        template_name=template_name[:120],
        payload_json=json.dumps(payload_dict, default=str),
        status=initial_status,
        provider=provider,
        provider_message_id=None,
        provider_status=None,
        attempts=0,
        max_attempts=MAX_MESSAGE_ATTEMPTS,
        next_retry_at=now,
        last_error=last_error,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    try:
        db.commit()
        db.refresh(row)
        return row
    except IntegrityError:
        db.rollback()
        existing_row = (
            db.query(models.MessageNotification)
            .filter(models.MessageNotification.idempotency_key == idempotency_key)
            .first()
        )
        if existing_row:
            return existing_row
        raise


def enqueue_order_notifications(
    db: Session,
    order_data: dict[str, Any],
    *,
    customer_phone: str | None,
    sms_consent: bool,
    whatsapp_consent: bool,
    customer_id: int | None = None,
    event_type: str = "ORDER_PLACED",
) -> dict[str, str]:
    """Queue SMS and WhatsApp order notifications safely in separate message_notifications rows.

    Enforces explicit consent and normalized Indian mobile phone validation.
    """
    order_id = str(order_data["order_id"])
    customer_name = str(order_data.get("customer_name") or "Customer")
    normalized_phone = normalize_indian_phone(customer_phone)
    template_vars = {
        "order_id": order_id,
        "customer_name": customer_name,
        "product_name": str(order_data.get("product_name") or ""),
        "quantity": int(order_data.get("quantity") or 1),
        "amount_formatted": _format_amount_inr(order_data.get("amount") or 0),
        "status": str(order_data.get("status") or "PLACED"),
    }

    results: dict[str, str] = {}
    channel_specs = [
        (
            CHANNEL_SMS,
            PROVIDER_MSG91,
            sms_consent,
            settings.msg91_configured,
            settings.msg91_dlt_template_id or "dlt-order-confirmation",
            "MSG91 credentials are not configured.",
        ),
        (
            CHANNEL_WHATSAPP,
            PROVIDER_META_WHATSAPP,
            whatsapp_consent,
            settings.whatsapp_configured,
            settings.whatsapp_order_template_name or "order_confirmation_utility",
            "Meta WhatsApp Cloud API credentials are not configured.",
        ),
    ]

    enqueued_pending = False
    for channel, provider, consented, configured, template_name, missing_msg in channel_specs:
        idem_key = f"{channel.lower()}:{event_type.lower()}:{order_id}"
        if not consented:
            status = "SKIPPED_NO_CONSENT"
            err = f"Customer did not consent to {channel} notifications."
            stored_phone = normalized_phone or (customer_phone or "NOT_PROVIDED")
        elif not normalized_phone:
            status = "SKIPPED_NO_PHONE"
            err = f"Customer mobile number is missing or invalid for {channel}."
            stored_phone = (customer_phone or "MISSING")[:30]
        elif not configured:
            status = "NOT_CONFIGURED"
            err = missing_msg
            stored_phone = normalized_phone
        else:
            status = "PENDING"
            err = None
            stored_phone = normalized_phone
            enqueued_pending = True

        row = _create_notification_record(
            db,
            idempotency_key=idem_key,
            channel=channel,
            event_type=event_type,
            order_id=order_id,
            customer_id=customer_id,
            customer_name=customer_name,
            recipient_phone=stored_phone,
            template_name=template_name,
            payload_dict=template_vars,
            provider=provider,
            initial_status=status,
            last_error=err,
        )
        results[channel] = row.status

    if enqueued_pending:
        wake_messaging_outbox_worker()

    return results


def _deliver_notification_row(db: Session, row: models.MessageNotification) -> None:
    now = _utcnow()
    # Guard consent strictly before dispatching
    order = db.query(models.Order).filter(models.Order.order_id == row.order_id).first()
    if row.channel == CHANNEL_SMS and order is not None and not bool(order.sms_consent):
        row.status = "SKIPPED_NO_CONSENT"
        row.last_error = "Customer has not consented to SMS notifications."
        row.updated_at = now
        db.commit()
        return
    if row.channel == CHANNEL_WHATSAPP and order is not None and not bool(order.whatsapp_consent):
        row.status = "SKIPPED_NO_CONSENT"
        row.last_error = "Customer has not consented to WhatsApp notifications."
        row.updated_at = now
        db.commit()
        return

    try:
        template_vars = json.loads(row.payload_json or "{}")
    except ValueError:
        template_vars = {"order_id": row.order_id, "customer_name": row.customer_name}

    try:
        if row.channel == CHANNEL_SMS:
            res = send_msg91_sms_via_api(row.recipient_phone, template_vars)
        elif row.channel == CHANNEL_WHATSAPP:
            res = send_whatsapp_template_via_api(row.recipient_phone, template_vars)
        else:
            raise MessagingDeliveryError(f"Unsupported channel {row.channel}", transient=False)

        row.status = "ACCEPTED"
        row.provider_message_id = res["provider_message_id"]
        row.provider_status = res.get("provider_status") or "accepted"
        row.accepted_at = now
        row.last_error = None
        row.updated_at = now
        db.commit()
        _record_integration_log(
            db,
            row.channel,
            row.order_id,
            "ACCEPTED",
            f"{row.provider} accepted {row.channel} request_id={row.provider_message_id} for {mask_phone(row.recipient_phone)}",
        )
    except MessagingDeliveryError as exc:
        if not exc.transient or row.attempts >= row.max_attempts:
            row.status = "FAILED_PERMANENT"
            row.failed_at = now
            row.last_error = str(exc)[:1000]
            row.updated_at = now
            db.commit()
            _record_integration_log(db, row.channel, row.order_id, "FAILED_PERMANENT", str(exc))
        else:
            delay_idx = min(max(row.attempts - 1, 0), len(RETRY_BACKOFF_SECONDS) - 1)
            delay = RETRY_BACKOFF_SECONDS[delay_idx]
            row.status = "PENDING"
            row.next_retry_at = now + timedelta(seconds=delay)
            row.last_error = str(exc)[:1000]
            row.updated_at = now
            db.commit()
            _record_integration_log(
                db,
                row.channel,
                row.order_id,
                "RETRY_SCHEDULED",
                f"Attempt {row.attempts}/{row.max_attempts} transient error; retry in {delay}s: {exc}",
            )
    except Exception as exc:
        logger.exception("Unexpected %s notification dispatch error for %s", row.channel, row.order_id)
        if row.attempts >= row.max_attempts:
            row.status = "FAILED_PERMANENT"
            row.failed_at = now
        else:
            delay_idx = min(max(row.attempts - 1, 0), len(RETRY_BACKOFF_SECONDS) - 1)
            row.status = "PENDING"
            row.next_retry_at = now + timedelta(seconds=RETRY_BACKOFF_SECONDS[delay_idx])
        row.last_error = f"Unexpected error: {exc}"[:1000]
        row.updated_at = now
        db.commit()


def process_pending_messages_once(session_factory: sessionmaker, *, limit: int = 10) -> int:
    """Process due PENDING message_notifications records without blocking request or Kafka threads."""
    processed = 0
    now = _utcnow()
    stale_cutoff = now - timedelta(seconds=STALE_PROCESSING_SECONDS)

    db = session_factory()
    try:
        stale_rows = (
            db.query(models.MessageNotification)
            .filter(
                models.MessageNotification.status == "PROCESSING",
                models.MessageNotification.updated_at <= stale_cutoff,
            )
            .all()
        )
        if stale_rows:
            for srow in stale_rows:
                srow.status = "PENDING"
                srow.next_retry_at = now
                srow.last_error = "Recovered stale PROCESSING notification after worker interruption."
                srow.updated_at = now
            db.commit()

        due_ids = [
            row_id
            for (row_id,) in (
                db.query(models.MessageNotification.id)
                .filter(
                    models.MessageNotification.status == "PENDING",
                    models.MessageNotification.next_retry_at <= now,
                )
                .order_by(models.MessageNotification.next_retry_at.asc(), models.MessageNotification.id.asc())
                .limit(limit)
                .all()
            )
        ]
    finally:
        db.close()

    for row_id in due_ids:
        db_item = session_factory()
        try:
            claim_now = _utcnow()
            claimed = (
                db_item.query(models.MessageNotification)
                .filter(
                    models.MessageNotification.id == row_id,
                    models.MessageNotification.status == "PENDING",
                    models.MessageNotification.next_retry_at <= claim_now,
                )
                .update(
                    {
                        models.MessageNotification.status: "PROCESSING",
                        models.MessageNotification.attempts: models.MessageNotification.attempts + 1,
                        models.MessageNotification.updated_at: claim_now,
                    },
                    synchronize_session=False,
                )
            )
            db_item.commit()
            if not claimed:
                continue

            row = (
                db_item.query(models.MessageNotification)
                .filter(models.MessageNotification.id == row_id)
                .first()
            )
            if not row:
                continue
            _deliver_notification_row(db_item, row)
            processed += 1
        except Exception:
            db_item.rollback()
            logger.exception("Error processing message_notifications id=%s", row_id)
        finally:
            db_item.close()

    return processed


def _messaging_worker_loop(session_factory: sessionmaker, poll_interval: float = 3.0) -> None:
    logger.info("OrderFlow messaging outbox worker started (poll_interval=%.1fs).", poll_interval)
    while not _WORKER_STOP.is_set():
        try:
            processed = process_pending_messages_once(session_factory, limit=10)
            if processed > 0:
                continue
        except Exception:
            logger.exception("Messaging outbox worker loop error")
        _WORKER_WAKE.wait(timeout=poll_interval)
        _WORKER_WAKE.clear()
    logger.info("OrderFlow messaging outbox worker stopped.")


def start_messaging_outbox_worker(session_factory: sessionmaker) -> None:
    global _WORKER_THREAD
    with _WORKER_LOCK:
        if _WORKER_THREAD is not None and _WORKER_THREAD.is_alive():
            return
        _WORKER_STOP.clear()
        _WORKER_WAKE.clear()
        _WORKER_THREAD = threading.Thread(
            target=_messaging_worker_loop,
            args=(session_factory,),
            name="orderflow-messaging-outbox-worker",
            daemon=True,
        )
        _WORKER_THREAD.start()


def stop_messaging_outbox_worker() -> None:
    global _WORKER_THREAD
    with _WORKER_LOCK:
        _WORKER_STOP.set()
        _WORKER_WAKE.set()
        thread = _WORKER_THREAD
        _WORKER_THREAD = None
    if thread is not None and thread.is_alive():
        thread.join(timeout=3.0)


def wake_messaging_outbox_worker() -> None:
    _WORKER_WAKE.set()


def _apply_provider_webhook_status(
    db: Session,
    *,
    channel: str,
    provider_message_id: str,
    raw_status: str,
    error_reason: str | None = None,
) -> dict[str, Any]:
    row = (
        db.query(models.MessageNotification)
        .filter(
            models.MessageNotification.channel == channel,
            models.MessageNotification.provider_message_id == provider_message_id,
        )
        .first()
    )
    if not row:
        return {"matched": False, "provider_message_id": provider_message_id}

    now = _utcnow()
    norm = (raw_status or "").strip().lower()
    row.provider_status = norm[:60]

    # Monotonic progression guards so out-of-order webhooks never regress READ -> SENT
    rank = {
        "PENDING": 0,
        "PROCESSING": 1,
        "ACCEPTED": 2,
        "SENT": 3,
        "DELIVERED": 4,
        "READ": 5,
        "FAILED_PERMANENT": 6,
    }
    current_rank = rank.get(row.status, 0)

    if norm in ("sent", "dispatched", "submitted"):
        if current_rank < rank["SENT"]:
            row.status = "SENT"
        row.sent_at = row.sent_at or now
    elif norm in ("delivered", "1", "success", "dlvrd"):
        if current_rank < rank["DELIVERED"]:
            row.status = "DELIVERED"
        row.sent_at = row.sent_at or now
        row.delivered_at = row.delivered_at or now
        row.last_error = None
    elif norm in ("read", "seen"):
        if current_rank < rank["READ"]:
            row.status = "READ"
        row.sent_at = row.sent_at or now
        row.delivered_at = row.delivered_at or now
        row.last_error = None
    elif norm in ("failed", "rejected", "undelivered", "ndnc", "2", "16", "26", "error", "bounced"):
        row.status = "FAILED_PERMANENT"
        row.failed_at = row.failed_at or now
        if error_reason:
            row.last_error = error_reason[:1000]

    row.updated_at = now
    db.commit()
    _record_integration_log(
        db,
        channel,
        row.order_id,
        row.status,
        f"Webhook update for {provider_message_id}: provider_status={norm}"
        + (f" ({error_reason})" if error_reason else ""),
    )
    return {"matched": True, "order_id": row.order_id, "channel": channel, "status": row.status}


def handle_msg91_webhook(db: Session, payload: Any, secret_header: str | None = None) -> dict[str, Any]:
    configured_secret = (settings.msg91_webhook_secret or "").strip()
    if configured_secret:
        if not secret_header or not hmac.compare_digest(configured_secret, secret_header.strip()):
            raise PermissionError("Invalid MSG91 webhook secret.")

    items = payload if isinstance(payload, list) else [payload]
    updated: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        req_id = str(
            item.get("requestId") or item.get("request_id") or item.get("id") or ""
        ).strip()
        raw_status = str(
            item.get("status") or item.get("delivery_status") or item.get("report") or ""
        ).strip()
        desc = item.get("desc") or item.get("description") or item.get("reason")
        if req_id and raw_status:
            res = _apply_provider_webhook_status(
                db,
                channel=CHANNEL_SMS,
                provider_message_id=req_id,
                raw_status=raw_status,
                error_reason=str(desc) if desc else None,
            )
            updated.append(res)
    return {"processed": len(updated), "updates": updated}


def verify_whatsapp_signature(raw_body: bytes, signature_header: str | None) -> bool:
    app_secret = (settings.whatsapp_app_secret or "").strip()
    if not app_secret:
        return True
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(app_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header.strip())


def handle_whatsapp_webhook(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    updates: list[dict[str, Any]] = []
    for entry in payload.get("entry") or []:
        if not isinstance(entry, dict):
            continue
        for change in entry.get("changes") or []:
            if not isinstance(change, dict):
                continue
            value = change.get("value") or {}
            if not isinstance(value, dict):
                continue
            for st in value.get("statuses") or []:
                if not isinstance(st, dict):
                    continue
                msg_id = str(st.get("id") or "").strip()
                raw_status = str(st.get("status") or "").strip()
                errors = st.get("errors") or []
                err_msg = None
                if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                    err_msg = errors[0].get("message") or errors[0].get("title")
                if msg_id and raw_status:
                    res = _apply_provider_webhook_status(
                        db,
                        channel=CHANNEL_WHATSAPP,
                        provider_message_id=msg_id,
                        raw_status=raw_status,
                        error_reason=str(err_msg) if err_msg else None,
                    )
                    updates.append(res)
    return {"processed": len(updates), "updates": updates}


def test_msg91_connection(phone: str) -> dict[str, Any]:
    normalized = normalize_indian_phone(phone)
    if not normalized:
        return {
            "accepted": False,
            "status": "INVALID_PHONE",
            "message": "Provide a valid 10-digit Indian mobile number or +91 format.",
            "provider_message_id": None,
        }
    status_info = get_msg91_status()
    if not status_info["configured"]:
        return {
            "accepted": False,
            "status": "NOT_CONFIGURED",
            "message": "MSG91 credentials are not configured.",
            "missing_fields": status_info["missing_fields"],
            "phone_masked": mask_phone(normalized),
            "provider_message_id": None,
        }
    try:
        res = send_msg91_sms_via_api(
            normalized,
            {
                "customer_name": "OrderFlow Admin Test",
                "order_id": "OF-TEST-SMS",
                "product_name": "SMS Connectivity Verification",
                "amount_formatted": "INR 1.00",
                "status": "TEST",
            },
        )
        return {
            "accepted": True,
            "status": "ACCEPTED",
            "message": "MSG91 accepted the test SMS request. Final delivery arrives via webhook.",
            "phone_masked": res["recipient_masked"],
            "provider_message_id": res["provider_message_id"],
        }
    except MessagingDeliveryError as exc:
        return {
            "accepted": False,
            "status": "FAILED",
            "message": str(exc),
            "phone_masked": mask_phone(normalized),
            "provider_message_id": None,
        }


def test_whatsapp_connection(phone: str) -> dict[str, Any]:
    normalized = normalize_indian_phone(phone)
    if not normalized:
        return {
            "accepted": False,
            "status": "INVALID_PHONE",
            "message": "Provide a valid 10-digit Indian mobile number or +91 format.",
            "provider_message_id": None,
        }
    status_info = get_whatsapp_status()
    if not status_info["configured"]:
        return {
            "accepted": False,
            "status": "NOT_CONFIGURED",
            "message": "Meta WhatsApp Cloud API credentials are not configured.",
            "missing_fields": status_info["missing_fields"],
            "phone_masked": mask_phone(normalized),
            "provider_message_id": None,
        }
    try:
        res = send_whatsapp_template_via_api(
            normalized,
            {
                "customer_name": "OrderFlow Admin Test",
                "order_id": "OF-TEST-WA",
                "product_name": "WhatsApp Connectivity Verification",
                "amount_formatted": "INR 1.00",
                "status": "TEST",
            },
        )
        return {
            "accepted": True,
            "status": "ACCEPTED",
            "message": "Meta WhatsApp Cloud API accepted the template message. Delivery/Read updates arrive via webhook.",
            "phone_masked": res["recipient_masked"],
            "provider_message_id": res["provider_message_id"],
        }
    except MessagingDeliveryError as exc:
        return {
            "accepted": False,
            "status": "FAILED",
            "message": str(exc),
            "phone_masked": mask_phone(normalized),
            "provider_message_id": None,
        }
