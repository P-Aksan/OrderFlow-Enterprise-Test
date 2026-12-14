"""Customer and order data validation DAG: audits integrity without altering source rows."""
from datetime import datetime, timedelta, timezone
import logging
import os
import sys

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

logger = logging.getLogger("orderflow.airflow.data_validation")


def validate_customer_and_order_data() -> dict:
    from sqlalchemy import text

    engine = get_db_engine()
    with engine.connect() as conn:
        amount_mismatches = conn.execute(
            text(
                "SELECT order_id, quantity, unit_price, amount "
                "FROM orders WHERE ABS(amount - (quantity * unit_price)) > 0.01"
            )
        ).fetchall()
        missing_history = conn.execute(
            text(
                "SELECT o.order_id FROM orders o "
                "LEFT JOIN order_status_history h ON h.order_id = o.order_id "
                "WHERE h.id IS NULL"
            )
        ).fetchall()
        negative_stock = conn.execute(
            text("SELECT sku, name, stock FROM products WHERE stock < 0")
        ).fetchall()
        duplicate_emails = conn.execute(
            text(
                "SELECT LOWER(email) AS email_norm, COUNT(*) AS cnt "
                "FROM customers WHERE email IS NOT NULL "
                "GROUP BY LOWER(email) HAVING cnt > 1"
            )
        ).fetchall()

    report = {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "amount_mismatch_count": len(amount_mismatches),
        "orders_missing_history_count": len(missing_history),
        "negative_stock_count": len(negative_stock),
        "duplicate_customer_email_count": len(duplicate_emails),
        "healthy": (
            len(amount_mismatches) == 0
            and len(negative_stock) == 0
            and len(duplicate_emails) == 0
        ),
    }
    out_path = get_reports_dir() / "data_validation_report.json"
    write_json_atomic(out_path, report)
    logger.info("Data validation report: %s", report)
    return report


with DAG(
    dag_id="orderflow_data_validation",
    description="Audits customer and order data consistency in MySQL.",
    start_date=datetime(2026, 1, 1),
    schedule=os.environ.get("ORDERFLOW_VALIDATION_SCHEDULE", "0 */6 * * *"),
    catchup=False,
    default_args={
        "owner": "orderflow",
        "retries": 2,
        "retry_delay": timedelta(minutes=5),
        "on_failure_callback": log_task_failure,
    },
    tags=["orderflow", "quality", "validation"],
) as dag:
    PythonOperator(
        task_id="validate_customers_and_orders",
        python_callable=validate_customer_and_order_data,
    )
