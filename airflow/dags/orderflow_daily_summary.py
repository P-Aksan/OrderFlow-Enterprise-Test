"""Daily OrderFlow order summary DAG (idempotent daily aggregation)."""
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

logger = logging.getLogger("orderflow.airflow.daily_summary")


def extract_and_build_daily_summary(**context) -> str:
    from sqlalchemy import text

    logical_date = context.get("ds") or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    engine = get_db_engine()
    query = text(
        """
        SELECT
            DATE(order_time) AS order_date,
            status,
            COUNT(*) AS order_count,
            COALESCE(SUM(quantity), 0) AS units_sold,
            COALESCE(SUM(amount), 0) AS revenue
        FROM orders
        WHERE DATE(order_time) >= DATE_SUB(:target_date, INTERVAL 1 DAY)
          AND DATE(order_time) <= :target_date
        GROUP BY DATE(order_time), status
        ORDER BY order_date DESC, status ASC
        """
    )
    with engine.connect() as conn:
        rows = [dict(r._mapping) for r in conn.execute(query, {"target_date": logical_date})]

    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "logical_date": logical_date,
        "rows": [{k: str(v) for k, v in row.items()} for row in rows],
    }
    out_path = get_reports_dir() / f"daily_summary_{logical_date}.json"
    write_json_atomic(out_path, summary)
    write_json_atomic(get_reports_dir() / "daily_summary.json", summary)
    logger.info("Wrote daily order summary (%d grouped row(s)) to %s", len(rows), out_path)
    return str(out_path)


with DAG(
    dag_id="orderflow_daily_summary",
    description="Aggregates daily OrderFlow order counts and revenue from MySQL.",
    start_date=datetime(2026, 1, 1),
    schedule=os.environ.get("ORDERFLOW_DAILY_SUMMARY_SCHEDULE", "@daily"),
    catchup=False,
    default_args={
        "owner": "orderflow",
        "retries": 2,
        "retry_delay": timedelta(minutes=5),
        "on_failure_callback": log_task_failure,
    },
    tags=["orderflow", "analytics", "daily"],
) as dag:
    PythonOperator(
        task_id="build_daily_order_summary",
        python_callable=extract_and_build_daily_summary,
    )
