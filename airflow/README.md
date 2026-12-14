# OrderFlow Enterprise — Apache Airflow DAGs

## Implemented DAGs (`airflow/dags/`)
1. `orderflow_daily_summary.py` (`orderflow_daily_summary`) — Daily order & revenue aggregation (`@daily` or `ORDERFLOW_DAILY_SUMMARY_SCHEDULE`).
2. `orderflow_revenue_report.py` (`orderflow_revenue_report`) — Automated `openpyxl` Excel workbook (`Orders`, `Customers`, `Revenue`) + JSON summary (`0 1 * * *` or `ORDERFLOW_REVENUE_SCHEDULE`).
3. `orderflow_google_sheets_sync.py` (`orderflow_google_sheets_sync`) — Idempotent Google Sheets sync when `GOOGLE_SHEETS_ENABLED=true` and credentials exist (`*/30 * * * *` or `ORDERFLOW_SHEETS_SYNC_SCHEDULE`).
4. `orderflow_data_validation.py` (`orderflow_data_validation`) — Customer and order data integrity audit (`0 */6 * * *` or `ORDERFLOW_VALIDATION_SCHEDULE`).
5. `orderflow_inventory_monitoring.py` (`orderflow_inventory_monitoring`) — Low-stock monitoring against `LOW_STOCK_THRESHOLD` (`0 * * * *` or `ORDERFLOW_INVENTORY_SCHEDULE`).

## Environment Variables (No Hardcoded Credentials)
- `ORDERFLOW_DATABASE_URL`: e.g. `mysql+pymysql://orderflow:orderflow@mysql:3306/orderflow` (inside Docker Compose network) or `mysql+pymysql://orderflow:orderflow@host.docker.internal:3307/orderflow` (from external Astro CLI).
- `ORDERFLOW_REPORTS_DIR`: Output directory for Airflow JSON/XLSX reports (default `/opt/airflow/reports`).
- `GOOGLE_SHEETS_ENABLED`, `GOOGLE_SPREADSHEET_ID`, `GOOGLE_APPLICATION_CREDENTIALS`
- `LOW_STOCK_THRESHOLD`: Default `10`.

## Running Airflow with Docker Compose
Airflow is configured under an optional Compose profile (`airflow`) so it never competes with core API/Kafka/MySQL containers unless requested:
```bash
docker compose --profile airflow up -d
```
Or copy `airflow/dags/*.py` into your standalone Airflow / Astro CLI `dags/` directory.
