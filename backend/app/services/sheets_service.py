"""Google Sheets integration with service account auth, idempotency, and retry logic."""
from datetime import datetime, timezone
import logging
from pathlib import Path
import time
from typing import Any

from sqlalchemy import desc, func
from sqlalchemy.orm import Session

from ..config import settings
from .. import models

logger = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]


def get_google_sheets_status() -> dict[str, Any]:
    missing: list[str] = []
    if not settings.google_spreadsheet_id.strip():
        missing.append("GOOGLE_SPREADSHEET_ID")
    creds_path = settings.google_application_credentials.strip()
    if not creds_path:
        missing.append("GOOGLE_APPLICATION_CREDENTIALS")
    elif not Path(creds_path).is_file():
        missing.append(f"service-account file ({creds_path})")
    elif not settings.google_credentials_valid:
        missing.append("valid service-account JSON (client_email + private_key)")

    if not settings.google_sheets_enabled:
        return {
            "enabled": False,
            "configured": False,
            "status": "DISABLED",
            "missing_fields": missing,
            "message": "GOOGLE_SHEETS_ENABLED is false.",
        }
    if missing:
        return {
            "enabled": True,
            "configured": False,
            "status": "NOT_CONFIGURED",
            "missing_fields": missing,
            "message": "Google Sheets is enabled, but required credentials or spreadsheet ID are missing.",
        }
    return {
        "enabled": True,
        "configured": True,
        "status": "CONFIGURED",
        "missing_fields": [],
        "spreadsheet_id": settings.google_spreadsheet_id,
    }


