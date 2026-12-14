# OrderFlow Enterprise

A full-stack e-commerce and real-time data engineering platform built with React, TypeScript, Vite, FastAPI, MySQL 8.4, Apache Kafka 3.9, openpyxl, Google Sheets API, SMTP email notifications, and Apache Airflow.

## 1. Architecture

```text
React + TypeScript + Vite (5173)
        │
        ▼
FastAPI Backend API (8000) ──► MySQL 8.4 (3307 -> 3306)
        │                       [products, customers, orders, order_status_history,
        │                        order_otp_codes, revoked_tokens, processed_events,
        │                        integration_logs]
        ▼
Apache Kafka 3.9 KRaft (9092) — topic: orders (3 partitions)
        │
        ▼
Kafka Reporting Consumer ──► reports/orders.jsonl
                         ──► reports/OrderFlow_Reports.xlsx (Orders, Customers, Revenue)
                         ──► Google Sheets API (optional, idempotent)
                         ──► SMTP Admin Notifications (optional)

Apache Airflow (5 DAGs)  ──► Daily Summary, Revenue Excel, Google Sheets Sync,
                             Data Validation, Inventory Monitoring
```

- **Order Persistence First**: The API commits orders and initial `PLACED` status history to MySQL inside an atomic transaction before publishing to Kafka.
- **Idempotent Streaming**: The Kafka producer uses `enable_idempotence=True`, `acks="all"`, and `order_id` keys across the 3-partition `orders` topic; the consumer enforces DB-backed deduplication via `processed_events` plus JSONL/DLQ handling (`reports/orders_dlq.jsonl`).
- **Security**: PBKDF2-SHA256 password hashing, HS256 JWT bearer tokens with DB-persisted logout revocation (`revoked_tokens`), strict customer order ownership checks, sliding-window rate limiting, and OTP verification on `/api/my-orders` when SMTP is configured (with an explicitly labelled development-only mode when SMTP is unconfigured).

## 2. Technology Stack

- **Frontend**: React, TypeScript, Vite, Lucide Icons
- **Backend**: Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.0, PyMySQL
- **Database**: MySQL 8.4
- **Streaming**: Apache Kafka 3.9.1 (KRaft mode, 3 partitions)
- **Orchestration**: Apache Airflow (`airflow/dags/`)
- **Reporting**: Microsoft Excel (`openpyxl`) + JSONL
- **Integrations**: Google Sheets API (`google-api-python-client`), SMTP (`smtplib`)
- **Containers**: Docker & Docker Compose

## 3. Folder Structure

```text
orderflow-enterprise/
├── airflow/
│   ├── dags/
│   │   ├── orderflow_common.py
│   │   ├── orderflow_daily_summary.py
│   │   ├── orderflow_revenue_report.py
│   │   ├── orderflow_google_sheets_sync.py
│   │   ├── orderflow_data_validation.py
│   │   └── orderflow_inventory_monitoring.py
│   └── README.md
├── backend/
│   ├── app/
│   │   ├── services/
│   │   │   ├── email_service.py
│   │   │   ├── excel_service.py
│   │   │   ├── order_service.py
│   │   │   └── sheets_service.py
│   │   ├── config.py
│   │   ├── consumer.py
│   │   ├── database.py
│   │   ├── kafka_client.py
│   │   ├── main.py
│   │   ├── migrations.py
│   │   ├── models.py
│   │   ├── schemas.py
│   │   └── security.py
│   ├── tests/
│   │   └── test_api.py
│   ├── Dockerfile
│   ├── pytest.ini
│   └── requirements.txt
├── database/
│   └── init.sql
├── docs/
│   ├── ARCHITECTURE.md
│   └── INTEGRATIONS.md
├── frontend/
│   ├── public/products/
│   ├── src/
│   │   ├── components/
│   │   │   ├── AccountView.tsx
│   │   │   ├── AdminView.tsx
│   │   │   ├── MyOrdersView.tsx
│   │   │   ├── StatusTimeline.tsx
│   │   │   └── StorefrontView.tsx
│   │   ├── api.ts
│   │   ├── App.tsx
│   │   ├── main.tsx
│   │   ├── style.css
│   │   └── types.ts
│   ├── Dockerfile
│   ├── package.json
│   └── tsconfig.json
├── reports/
├── scripts/
│   └── create_topic.sh
├── secrets/
├── .env.example
├── docker-compose.yml
├── PROJECT_PROGRESS.md
└── README.md
```

## 4. Environment Configuration

Copy `.env.example` to `.env` and configure values without committing secrets:

```bash
cp .env.example .env
```

