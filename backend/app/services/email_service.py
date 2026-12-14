"""SMTP email notification service with HTML templates, stage diagnostics, retries, and durable DB outbox."""
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
import html
import logging
import smtplib
import ssl
import threading
import time
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import settings
from .. import models

logger = logging.getLogger(__name__)

_smtp_send_lock = threading.Lock()
_outbox_wake_event = threading.Event()
_outbox_stop_event = threading.Event()
_outbox_thread: threading.Thread | None = None

SMTP_SOCKET_TIMEOUT_SECONDS = 20
RETRY_BACKOFF_SECONDS = (5, 15, 45, 120)
STALE_PROCESSING_SECONDS = 180


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def get_smtp_status() -> dict[str, Any]:
    missing: list[str] = []
    if not settings.smtp_host.strip():
        missing.append("SMTP_HOST")
    if not settings.email_from.strip():
        missing.append("EMAIL_FROM")
    if settings.smtp_username.strip() and not settings.smtp_password.strip():
        missing.append("SMTP_PASSWORD")

    if not settings.smtp_configured:
        return {
            "configured": False,
            "status": "NOT_CONFIGURED",
            "missing_fields": missing,
            "message": "SMTP credentials are not configured. Set SMTP_HOST, SMTP_PORT, SMTP_USERNAME, SMTP_PASSWORD, and EMAIL_FROM in .env.",
        }
    return {
        "configured": True,
        "status": "CONFIGURED",
        "missing_fields": [],
        "host": settings.smtp_host,
        "port": settings.smtp_port,
        "from": settings.email_from,
        "use_tls": settings.smtp_use_tls,
        "use_ssl": settings.smtp_use_ssl or settings.smtp_port == 465,
        "admin_email_set": bool(settings.admin_email.strip()),
    }