def _log_sheets_event(
    db: Session | None, reference_id: str | None, status: str, message: str
) -> None:
    if db is None:
        return
    try:
        db.add(
            models.IntegrationLog(
                integration="google_sheets",
                reference_id=reference_id,
                status=status,
                message=message[:500],
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.debug("Failed to record Google Sheets log", exc_info=True)


def _get_sheets_service():
    from google.oauth2.service_account import Credentials
    from googleapiclient.discovery import build

    credentials = Credentials.from_service_account_file(
        settings.google_application_credentials, scopes=SCOPES
    )
    return build("sheets", "v4", credentials=credentials, cache_discovery=False)


def _with_retry(fn, max_retries: int = 3):
    last_exc = None
    for attempt in range(1, max_retries + 1):
        try:
            return fn()
        except Exception as exc:
            last_exc = exc
            logger.warning("Google Sheets API attempt %d/%d failed: %s", attempt, max_retries, exc)
            if attempt < max_retries:
                time.sleep(0.8 * attempt)
    raise last_exc  # type: ignore[misc]


def _ensure_worksheets(service, spreadsheet_id: str) -> None:
    meta = _with_retry(
        lambda: service.spreadsheets().get(spreadsheetId=spreadsheet_id).execute()
    )
    existing_titles = {s["properties"]["title"] for s in meta.get("sheets", [])}
    required = {
        "Orders": [
            "Order ID",
            "Customer Name",
            "Customer Email",
            "Product Name",
            "Quantity",
            "Unit Price",
            "Total Amount",
            "Status",
            "Order Date",
        ],
        "Customers": [
            "Customer ID",
            "Customer Name",
            "Customer Email",
            "Total Orders",
            "Total Spending",
        ],
        "Revenue": [
            "Product Name",
            "Units Sold",
            "Total Revenue",
        ],
    }

    requests = [
        {"addSheet": {"properties": {"title": title}}}
        for title in required
        if title not in existing_titles
    ]
    if requests:
        _with_retry(
            lambda: service.spreadsheets()
            .batchUpdate(spreadsheetId=spreadsheet_id, body={"requests": requests})
            .execute()
        )

    for title, headers in required.items():
        res = _with_retry(
            lambda t=title: service.spreadsheets()
            .values()
            .get(spreadsheetId=spreadsheet_id, range=f"{t}!A1:Z1")
            .execute()
        )
        if not res.get("values"):
            _with_retry(
                lambda t=title, h=headers: service.spreadsheets()
                .values()
                .update(
                    spreadsheetId=spreadsheet_id,
                    range=f"{t}!A1",
                    valueInputOption="USER_ENTERED",
                    body={"values": [h]},
                )
                .execute()
            )


def _refresh_customers_and_revenue(service, spreadsheet_id: str, db: Session) -> tuple[int, int]:
    orders = db.query(models.Order).order_by(models.Order.order_time.asc()).all()
    customers = db.query(models.Customer).filter(models.Customer.role != "ADMIN").all()
    cust_rows: list[list[Any]] = [
        ["Customer ID", "Customer Name", "Customer Email", "Total Orders", "Total Spending"]
    ]
    for c in customers:
        cnt = 0
        spent = 0.0
        for o in orders:
            if o.customer_id == c.id or (
                c.email and o.customer_email and o.customer_email.lower() == c.email.lower()
            ):
                cnt += 1
                if o.status != "CANCELLED":
                    spent += float(o.amount or 0)
        cust_rows.append([c.id, c.name, c.email or "", cnt, spent])

    _with_retry(
        lambda: service.spreadsheets()
        .values()
        .clear(spreadsheetId=spreadsheet_id, range="Customers!A:E")
        .execute()
    )
    _with_retry(
        lambda: service.spreadsheets()
        .values()
        .update(
            spreadsheetId=spreadsheet_id,
            range="Customers!A1",
            valueInputOption="USER_ENTERED",
            body={"values": cust_rows},
        )
        .execute()
    )

    grouped = (
        db.query(
            models.Order.product_name,
            func.coalesce(func.sum(models.Order.quantity), 0),
            func.coalesce(func.sum(models.Order.amount), 0),
        )
        .filter(models.Order.status != "CANCELLED")
        .group_by(models.Order.product_name)
        .order_by(desc(func.sum(models.Order.amount)))
        .all()
    )
    rev_rows: list[list[Any]] = [["Product Name", "Units Sold", "Total Revenue"]]
    for pname, units, rev in grouped:
        rev_rows.append([pname, int(units or 0), float(rev or 0)])

    _with_retry(
        lambda: service.spreadsheets()
        .values()
        .clear(spreadsheetId=spreadsheet_id, range="Revenue!A:C")
        .execute()
    )
    _with_retry(
        lambda: service.spreadsheets()
        .values()
        .update(
            spreadsheetId=spreadsheet_id,
            range="Revenue!A1",
            valueInputOption="USER_ENTERED",
            body={"values": rev_rows},
        )
        .execute()
    )
    return len(cust_rows) - 1, len(rev_rows) - 1


def sync_order_to_google_sheets(
    order_event: dict[str, Any], db: Session | None = None
) -> dict[str, Any]:
    """Idempotently sync a single order to Orders tab and update Customers/Revenue tabs."""
    status_info = get_google_sheets_status()
    if not status_info["configured"]:
        _log_sheets_event(
            db, order_event.get("order_id"), status_info["status"], status_info["message"]
        )
        return status_info

    spreadsheet_id = settings.google_spreadsheet_id.strip()
    order_id = str(order_event["order_id"])

    try:
        service = _get_sheets_service()
        _ensure_worksheets(service, spreadsheet_id)

        existing = _with_retry(
            lambda: service.spreadsheets()
            .values()
            .get(spreadsheetId=spreadsheet_id, range="Orders!A2:A")
            .execute()
        )
        existing_ids = {
            row[0] for row in existing.get("values", []) if row and len(row) > 0
        }
        if order_id in existing_ids:
            msg = f"Order {order_id} already present in Google Sheets (idempotent skip)."
            _log_sheets_event(db, order_id, "SKIPPED", msg)
            return {"status": "SKIPPED", "configured": True, "message": msg}

        row = [
            order_id,
            order_event.get("customer_name", ""),
            order_event.get("customer_email") or "",
            order_event.get("product_name", ""),
            order_event.get("quantity", 1),
            order_event.get("unit_price", 0),
            order_event.get("amount", 0),
            order_event.get("status", "PLACED"),
            order_event.get("order_time", ""),
        ]
        _with_retry(
            lambda: service.spreadsheets()
            .values()
            .append(
                spreadsheetId=spreadsheet_id,
                range="Orders!A:I",
                valueInputOption="USER_ENTERED",
                insertDataOption="INSERT_ROWS",
                body={"values": [row]},
            )
            .execute()
        )

        if db is not None:
            _refresh_customers_and_revenue(service, spreadsheet_id, db)

        msg = f"Synchronized order {order_id} to Google Sheets."
        _log_sheets_event(db, order_id, "SUCCESS", msg)
        return {"status": "SUCCESS", "configured": True, "message": msg}
    except Exception as exc:
        err = f"Google Sheets sync failed for {order_id}: {exc}"
        logger.exception(err)
        _log_sheets_event(db, order_id, "FAILED", err)
        return {"status": "FAILED", "configured": True, "message": err}


def sync_all_to_google_sheets(db: Session) -> dict[str, Any]:
    """Full idempotent synchronization of Orders, Customers, and Revenue worksheets."""
    status_info = get_google_sheets_status()
    if not status_info["configured"]:
        _log_sheets_event(db, "full-sync", status_info["status"], status_info["message"])
        return status_info

    spreadsheet_id = settings.google_spreadsheet_id.strip()
    try:
        service = _get_sheets_service()
        _ensure_worksheets(service, spreadsheet_id)

        existing = _with_retry(
            lambda: service.spreadsheets()
            .values()
            .get(spreadsheetId=spreadsheet_id, range="Orders!A2:A")
            .execute()
        )
        existing_ids = {row[0] for row in existing.get("values", []) if row}

        orders = db.query(models.Order).order_by(models.Order.order_time.asc()).all()
        new_order_rows = [
            [
                o.order_id,
                o.customer_name,
                o.customer_email or "",
                o.product_name,
                int(o.quantity),
                float(o.unit_price),
                float(o.amount),
                o.status,
                o.order_time.isoformat() if o.order_time else "",
            ]
            for o in orders
            if o.order_id not in existing_ids
        ]

        if new_order_rows:
            _with_retry(
                lambda: service.spreadsheets()
                .values()
                .append(
                    spreadsheetId=spreadsheet_id,
                    range="Orders!A:I",
                    valueInputOption="USER_ENTERED",
                    insertDataOption="INSERT_ROWS",
                    body={"values": new_order_rows},
                )
                .execute()
            )

        cust_count, rev_count = _refresh_customers_and_revenue(service, spreadsheet_id, db)

        msg = f"Synced {len(new_order_rows)} new order(s), {cust_count} customer(s), {rev_count} product revenue row(s)."
        _log_sheets_event(db, "full-sync", "SUCCESS", msg)
        return {
            "status": "SUCCESS",
            "configured": True,
            "new_orders_synced": len(new_order_rows),
            "customers_synced": cust_count,
            "revenue_rows_synced": rev_count,
            "message": msg,
        }
    except Exception as exc:
        err = f"Full Google Sheets sync failed: {exc}"
        logger.exception(err)
        _log_sheets_event(db, "full-sync", "FAILED", err)
        return {"status": "FAILED", "configured": True, "message": err}