Key environment variables:
- `DATABASE_URL`: SQLAlchemy MySQL URI (e.g. `mysql+pymysql://${MYSQL_USER}:${MYSQL_PASSWORD}@mysql:3306/${MYSQL_DATABASE}`)
- `KAFKA_BOOTSTRAP_SERVERS`: `kafka:9092` (inside Docker)
- `KAFKA_TOPIC_ORDERS`: `orders`
- `KAFKA_CONSUMER_GROUP`: `orderflow-reporting-v1`
- `AUTH_SECRET_KEY`: Random 32+ character signing key for JWT sessions
- `LOW_STOCK_THRESHOLD`: Default `10`
- `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `EMAIL_FROM`, `ADMIN_EMAIL`
- `GOOGLE_SHEETS_ENABLED`, `GOOGLE_SPREADSHEET_ID`, `GOOGLE_APPLICATION_CREDENTIALS`

## 5. Docker Startup & URLs

Start the core stack (never use `docker compose down -v` as it deletes persistent volumes):

```bash
docker compose up --build -d
```

Service URLs:
- **Frontend**: http://localhost:5173
- **Backend API**: http://localhost:8000
- **Interactive API Docs (Swagger)**: http://localhost:8000/docs
- **Health Check**: http://localhost:8000/api/health

Check container health & logs:
```bash
docker compose ps
docker compose logs -f api
docker compose logs -f consumer
```

## 6. MySQL Connection Details

Inside Docker Compose, services connect to host `mysql` port `3306`. From the host machine, MySQL is exposed on port `3307`:
- Host: `127.0.0.1` (host) / `mysql` (Docker network)
- Port: `3307` (host) / `3306` (Docker network)
- Database / User / Password: configured via `MYSQL_DATABASE`, `MYSQL_USER`, `MYSQL_PASSWORD`, and `DATABASE_URL` in `.env` (never hardcode production credentials).

## 7. Kafka Configuration

Kafka 3.9.1 runs in KRaft mode with `KAFKA_NUM_PARTITIONS=3` for topic `orders`.

Verify topic & partitions:
```bash
docker exec orderflow-kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --describe --topic orders
```

## 8. Customer & Admin Workflows

- **Storefront**: Browse products, inspect product detail modals, place guest or authenticated orders.
- **My Orders**: Look up any order by Order ID + Email. When SMTP is configured, 6-digit email OTP verification is enforced; when SMTP is unconfigured, a clearly labelled development-only lookup mode is active.
- **My Account**: Register, sign in, update profile, view personal order history, and inspect order timelines (`PLACED` -> `CONFIRMED` -> `PROCESSING` -> `SHIPPED` -> `DELIVERED` / `CANCELLED`).
- **Admin Console**: Initial admin setup (first visit if no admin exists) or admin sign-in. Manage order statuses, search/filter/paginate orders, inspect inventory & low-stock alerts, view analytics & sales trends, trigger Google Sheets sync, and download formatted Excel reports.

## 9. Excel Report Generation

- Automated generation runs in the Kafka consumer on new orders and on-demand in the Admin Console via **Export Excel** (`GET /api/admin/reports/excel`).
- Workbook tabs: **Orders**, **Customers**, **Revenue** — formatted with frozen header rows, auto-filters, column widths, currency (`₹#,##0.00`), dates (`yyyy-mm-dd hh:mm`), and summary rows calculated from live MySQL records.

## 10. Google Sheets Integration

1. Enable Google Sheets API in Google Cloud and create a Service Account JSON key.
2. Save the key to `secrets/service-account.json` (excluded by `.gitignore`).
3. Share your Google Spreadsheet with the service account email as **Editor**.
4. In `.env`, set `GOOGLE_SHEETS_ENABLED=true`, `GOOGLE_SPREADSHEET_ID=<your-sheet-id>`, and `GOOGLE_APPLICATION_CREDENTIALS=/app/secrets/service-account.json`.
5. When disabled or missing credentials, the API and UI honestly report `DISABLED` or `NOT_CONFIGURED`.

## 11. SMTP Email Notifications

Configure `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `EMAIL_FROM`, and optionally `ADMIN_EMAIL` in `.env`.
Supports HTML emails for order confirmation, status updates, OTP verification, welcome messages, and admin new-order alerts. If unconfigured, sending is disabled gracefully without claiming delivery.

## 12. Apache Airflow Setup

Five DAGs are located in `airflow/dags/`:
- `orderflow_daily_summary`
- `orderflow_revenue_report`
- `orderflow_google_sheets_sync`
- `orderflow_data_validation`
- `orderflow_inventory_monitoring`

Start Airflow alongside the core stack using the optional Compose profile (uses port `8081` by default to avoid conflicts):
```bash
docker compose --profile airflow up -d
```
Or mount `airflow/dags/` into an existing Airflow / Astro CLI environment with `ORDERFLOW_DATABASE_URL` set.

## 13. Testing Commands

Backend tests (pytest):
```bash
docker exec orderflow-api python -m pytest -v
```

Frontend typecheck & production build:
```bash
docker exec orderflow-frontend npm run build
```

Airflow DAG parse validation:
```bash
docker exec astro-cli_646e49-dag-processor-1 python -c "import py_compile, glob; [py_compile.compile(f, doraise=True) for f in glob.glob('/usr/local/airflow/dags/*.py')]"
```

## 14. Troubleshooting

- **API returns 401 on `/api/orders` or `/api/admin/*`**: Customer order data is protected. Sign in via the **Admin Console** tab (or create the initial admin account on first visit).
- **Frontend shows API unreachable**: Confirm `orderflow-api` is healthy (`docker compose ps`) and `CORS_ORIGINS` includes `http://localhost:5173`.
- **OTP verification unavailable**: Configure `SMTP_HOST` and `EMAIL_FROM` in `.env` and restart `api` (`docker compose up -d api`).