def _log_email_event(
    db: Session | None, reference_id: str | None, status: str, message: str
) -> None:
    if db is None:
        return
    try:
        db.add(
            models.IntegrationLog(
                integration="smtp",
                reference_id=reference_id,
                status=status,
                message=message[:500],
                created_at=_utcnow(),
            )
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.debug("Failed to record SMTP integration log", exc_info=True)


def _render_html_shell(title: str, subtitle: str, body_html: str) -> str:
    safe_title = html.escape(title)
    safe_subtitle = html.escape(subtitle)
    return f"""<!doctype html>
<html>
<head><meta charset="utf-8"></head>
<body style="margin:0;padding:24px;background:#f5f4fb;font-family:'Segoe UI',Arial,sans-serif;color:#24213a;">
  <div style="max-width:600px;margin:0 auto;background:#ffffff;border:1px solid #e9e7f2;border-radius:12px;overflow:hidden;">
    <div style="background:linear-gradient(135deg,#6847ec,#4b33b8);padding:24px 28px;color:#ffffff;">
      <div style="font-size:12px;letter-spacing:1.6px;text-transform:uppercase;opacity:0.85;">OrderFlow Enterprise</div>
      <h1 style="margin:6px 0 4px;font-size:22px;">{safe_title}</h1>
      <p style="margin:0;font-size:13px;opacity:0.9;">{safe_subtitle}</p>
    </div>
    <div style="padding:26px 28px;font-size:14px;line-height:1.6;">
      {body_html}
    </div>
    <div style="padding:16px 28px;background:#faf9fe;border-top:1px solid #eeedf4;font-size:12px;color:#7e7a94;">
      OrderFlow Enterprise Commerce &amp; Operations Platform
    </div>
  </div>
</body>
</html>"""


class _SmtpDeliveryError(Exception):
    def __init__(self, stage: str, inner: Exception, permanent: bool = False) -> None:
        self.stage = stage
        self.inner = inner
        self.permanent = permanent
        super().__init__(f"[{stage}] {type(inner).__name__}: {inner}")


def _is_permanent_smtp_error(exc: Exception) -> bool:
    if isinstance(
        exc,
        (
            smtplib.SMTPAuthenticationError,
            smtplib.SMTPRecipientsRefused,
            smtplib.SMTPSenderRefused,
            smtplib.SMTPNotSupportedError,
        ),
    ):
        return True
    if isinstance(exc, smtplib.SMTPResponseException) and 500 <= exc.smtp_code < 600:
        return True
    return False


def _deliver_via_smtp(message: EmailMessage) -> str:
    """Connect, authenticate, and transmit an EmailMessage under serialized lock.

    Returns the terminal stage ('SENT') on success, or raises _SmtpDeliveryError.
    """
    tls_context = ssl.create_default_context()
    use_ssl = settings.smtp_use_ssl or settings.smtp_port == 465
    stage = "CONNECT"

    with _smtp_send_lock:
        server: smtplib.SMTP | None = None
        try:
            if use_ssl:
                server = smtplib.SMTP_SSL(
                    settings.smtp_host,
                    settings.smtp_port,
                    timeout=SMTP_SOCKET_TIMEOUT_SECONDS,
                    context=tls_context,
                )
            else:
                server = smtplib.SMTP(
                    settings.smtp_host,
                    settings.smtp_port,
                    timeout=SMTP_SOCKET_TIMEOUT_SECONDS,
                )

            with server:
                stage = "EHLO"
                server.ehlo()
                if not use_ssl and settings.smtp_use_tls:
                    stage = "STARTTLS"
                    if not server.has_extn("starttls"):
                        if settings.smtp_port == 587:
                            raise smtplib.SMTPNotSupportedError(
                                "SMTP server on port 587 does not advertise STARTTLS."
                            )
                    else:
                        server.starttls(context=tls_context)
                        stage = "TLS_EHLO"
                        server.ehlo()

                if settings.smtp_username:
                    stage = "AUTH"
                    server.login(settings.smtp_username, settings.smtp_password)

                stage = "SEND_MESSAGE"
                refused = server.send_message(message)
                if refused:
                    raise smtplib.SMTPRecipientsRefused(refused)

                # Message accepted by SMTP server; attempt graceful QUIT without failing delivery if QUIT drops
                stage = "QUIT"
                try:
                    server.quit()
                except Exception:
                    logger.debug("SMTP connection closed during QUIT after successful send_message")
                    try:
                        server.close()
                    except Exception:
                        pass
            return "SENT"
        except Exception as exc:
            if isinstance(exc, _SmtpDeliveryError):
                raise
            # Note: If `with server:` exited after stage == 'QUIT' already finished, delivery succeeded
            if stage == "QUIT":
                return "SENT"
            raise _SmtpDeliveryError(
                stage=stage,
                inner=exc,
                permanent=_is_permanent_smtp_error(exc),
            ) from exc


def send_email(
    to_email: str,
    subject: str,
    text_body: str,
    html_body: str,
    *,
    reference_id: str | None = None,
    db: Session | None = None,
    max_retries: int = 3,
) -> dict[str, Any]:
    if not to_email or not to_email.strip():
        return {"sent": False, "status": "SKIPPED", "message": "Recipient email missing."}

    if not settings.smtp_configured:
        msg = "SMTP is not configured; email was not sent."
        logger.info("%s (to=%s, ref=%s)", msg, to_email, reference_id)
        _log_email_event(db, reference_id, "NOT_CONFIGURED", msg)
        return {"sent": False, "status": "NOT_CONFIGURED", "message": msg}

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = settings.email_from
    message["To"] = to_email.strip()
    message.set_content(text_body)
    message.add_alternative(html_body, subtype="html")

    last_error = ""
    for attempt in range(1, max_retries + 1):
        try:
            _deliver_via_smtp(message)
            _log_email_event(
                db, reference_id, "SUCCESS", f"Delivered email '{subject}' to {to_email}"
            )
            return {"sent": True, "status": "SENT", "message": "Email delivered via SMTP."}
        except _SmtpDeliveryError as exc:
            last_error = str(exc)
            if exc.permanent:
                logger.error(
                    "SMTP permanent error for %s at %s: %s",
                    reference_id or to_email,
                    exc.stage,
                    exc.inner,
                )
                _log_email_event(
                    db, reference_id, "FAILED", f"SMTP delivery failed: {last_error}"
                )
                return {
                    "sent": False,
                    "status": "FAILED",
                    "message": f"SMTP delivery failed: {last_error}",
                }
            logger.warning(
                "SMTP attempt %d/%d failed for %s: %s",
                attempt,
                max_retries,
                reference_id or to_email,
                last_error,
            )
            if attempt < max_retries:
                delay = RETRY_BACKOFF_SECONDS[min(attempt - 1, len(RETRY_BACKOFF_SECONDS) - 1)]
                time.sleep(min(delay, 5))
        except Exception as exc:
            last_error = str(exc)
            if _is_permanent_smtp_error(exc):
                logger.error(
                    "SMTP non-retryable error for %s: %s",
                    reference_id or to_email,
                    last_error,
                )
                _log_email_event(
                    db, reference_id, "FAILED", f"SMTP delivery failed: {last_error}"
                )
                return {
                    "sent": False,
                    "status": "FAILED",
                    "message": f"SMTP delivery failed: {last_error}",
                }
            logger.warning(
                "SMTP attempt %d/%d failed for %s: %s",
                attempt,
                max_retries,
                reference_id or to_email,
                last_error,
            )
            if attempt < max_retries:
                time.sleep(min(2**attempt, 5))

    err_msg = f"SMTP delivery failed after {max_retries} attempts: {last_error}"
    _log_email_event(db, reference_id, "FAILED", err_msg)
    return {"sent": False, "status": "FAILED", "message": err_msg}


# --------------------------------------------------
# TEMPLATE BUILDERS (SHARED BY SYNC & OUTBOX)
# --------------------------------------------------


def build_order_confirmation_email(order: dict[str, Any]) -> tuple[str, str, str]:
    oid = html.escape(str(order["order_id"]))
    cname = html.escape(str(order["customer_name"]))
    pname = html.escape(str(order["product_name"]))
    qty = html.escape(str(order["quantity"]))
    amount = f"{float(order['amount']):,.2f}"
    status = html.escape(str(order.get("status", "PLACED")))

    subject = f"OrderFlow Order Confirmation - {order['order_id']}"
    text_body = (
        f"Hello {order['customer_name']},\n\n"
        f"Thank you for your order with OrderFlow Enterprise.\n"
        f"Order ID: {order['order_id']}\n"
        f"Product: {order['product_name']}\n"
        f"Quantity: {order['quantity']}\n"
        f"Total Amount: INR {amount}\n"
        f"Status: {order.get('status', 'PLACED')}\n"
    )
    html_body = _render_html_shell(
        f"Order Confirmed: {oid}",
        "Thank you for shopping with OrderFlow Enterprise",
        f"""
        <p>Hello <strong>{cname}</strong>,</p>
        <p>Your order has been received and recorded in our system.</p>
        <table style="width:100%;border-collapse:collapse;margin:16px 0;background:#faf9fe;border-radius:8px;">
          <tr><td style="padding:10px 14px;color:#746f89;">Order ID</td><td style="padding:10px 14px;font-weight:700;">{oid}</td></tr>
          <tr><td style="padding:10px 14px;color:#746f89;">Product</td><td style="padding:10px 14px;">{pname}</td></tr>
          <tr><td style="padding:10px 14px;color:#746f89;">Quantity</td><td style="padding:10px 14px;">{qty}</td></tr>
          <tr><td style="padding:10px 14px;color:#746f89;">Total Amount</td><td style="padding:10px 14px;font-weight:700;">INR {amount}</td></tr>
          <tr><td style="padding:10px 14px;color:#746f89;">Current Status</td><td style="padding:10px 14px;"><span style="background:#eaf8f1;color:#238c5e;padding:4px 10px;border-radius:99px;font-size:12px;font-weight:700;">{status}</span></td></tr>
        </table>
        """,
    )
    return subject, text_body, html_body


def build_admin_order_alert_email(order: dict[str, Any]) -> tuple[str, str, str]:
    oid = html.escape(str(order["order_id"]))
    cname = html.escape(str(order["customer_name"]))
    pname = html.escape(str(order["product_name"]))
    amount = f"{float(order['amount']):,.2f}"
    subject = f"[OrderFlow Admin] New Order {order['order_id']}"
    text_body = (
        f"New order received.\nOrder ID: {order['order_id']}\n"
        f"Customer: {order['customer_name']}\nProduct: {order['product_name']}\n"
        f"Quantity: {order['quantity']}\nAmount: INR {amount}\n"
    )
    html_body = _render_html_shell(
        f"New Order Alert: {oid}",
        "Admin operations notification",
        f"<p>Customer <strong>{cname}</strong> placed order <strong>{oid}</strong> for {order['quantity']} × {pname} (INR {amount}).</p>",
    )
    return subject, text_body, html_body


def build_order_status_update_email(
    order: models.Order,
    from_status: str | None,
    to_status: str,
    note: str | None = None,
) -> tuple[str, str, str]:
    oid = html.escape(order.order_id)
    cname = html.escape(order.customer_name)
    pname = html.escape(order.product_name)
    safe_from = html.escape(from_status or "NEW")
    safe_to = html.escape(to_status)
    safe_note = html.escape(note) if note else "No additional notes."
    subject = f"OrderFlow Update: {order.order_id} is now {to_status}"
    text_body = (
        f"Hello {order.customer_name},\n\n"
        f"Your order {order.order_id} ({order.product_name}) status changed from {from_status} to {to_status}.\n"
        f"Note: {note or 'None'}\n"
    )
    html_body = _render_html_shell(
        f"Order Status Update: {oid}",
        f"Your order is now {safe_to}",
        f"""
        <p>Hello <strong>{cname}</strong>,</p>
        <p>The status of your order <strong>{oid}</strong> ({pname}) has been updated:</p>
        <p style="font-size:15px;"><strong>{safe_from}</strong> &rarr; <strong style="color:#6847ec;">{safe_to}</strong></p>
        <p style="color:#625e77;">Update note: {safe_note}</p>
        """,
    )
    return subject, text_body, html_body


def build_account_welcome_email(customer_name: str) -> tuple[str, str, str]:
    safe_name = html.escape(customer_name)
    subject = "Welcome to OrderFlow Enterprise"
    text_body = (
        f"Welcome to OrderFlow Enterprise, {customer_name}!\n\n"
        "Your customer account is active. You can now sign in to view your order history and track deliveries."
    )
    html_body = _render_html_shell(
        "Welcome to OrderFlow Enterprise",
        "Your customer account has been created",
        f"""
        <p>Hello <strong>{safe_name}</strong>,</p>
        <p>Your OrderFlow Enterprise account is ready. Sign in anytime to track your orders, view order timelines, and manage your profile.</p>
        """,
    )
    return subject, text_body, html_body


# --------------------------------------------------
# SYNCHRONOUS HELPERS (BACKWARD COMPATIBLE)
# --------------------------------------------------


def send_order_confirmation_email(
    order: dict[str, Any], db: Session | None = None
) -> dict[str, Any]:
    customer_email = (order.get("customer_email") or "").strip()
    if not customer_email:
        return {"sent": False, "status": "SKIPPED", "message": "No customer email on order."}
    subject, text_body, html_body = build_order_confirmation_email(order)
    return send_email(
        customer_email,
        subject,
        text_body,
        html_body,
        reference_id=order["order_id"],
        db=db,
    )


def send_admin_order_alert(
    order: dict[str, Any], db: Session | None = None
) -> dict[str, Any]:
    if not settings.admin_email.strip():
        return {"sent": False, "status": "SKIPPED", "message": "ADMIN_EMAIL not set."}
    subject, text_body, html_body = build_admin_order_alert_email(order)
    return send_email(
        settings.admin_email,
        subject,
        text_body,
        html_body,
        reference_id=order["order_id"],
        db=db,
    )


def send_order_status_update_email(
    order: models.Order,
    from_status: str | None,
    to_status: str,
    note: str | None = None,
    db: Session | None = None,
) -> dict[str, Any]:
    if not order.customer_email:
        return {"sent": False, "status": "SKIPPED", "message": "No customer email on order."}
    subject, text_body, html_body = build_order_status_update_email(
        order, from_status, to_status, note
    )
    return send_email(
        order.customer_email,
        subject,
        text_body,
        html_body,
        reference_id=order.order_id,
        db=db,
    )


def send_otp_email(
    to_email: str,
    order_id: str,
    otp_code: str,
    expires_minutes: int,
    db: Session | None = None,
) -> dict[str, Any]:
    safe_oid = html.escape(order_id)
    safe_code = html.escape(otp_code)
    text_body = (
        f"Your OrderFlow verification code for order {order_id} is: {otp_code}\n"
        f"This code expires in {expires_minutes} minutes.\n"
    )
    html_body = _render_html_shell(
        "Order Lookup Verification Code",
        f"One-time passcode for order {safe_oid}",
        f"""
        <p>Use the verification code below to view your order details for <strong>{safe_oid}</strong>:</p>
        <div style="margin:20px 0;padding:16px;background:#f4f2fc;border-radius:10px;text-align:center;font-size:28px;font-weight:800;letter-spacing:6px;color:#5a3fd6;">
          {safe_code}
        </div>
        <p style="color:#77738b;font-size:13px;">This OTP expires in {expires_minutes} minutes. Do not share it with anyone.</p>
        """,
    )
    return send_email(
        to_email,
        f"OrderFlow Verification Code for {order_id}",
        text_body,
        html_body,
        reference_id=order_id,
        db=db,
    )


def send_account_welcome_email(
    to_email: str, customer_name: str, db: Session | None = None
) -> dict[str, Any]:
    subject, text_body, html_body = build_account_welcome_email(customer_name)
    return send_email(
        to_email,
        subject,
        text_body,
        html_body,
        reference_id=to_email,
        db=db,
    )


# --------------------------------------------------
# DURABLE DATABASE-BACKED EMAIL OUTBOX
# --------------------------------------------------


def wake_outbox_worker() -> None:
    _outbox_wake_event.set()


def enqueue_email(
    db: Session,
    *,
    idempotency_key: str,
    email_type: str,
    recipient_email: str,
    subject: str,
    text_body: str,
    html_body: str,
    order_id: str | None = None,
    max_attempts: int = 5,
    allow_requeue_failed: bool = False,
) -> models.EmailOutbox | None:
    clean_recipient = (recipient_email or "").strip()
    if not clean_recipient:
        return None

    existing = (
        db.query(models.EmailOutbox)
        .filter(models.EmailOutbox.idempotency_key == idempotency_key)
        .first()
    )
    now = _utcnow()
    if existing:
        if existing.status == "SENT":
            return existing
        if allow_requeue_failed and existing.status in ("FAILED_PERMANENT", "NOT_CONFIGURED"):
            if not settings.smtp_configured:
                return existing
            existing.status = "PENDING"
            existing.attempts = 0
            existing.next_retry_at = now
            existing.last_error = None
            existing.last_stage = None
            existing.updated_at = now
            db.commit()
            db.refresh(existing)
            wake_outbox_worker()
        return existing

    initial_status = "PENDING" if settings.smtp_configured else "NOT_CONFIGURED"
    row = models.EmailOutbox(
        idempotency_key=idempotency_key[:120],
        email_type=email_type[:40],
        order_id=order_id,
        recipient_email=clean_recipient[:190],
        subject=subject[:255],
        text_body=text_body,
        html_body=html_body,
        status=initial_status,
        attempts=0,
        max_attempts=max_attempts,
        next_retry_at=now,
        last_stage=None if settings.smtp_configured else "CONFIG",
        last_error=None if settings.smtp_configured else "SMTP is not configured.",
        created_at=now,
        updated_at=now,
    )
    try:
        db.add(row)
        db.commit()
        db.refresh(row)
    except IntegrityError:
        db.rollback()
        return (
            db.query(models.EmailOutbox)
            .filter(models.EmailOutbox.idempotency_key == idempotency_key)
            .first()
        )

    if initial_status == "NOT_CONFIGURED":
        _log_email_event(
            db, order_id or clean_recipient, "NOT_CONFIGURED", "SMTP is not configured; email queued as NOT_CONFIGURED."
        )
    else:
        wake_outbox_worker()
    return row


def enqueue_order_confirmation_email(
    db: Session,
    order: dict[str, Any],
    *,
    allow_requeue_failed: bool = False,
) -> models.EmailOutbox | None:
    customer_email = (order.get("customer_email") or "").strip()
    if not customer_email:
        return None
    subject, text_body, html_body = build_order_confirmation_email(order)
    return enqueue_email(
        db,
        idempotency_key=f"order_confirmation:{order['order_id']}",
        email_type="order_confirmation",
        recipient_email=customer_email,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        order_id=str(order["order_id"]),
        allow_requeue_failed=allow_requeue_failed,
    )


def enqueue_admin_order_alert(
    db: Session,
    order: dict[str, Any],
    *,
    allow_requeue_failed: bool = False,
) -> models.EmailOutbox | None:
    admin_email = settings.admin_email.strip()
    if not admin_email:
        return None
    subject, text_body, html_body = build_admin_order_alert_email(order)
    return enqueue_email(
        db,
        idempotency_key=f"admin_alert:{order['order_id']}",
        email_type="admin_alert",
        recipient_email=admin_email,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        order_id=str(order["order_id"]),
        allow_requeue_failed=allow_requeue_failed,
    )


def enqueue_order_status_update_email(
    db: Session,
    order: models.Order,
    from_status: str | None,
    to_status: str,
    note: str | None = None,
    *,
    history_id: int | None = None,
) -> models.EmailOutbox | None:
    if not order.customer_email:
        return None
    subject, text_body, html_body = build_order_status_update_email(
        order, from_status, to_status, note
    )
    suffix = str(history_id) if history_id is not None else _utcnow().strftime("%Y%m%d%H%M%S")
    return enqueue_email(
        db,
        idempotency_key=f"status_update:{order.order_id}:{to_status}:{suffix}",
        email_type="status_update",
        recipient_email=order.customer_email,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        order_id=order.order_id,
    )


def enqueue_account_welcome_email(
    db: Session, to_email: str, customer_name: str
) -> models.EmailOutbox | None:
    clean_email = (to_email or "").strip().lower()
    if not clean_email:
        return None
    subject, text_body, html_body = build_account_welcome_email(customer_name)
    return enqueue_email(
        db,
        idempotency_key=f"welcome:{clean_email}",
        email_type="welcome",
        recipient_email=clean_email,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        order_id=None,
    )


def process_pending_outbox_once(session_factory, *, limit: int = 10) -> int:
    """Process due PENDING outbox emails sequentially and return number processed."""
    if not settings.smtp_configured:
        return 0

    now = _utcnow()
    stale_cutoff = now - timedelta(seconds=STALE_PROCESSING_SECONDS)

    db: Session = session_factory()
    processed_count = 0
    try:
        # Recover any stale PROCESSING rows left behind by a container crash/restart
        recovered = (
            db.query(models.EmailOutbox)
            .filter(
                models.EmailOutbox.status == "PROCESSING",
                models.EmailOutbox.updated_at <= stale_cutoff,
            )
            .update(
                {
                    models.EmailOutbox.status: "PENDING",
                    models.EmailOutbox.next_retry_at: now,
                    models.EmailOutbox.updated_at: now,
                },
                synchronize_session=False,
            )
        )
        if recovered:
            db.commit()
            logger.warning("Recovered %d stale PROCESSING email(s) back to PENDING.", recovered)

        due_ids = [
            row[0]
            for row in (
                db.query(models.EmailOutbox.id)
                .filter(
                    models.EmailOutbox.status == "PENDING",
                    models.EmailOutbox.next_retry_at <= now,
                )
                .order_by(models.EmailOutbox.next_retry_at.asc(), models.EmailOutbox.id.asc())
                .limit(limit)
                .all()
            )
        ]

        for outbox_id in due_ids:
            claim_now = _utcnow()
            claimed = (
                db.query(models.EmailOutbox)
                .filter(
                    models.EmailOutbox.id == outbox_id,
                    models.EmailOutbox.status == "PENDING",
                )
                .update(
                    {
                        models.EmailOutbox.status: "PROCESSING",
                        models.EmailOutbox.updated_at: claim_now,
                    },
                    synchronize_session=False,
                )
            )
            db.commit()
            if not claimed:
                continue

            item = db.query(models.EmailOutbox).filter(models.EmailOutbox.id == outbox_id).first()
            if not item:
                continue

            msg = EmailMessage()
            msg["Subject"] = item.subject
            msg["From"] = settings.email_from
            msg["To"] = item.recipient_email
            msg.set_content(item.text_body)
            msg.add_alternative(item.html_body, subtype="html")

            item.attempts += 1
            ref = item.order_id or item.recipient_email

            try:
                _deliver_via_smtp(msg)
                sent_at = _utcnow()
                item.status = "SENT"
                item.last_stage = "SENT"
                item.last_error = None
                item.sent_at = sent_at
                item.updated_at = sent_at
                db.commit()
                _log_email_event(
                    db,
                    ref,
                    "SUCCESS",
                    f"Delivered {item.email_type} email '{item.subject}' to {item.recipient_email} (attempt {item.attempts})",
                )
                processed_count += 1
            except _SmtpDeliveryError as exc:
                err_now = _utcnow()
                item.last_stage = exc.stage
                item.last_error = str(exc)[:1000]
                item.updated_at = err_now

                if exc.permanent or item.attempts >= item.max_attempts:
                    item.status = "FAILED_PERMANENT"
                    db.commit()
                    _log_email_event(
                        db,
                        ref,
                        "FAILED",
                        f"{item.email_type} failed permanently after {item.attempts} attempt(s): {item.last_error}",
                    )
                    logger.error(
                        "Outbox %s (%s) permanently failed after %d attempt(s): %s",
                        item.idempotency_key,
                        item.email_type,
                        item.attempts,
                        item.last_error,
                    )
                else:
                    delay_idx = min(item.attempts - 1, len(RETRY_BACKOFF_SECONDS) - 1)
                    delay = RETRY_BACKOFF_SECONDS[delay_idx]
                    item.status = "PENDING"
                    item.next_retry_at = err_now + timedelta(seconds=delay)
                    db.commit()
                    logger.warning(
                        "Outbox %s attempt %d/%d failed at %s (%s); retry scheduled in %ds.",
                        item.idempotency_key,
                        item.attempts,
                        item.max_attempts,
                        exc.stage,
                        exc.inner,
                        delay,
                    )
                processed_count += 1
            except Exception as exc:
                err_now = _utcnow()
                item.last_stage = "UNKNOWN"
                item.last_error = str(exc)[:1000]
                item.updated_at = err_now
                if _is_permanent_smtp_error(exc) or item.attempts >= item.max_attempts:
                    item.status = "FAILED_PERMANENT"
                    db.commit()
                    _log_email_event(
                        db,
                        ref,
                        "FAILED",
                        f"{item.email_type} failed permanently after {item.attempts} attempt(s): {item.last_error}",
                    )
                else:
                    delay = RETRY_BACKOFF_SECONDS[min(item.attempts - 1, len(RETRY_BACKOFF_SECONDS) - 1)]
                    item.status = "PENDING"
                    item.next_retry_at = err_now + timedelta(seconds=delay)
                    db.commit()
                processed_count += 1
    finally:
        db.close()

    return processed_count


def _outbox_loop(session_factory) -> None:
    logger.info("OrderFlow email outbox worker started.")
    while not _outbox_stop_event.is_set():
        try:
            process_pending_outbox_once(session_factory, limit=10)
        except Exception:
            logger.exception("Email outbox worker cycle failed")
        _outbox_wake_event.wait(timeout=3.0)
        _outbox_wake_event.clear()
    logger.info("OrderFlow email outbox worker stopped.")


def start_outbox_worker(session_factory) -> None:
    global _outbox_thread
    if _outbox_thread is not None and _outbox_thread.is_alive():
        return
    _outbox_stop_event.clear()
    _outbox_wake_event.clear()
    _outbox_thread = threading.Thread(
        target=_outbox_loop,
        args=(session_factory,),
        name="orderflow-email-outbox",
        daemon=True,
    )
    _outbox_thread.start()


def stop_outbox_worker() -> None:
    global _outbox_thread
    _outbox_stop_event.set()
    _outbox_wake_event.set()
    if _outbox_thread is not None and _outbox_thread.is_alive():
        _outbox_thread.join(timeout=5.0)
    _outbox_thread = None
