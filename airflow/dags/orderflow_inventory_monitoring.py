"""Inventory monitoring DAG: flags low-stock products and writes alert reports."""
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

logger = logging.getLogger("orderflow.airflow.inventory_monitoring")


def check_inventory_levels() -> dict:
    from sqlalchemy import text

    threshold = int(os.environ.get("LOW_STOCK_THRESHOLD", "10"))
    engine = get_db_engine()
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT sku, name, category, stock, active "
                "FROM products WHERE active = TRUE ORDER BY stock ASC"
            )
        ).fetchall()

    items = [
        {
            "sku": r[0],
            "name": r[1],
            "category": r[2],
            "stock": int(r[3]),
            "low_stock": int(r[3]) <= threshold,
        }
        for r in rows
    ]
    alerts = [i for i in items if i["low_stock"]]

    report = {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "threshold": threshold,
        "total_active_products": len(items),
        "low_stock_count": len(alerts),
        "low_stock_alerts": alerts,
        "inventory": items,
    }
    write_json_atomic(get_reports_dir() / "inventory_monitoring.json", report)
    if alerts:
        logger.warning("Low stock alert for %d product(s): %s", len(alerts), [a["sku"] for a in alerts])
    else:
        logger.info("Inventory check healthy across %d products.", len(items))
    return report


with DAG(
    dag_id="orderflow_inventory_monitoring",
    description="Monitors product stock levels and generates low-stock alert reports.",
    start_date=datetime(2026, 1, 1),
    schedule=os.environ.get("ORDERFLOW_INVENTORY_SCHEDULE", "0 * * * *"),
    catchup=False,
    default_args={
        "owner": "orderflow",
        "retries": 2,
        "retry_delay": timedelta(minutes=5),
        "on_failure_callback": log_task_failure,
    },
    tags=["orderflow", "inventory", "monitoring"],
) as dag:
    PythonOperator(
        task_id="monitor_product_inventory",
        python_callable=check_inventory_levels,
    )
