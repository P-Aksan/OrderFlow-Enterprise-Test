"""Automated Excel workbook generation using openpyxl from live MySQL records."""
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import tempfile
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sqlalchemy import desc, func
from sqlalchemy.orm import Session

from ..config import settings
from .. import models

logger = logging.getLogger(__name__)

CURRENCY_FORMAT = "₹#,##0.00"
DATE_FORMAT = "yyyy-mm-dd hh:mm"

HEADER_FILL = PatternFill(start_color="31256E", end_color="31256E", fill_type="solid")
HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
SUMMARY_FILL = PatternFill(start_color="EFEAFB", end_color="EFEAFB", fill_type="solid")
SUMMARY_FONT = Font(name="Calibri", size=11, bold=True, color="24213A")
DATA_FONT = Font(name="Calibri", size=10, color="24213A")
THIN_BORDER = Border(
    left=Side(style="thin", color="DCD8EC"),
    right=Side(style="thin", color="DCD8EC"),
    top=Side(style="thin", color="DCD8EC"),
    bottom=Side(style="thin", color="DCD8EC"),
)


def _style_sheet(
    ws,
    headers: list[str],
    currency_cols: set[int],
    date_cols: set[int],
    int_cols: set[int],
) -> None:
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(ws.max_row, 1)}"

    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = THIN_BORDER
    ws.row_dimensions[1].height = 24

    for row_idx in range(2, ws.max_row + 1):
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=row_idx, column=col_idx)
            cell.font = DATA_FONT
            cell.border = THIN_BORDER
            if col_idx in currency_cols:
                cell.number_format = CURRENCY_FORMAT
                cell.alignment = Alignment(horizontal="right", vertical="center")
            elif col_idx in date_cols:
                cell.number_format = DATE_FORMAT
                cell.alignment = Alignment(horizontal="center", vertical="center")
            elif col_idx in int_cols:
                cell.number_format = "#,##0"
                cell.alignment = Alignment(horizontal="right", vertical="center")
            else:
                cell.alignment = Alignment(horizontal="left", vertical="center")

    # Auto-fit column widths with reasonable bounds
    for col_idx in range(1, len(headers) + 1):
        max_len = len(str(headers[col_idx - 1]))
        for row_idx in range(2, ws.max_row + 1):
            val = ws.cell(row=row_idx, column=col_idx).value
            if val is not None:
                text = val.strftime("%Y-%m-%d %H:%M") if isinstance(val, datetime) else str(val)
                if len(text) > max_len:
                    max_len = len(text)
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max(max_len + 5, 14), 40)


def _append_summary_row(ws, col_count: int, values: dict[int, Any]) -> None:
    row_idx = ws.max_row + 1
    for col_idx in range(1, col_count + 1):
        cell = ws.cell(row=row_idx, column=col_idx, value=values.get(col_idx, ""))
        cell.fill = SUMMARY_FILL
        cell.font = SUMMARY_FONT
        cell.border = THIN_BORDER


