"""Revenue report generation DAG: builds formatted openpyxl workbook & JSON summary from MySQL."""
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

logger = logging.getLogger("orderflow.airflow.revenue_report")


def generate_revenue_workbook(**context) -> str:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from sqlalchemy import text

    logical_date = context.get("ds") or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    engine = get_db_engine()

    with engine.connect() as conn:
        orders = conn.execute(
            text(
                "SELECT order_id, customer_name, COALESCE(customer_email, 'Guest') AS customer_email, "
                "product_name, quantity, unit_price, amount, status, order_time "
                "FROM orders ORDER BY order_time DESC"
            )
        ).fetchall()
        customers = conn.execute(
            text(
                "SELECT c.id, c.name, COALESCE(c.email, '—') AS email, "
                "COUNT(o.id) AS total_orders, COALESCE(SUM(CASE WHEN o.status != 'CANCELLED' THEN o.amount ELSE 0 END), 0) AS total_spending "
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

    wb = Workbook()
    header_fill = PatternFill(start_color="31256E", end_color="31256E", fill_type="solid")
    header_font = Font(bold=True, color="FFFFFF")

    def populate(ws, headers, rows):
        ws.append(headers)
        ws.freeze_panes = "A2"
        for col in range(1, len(headers) + 1):
            c = ws.cell(1, col)
            c.fill = header_fill
            c.font = header_font
            c.alignment = Alignment(horizontal="center")
        for r in rows:
            ws.append(list(r))
        ws.auto_filter.ref = f"A1:{chr(64 + len(headers))}{max(ws.max_row, 1)}"

    ws_orders = wb.active
    ws_orders.title = "Orders"
    populate(
        ws_orders,
        ["Order ID", "Customer Name", "Customer Email", "Product Name", "Quantity", "Unit Price", "Total Amount", "Status", "Order Date"],
        orders,
    )

    ws_customers = wb.create_sheet("Customers")
    populate(
        ws_customers,
        ["Customer ID", "Customer Name", "Customer Email", "Total Orders", "Total Spending"],
        customers,
    )

    ws_rev = wb.create_sheet("Revenue")
    populate(ws_rev, ["Product Name", "Units Sold", "Total Revenue"], revenue)

    reports_dir = get_reports_dir()
    out_xlsx = reports_dir / f"OrderFlow_Revenue_{logical_date}.xlsx"
    tmp_xlsx = out_xlsx.with_suffix(".tmp.xlsx")
    wb.save(tmp_xlsx)
    wb.close()
    os.replace(tmp_xlsx, out_xlsx)

    write_json_atomic(
        reports_dir / "latest_revenue_report.json",
        {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "workbook_path": str(out_xlsx),
            "orders_count": len(orders),
            "customers_count": len(customers),
            "products_count": len(revenue),
        },
    )
    logger.info("Generated Airflow revenue workbook at %s", out_xlsx)
    return str(out_xlsx)


with DAG(
    dag_id="orderflow_revenue_report",
    description="Generates Excel & JSON revenue reports from OrderFlow MySQL tables.",
    start_date=datetime(2026, 1, 1),
    schedule=os.environ.get("ORDERFLOW_REVENUE_SCHEDULE", "0 1 * * *"),
    catchup=False,
    default_args={
        "owner": "orderflow",
        "retries": 2,
        "retry_delay": timedelta(minutes=5),
        "on_failure_callback": log_task_failure,
    },
    tags=["orderflow", "reporting", "excel"],
) as dag:
    PythonOperator(
        task_id="generate_revenue_workbook",
        python_callable=generate_revenue_workbook,
    )
