"""Google Sheets synchronization DAG: idempotently syncs Orders, Customers, and Revenue."""
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from airflow import DAG

try:
    from airflow.providers.standard.operators.python import PythonOperator
except ImportError:
    from airflow.operators.python import PythonOperator

from orderflow_common import (
    get_db_engine,
    get_reports_dir,
    log_task_failure,
    write_json_atomic,
)

logger = logging.getLogger("orderflow.airflow.google_sheets")


def _retry(fn, max_retries: int = 3):
    last_exc = None
    for attempt in range(1, max_retries + 1):
        try:
            return fn()
        except Exception as exc:
            last_exc = exc
            logger.warning("Sheets API attempt %d/%d failed: %s", attempt, max_retries, exc)
            if attempt < max_retries:
                time.sleep(attempt)
    raise last_exc


def sync_google_sheets_task() -> dict:
    from sqlalchemy import text

    enabled = os.environ.get("GOOGLE_SHEETS_ENABLED", "false").lower() == "true"
    spreadsheet_id = os.environ.get("GOOGLE_SPREADSHEET_ID", "").strip()
    creds_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()

    if not enabled:
        result = {"status": "DISABLED", "message": "GOOGLE_SHEETS_ENABLED is false."}
        logger.info(result["message"])
        write_json_atomic(get_reports_dir() / "google_sheets_sync_status.json", result)
        return result

    if not spreadsheet_id or not creds_path or not Path(creds_path).is_file():
        result = {
            "status": "NOT_CONFIGURED",
            "message": "GOOGLE_SPREADSHEET_ID or service-account credentials file missing.",
        }
        logger.warning(result["message"])
        write_json_atomic(get_reports_dir() / "google_sheets_sync_status.json", result)
        return result

    try:
        creds_json = json.loads(Path(creds_path).read_text(encoding="utf-8"))
        if not (creds_json.get("client_email") and creds_json.get("private_key")):
            raise ValueError("Missing client_email or private_key")
    except Exception:
        result = {
            "status": "NOT_CONFIGURED",
            "message": "Service-account JSON file is invalid.",
        }
        write_json_atomic(get_reports_dir() / "google_sheets_sync_status.json", result)
        return result

    from google.oauth2.service_account import Credentials
    from googleapiclient.discovery import build

    creds = Credentials.from_service_account_file(
        creds_path, scopes=["https://www.googleapis.com/auth/spreadsheets"]
    )
    service = build("sheets", "v4", credentials=creds, cache_discovery=False)

    # Ensure Orders, Customers, Revenue worksheets exist
    meta = _retry(lambda: service.spreadsheets().get(spreadsheetId=spreadsheet_id).execute())
    existing_tabs = {s["properties"]["title"] for s in meta.get("sheets", [])}
    required_headers = {
        "Orders": ["Order ID", "Customer Name", "Customer Email", "Product Name", "Quantity", "Unit Price", "Total Amount", "Status", "Order Date"],
        "Customers": ["Customer ID", "Customer Name", "Customer Email", "Total Orders", "Total Spending"],
        "Revenue": ["Product Name", "Units Sold", "Total Revenue"],
    }
    add_reqs = [{"addSheet": {"properties": {"title": t}}} for t in required_headers if t not in existing_tabs]
    if add_reqs:
        _retry(lambda: service.spreadsheets().batchUpdate(spreadsheetId=spreadsheet_id, body={"requests": add_reqs}).execute())

    for tab, headers in required_headers.items():
        r = _retry(lambda t=tab: service.spreadsheets().values().get(spreadsheetId=spreadsheet_id, range=f"{t}!A1:Z1").execute())
        if not r.get("values"):
            _retry(lambda t=tab, h=headers: service.spreadsheets().values().update(spreadsheetId=spreadsheet_id, range=f"{t}!A1", valueInputOption="USER_ENTERED", body={"values": [h]}).execute())

    engine = get_db_engine()
    with engine.connect() as conn:
        orders = conn.execute(
            text(
                "SELECT order_id, customer_name, COALESCE(customer_email,''), product_name, "
                "quantity, unit_price, amount, status, order_time FROM orders ORDER BY order_time ASC"
            )
        ).fetchall()
        customers = conn.execute(
            text(
                "SELECT c.id, c.name, COALESCE(c.email, ''), COUNT(o.id) AS total_orders, "
                "COALESCE(SUM(CASE WHEN o.status != 'CANCELLED' THEN o.amount ELSE 0 END), 0) AS total_spending "
                "FROM customers c LEFT JOIN orders o ON o.customer_id = c.id OR (c.email IS NOT NULL AND LOWER(o.customer_email) = LOWER(c.email)) "
                "WHERE COALESCE(c.role, 'CUSTOMER') != 'ADMIN' "
                "GROUP BY c.id, c.name, c.email ORDER BY total_spending DESC"
            )
        ).fetchall()
        revenue = conn.execute(
            text(
                "SELECT product_name, COALESCE(SUM(quantity), 0) AS units_sold, COALESCE(SUM(amount), 0) AS total_revenue "
                "FROM orders WHERE status != 'CANCELLED' GROUP BY product_name ORDER BY total_revenue DESC"
            )
        ).fetchall()

    existing = _retry(
        lambda: service.spreadsheets().values().get(spreadsheetId=spreadsheet_id, range="Orders!A2:A").execute()
    )
    existing_ids = {r[0] for r in existing.get("values", []) if r}
    new_rows = [
        [
            o[0],
            o[1],
            o[2],
            o[3],
            int(o[4]),
            float(o[5]),
            float(o[6]),
            o[7],
            o[8].isoformat() if hasattr(o[8], "isoformat") else str(o[8]),
        ]
        for o in orders
        if o[0] not in existing_ids
    ]

    if new_rows:
        _retry(
            lambda: service.spreadsheets().values().append(
                spreadsheetId=spreadsheet_id,
                range="Orders!A:I",
                valueInputOption="USER_ENTERED",
                insertDataOption="INSERT_ROWS",
                body={"values": new_rows},
            ).execute()
        )

    cust_rows = [required_headers["Customers"]] + [[int(c[0]), c[1], c[2], int(c[3]), float(c[4])] for c in customers]
    _retry(lambda: service.spreadsheets().values().clear(spreadsheetId=spreadsheet_id, range="Customers!A:E").execute())
    _retry(lambda: service.spreadsheets().values().update(spreadsheetId=spreadsheet_id, range="Customers!A1", valueInputOption="USER_ENTERED", body={"values": cust_rows}).execute())

    rev_rows = [required_headers["Revenue"]] + [[r[0], int(r[1]), float(r[2])] for r in revenue]
    _retry(lambda: service.spreadsheets().values().clear(spreadsheetId=spreadsheet_id, range="Revenue!A:C").execute())
    _retry(lambda: service.spreadsheets().values().update(spreadsheetId=spreadsheet_id, range="Revenue!A1", valueInputOption="USER_ENTERED", body={"values": rev_rows}).execute())

    result = {
        "status": "SUCCESS",
        "synced_at": datetime.now(timezone.utc).isoformat(),
        "new_orders_synced": len(new_rows),
        "total_db_orders": len(orders),
        "customers_synced": len(customers),
        "revenue_rows_synced": len(revenue),
    }
    write_json_atomic(get_reports_dir() / "google_sheets_sync_status.json", result)
    logger.info("Google Sheets sync finished: %s", result)
    return result


with DAG(
    dag_id="orderflow_google_sheets_sync",
    description="Idempotently syncs Orders, Customers, and Revenue to Google Sheets when configured.",
    start_date=datetime(2026, 1, 1),
    schedule=os.environ.get("ORDERFLOW_SHEETS_SYNC_SCHEDULE", "*/30 * * * *"),
    catchup=False,
    default_args={
        "owner": "orderflow",
        "retries": 2,
        "retry_delay": timedelta(minutes=5),
        "on_failure_callback": log_task_failure,
    },
    tags=["orderflow", "integrations", "google-sheets"],
) as dag:
    PythonOperator(
        task_id="sync_orders_to_google_sheets",
        python_callable=sync_google_sheets_task,
    )