def generate_excel_report(
    db: Session, output_path: Path | None = None
) -> Path:
    """Build a professionally formatted Excel workbook from actual MySQL database records."""
    reports_dir = Path(settings.reports_dir)
    try:
        reports_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        reports_dir = Path(tempfile.gettempdir()) / "orderflow_reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
    target_path = output_path or (reports_dir / "OrderFlow_Reports.xlsx")
    tmp_path = target_path.with_suffix(".tmp.xlsx")

    wb = Workbook()

    # -------------------------------------------------
    # Worksheet 1: Orders
    # -------------------------------------------------
    ws_orders = wb.active
    ws_orders.title = "Orders"
    order_headers = [
        "Order ID",
        "Customer Name",
        "Customer Email",
        "Product Name",
        "Quantity",
        "Unit Price",
        "Total Amount",
        "Status",
        "Order Date",
    ]
    ws_orders.append(order_headers)

    orders = (
        db.query(models.Order)
        .order_by(desc(models.Order.order_time))
        .all()
    )
    total_qty = 0
    total_revenue = 0.0
    for o in orders:
        qty = int(o.quantity or 0)
        unit_price = float(o.unit_price or 0)
        amount = float(o.amount or 0)
        total_qty += qty
        total_revenue += amount
        ws_orders.append(
            [
                o.order_id,
                o.customer_name,
                o.customer_email or "Guest",
                o.product_name,
                qty,
                unit_price,
                amount,
                o.status,
                o.order_time,
            ]
        )

    _style_sheet(
        ws_orders,
        order_headers,
        currency_cols={6, 7},
        date_cols={9},
        int_cols={5},
    )
    _append_summary_row(
        ws_orders,
        len(order_headers),
        {
            1: "SUMMARY",
            2: f"{len(orders)} orders",
            5: total_qty,
            7: total_revenue,
        },
    )
    ws_orders.cell(row=ws_orders.max_row, column=5).number_format = "#,##0"
    ws_orders.cell(row=ws_orders.max_row, column=7).number_format = CURRENCY_FORMAT

    # -------------------------------------------------
    # Worksheet 2: Customers
    # -------------------------------------------------
    ws_customers = wb.create_sheet("Customers")
    customer_headers = [
        "Customer ID",
        "Customer Name",
        "Customer Email",
        "Total Orders",
        "Total Spending",
    ]
    ws_customers.append(customer_headers)

    customers = db.query(models.Customer).order_by(models.Customer.id.asc()).all()
    # Aggregate orders by customer_email and customer_id
    email_stats: dict[str, tuple[int, float]] = {}
    id_stats: dict[int, tuple[int, float]] = {}
    for o in orders:
        amt = float(o.amount or 0)
        if o.customer_id is not None:
            cnt, spent = id_stats.get(o.customer_id, (0, 0.0))
            id_stats[o.customer_id] = (cnt + 1, spent + amt)
        elif o.customer_email:
            key = o.customer_email.lower()
            cnt, spent = email_stats.get(key, (0, 0.0))
            email_stats[key] = (cnt + 1, spent + amt)

    total_cust_orders = 0
    total_cust_spending = 0.0
    for c in customers:
        if c.role == "ADMIN":
            continue
        cnt, spent = id_stats.get(c.id, (0, 0.0))
        if cnt == 0 and c.email:
            cnt, spent = email_stats.get(c.email.lower(), (0, 0.0))
        total_cust_orders += cnt
        total_cust_spending += spent
        ws_customers.append(
            [
                c.id,
                c.name,
                c.email or "—",
                cnt,
                spent,
            ]
        )

    _style_sheet(
        ws_customers,
        customer_headers,
        currency_cols={5},
        date_cols=set(),
        int_cols={1, 4},
    )
    _append_summary_row(
        ws_customers,
        len(customer_headers),
        {
            1: "SUMMARY",
            2: f"{max(ws_customers.max_row - 1, 0)} customers",
            4: total_cust_orders,
            5: total_cust_spending,
        },
    )
    ws_customers.cell(row=ws_customers.max_row, column=4).number_format = "#,##0"
    ws_customers.cell(row=ws_customers.max_row, column=5).number_format = CURRENCY_FORMAT

    # -------------------------------------------------
    # Worksheet 3: Revenue
    # -------------------------------------------------
    ws_revenue = wb.create_sheet("Revenue")
    revenue_headers = [
        "Product Name",
        "Units Sold",
        "Total Revenue",
    ]
    ws_revenue.append(revenue_headers)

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

    rev_units = 0
    rev_total = 0.0
    for prod_name, units, rev in grouped:
        u = int(units or 0)
        r = float(rev or 0)
        rev_units += u
        rev_total += r
        ws_revenue.append([prod_name, u, r])

    _style_sheet(
        ws_revenue,
        revenue_headers,
        currency_cols={3},
        date_cols=set(),
        int_cols={2},
    )
    _append_summary_row(
        ws_revenue,
        len(revenue_headers),
        {
            1: "SUMMARY (excl. cancelled)",
            2: rev_units,
            3: rev_total,
        },
    )
    ws_revenue.cell(row=ws_revenue.max_row, column=2).number_format = "#,##0"
    ws_revenue.cell(row=ws_revenue.max_row, column=3).number_format = CURRENCY_FORMAT

    wb.save(tmp_path)
    wb.close()
    os.replace(tmp_path, target_path)
    logger.info("Generated formatted Excel report at %s (%d orders)", target_path, len(orders))
    return target_path


def safe_report_filename(prefix: str = "OrderFlow_Report") -> str:
    clean = "".join(ch for ch in prefix if ch.isalnum() or ch in ("_", "-")).strip("_-")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    return f"{clean or 'OrderFlow_Report'}_{stamp}.xlsx"
