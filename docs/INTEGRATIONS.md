# OrderFlow Enterprise — Integrations Setup Guide

Never paste passwords, SMTP tokens, or Google service-account private keys into chat or commit them to Git. Configure all secrets strictly through `.env` and `secrets/service-account.json` (both excluded by `.gitignore`).

---

## 1. SMTP Email & OTP Verification

OrderFlow uses SMTP for:
- Customer order confirmation emails
- Order status update notifications (`CONFIRMED`, `PROCESSING`, `SHIPPED`, `DELIVERED`, `CANCELLED`)
- Guest order lookup 6-digit OTP verification (`/api/my-orders/request-otp`)
- Welcome emails on customer registration
- Admin new-order alerts

### Required `.env` Variables
```ini
SMTP_HOST=smtp.gmail.com          # or smtp.sendgrid.net / email-smtp.<region>.amazonaws.com
SMTP_PORT=587                     # 587 for STARTTLS, 465 for SSL
SMTP_USERNAME=your-smtp-username
SMTP_PASSWORD=your-app-password   # Use an App Password / provider API key
SMTP_USE_TLS=true
SMTP_USE_SSL=false
EMAIL_FROM=orders@yourdomain.com
ADMIN_EMAIL=admin@yourdomain.com
```

### Provider Examples
- **Gmail**: Enable 2-Step Verification on your Google Account, generate a 16-character **App Password**, set `SMTP_HOST=smtp.gmail.com`, `SMTP_PORT=587`, `SMTP_USE_TLS=true`, `SMTP_USERNAME=<your-gmail>`, `SMTP_PASSWORD=<app-password>`, and `EMAIL_FROM=<your-gmail>`.
- **Port 465 SSL**: Set `SMTP_PORT=465` and `SMTP_USE_SSL=true`, `SMTP_USE_TLS=false`.
- **Unconfigured Fallback**: When `SMTP_HOST` or `EMAIL_FROM` is blank, OrderFlow continues running normally, logs `NOT_CONFIGURED`, disables email sending without claiming delivery, and switches `/api/my-orders` to its labelled `development_only_no_smtp` mode.

### Applying & Testing SMTP
1. Update `.env` locally and restart the API and consumer containers:
   ```bash
   docker compose up -d api consumer
   ```
2. Sign in to the **Admin Console** (`http://localhost:5173`), open **Integrations & Reports**, and confirm SMTP shows `CONFIGURED` (or call `POST /api/admin/integrations/smtp/test` with your admin Bearer token).

---

## 2. Google Sheets Integration

OrderFlow synchronizes **Orders**, **Customers**, and **Revenue** worksheets using a Google Cloud Service Account with `order_id` idempotency to prevent duplicate rows.

### Setup Steps
1. Open [Google Cloud Console](https://console.cloud.google.com/), create or select a project, and enable the **Google Sheets API**.
2. Go to **IAM & Admin → Service Accounts**, create a service account (e.g. `orderflow-sheets-sync`), and create a **JSON key**.
3. Save the downloaded JSON file on your machine to:
   ```text
   d:\OrderFlow_Enterprise\orderflow-enterprise\secrets\service-account.json
   ```
   (Inside Docker containers this is mounted read-only at `/app/secrets/service-account.json`.)
4. Create a Google Spreadsheet and copy its **Spreadsheet ID** from the URL (`https://docs.google.com/spreadsheets/d/<SPREADSHEET_ID>/edit`).
5. Click **Share** on the Google Spreadsheet and grant **Editor** access to the `client_email` address found inside your `service-account.json`.
6. Update `.env`:
   ```ini
   GOOGLE_SHEETS_ENABLED=true
   GOOGLE_SPREADSHEET_ID=<your-spreadsheet-id>
   GOOGLE_APPLICATION_CREDENTIALS=/app/secrets/service-account.json
   ```
7. Restart the API and consumer containers:
   ```bash
   docker compose up -d api consumer
   ```
8. In the **Admin Console → Integrations & Reports**, verify status shows `CONFIGURED` and click **Sync Now** (or run `POST /api/admin/integrations/google-sheets/sync`). Missing tabs (`Orders`, `Customers`, `Revenue`) are created automatically.

### Safety Behavior When Unconfigured
- If `GOOGLE_SHEETS_ENABLED=false`, OrderFlow reports `DISABLED`.
- If enabled while `GOOGLE_SPREADSHEET_ID` or `secrets/service-account.json` is missing/invalid, OrderFlow reports `NOT_CONFIGURED` and never claims sync succeeded.

---

## 3. Apache Airflow

All 5 DAGs live in `airflow/dags/`. Start the optional Airflow profile on port `8081`:
```bash
docker compose --profile airflow up -d
```
Or point an existing Airflow deployment's `dags/` directory at `airflow/dags/` and set `ORDERFLOW_DATABASE_URL`, `GOOGLE_SHEETS_*`, and `LOW_STOCK_THRESHOLD` in its environment.

---

## 4. SMS Notifications (MSG91 with Indian DLT Compliance)

OrderFlow uses **MSG91 Flow v5 API** (`https://control.msg91.com/api/v5/flow`) for transactional SMS order confirmations. Indian telecom regulations require TRAI DLT registration before live SMS traffic is delivered.

### Step-by-Step Account & DLT Approval
1. **DLT Portal Registration** (Jio TrueConnect, Airtel DLT, Vilpower, or BSNL):
   - Register your Principal Entity and note the **DLT Entity ID** (`MSG91_DLT_ENTITY_ID`).
   - Register a 6-character alphabetic transactional Header / Sender ID (e.g., `ORDFLE`) matching `MSG91_SENDER_ID`.
   - Submit a **Service Implicit** DLT Content Template, for example:
     ```text
     Hi {#var#}, your OrderFlow order {#var#} for {#var#} ({#var#}) is {#var#}. Thank you for shopping with OrderFlow Enterprise.
     ```
     (Variables map sequentially to `var1`=customer_name, `var2`=order_id, `var3`=product_name, `var4`=amount in INR, `var5`=status.)
   - Wait for DLT approval and copy the **DLT Template ID** (`MSG91_DLT_TEMPLATE_ID`).
2. **MSG91 Account Setup**:
   - Sign up at MSG91, obtain your **Auth Key** (`MSG91_AUTH_KEY`), import your approved DLT Entity ID, Sender ID, and Template ID into MSG91 Flow, and configure the MSG91 Delivery Report Webhook URL:
     `https://<your-public-domain>/api/webhooks/msg91`
     with header `X-Webhook-Secret: <your MSG91_WEBHOOK_SECRET>`.

### Required `.env` Variables
```ini
MSG91_AUTH_KEY=
MSG91_SENDER_ID=ORDFLE
MSG91_DLT_ENTITY_ID=
MSG91_DLT_TEMPLATE_ID=
MSG91_WEBHOOK_SECRET=
```

---

## 5. WhatsApp Notifications (Meta WhatsApp Cloud API)

OrderFlow uses the official **Meta Graph Cloud API** (`https://graph.facebook.com/{version}/{phone_number_id}/messages`) with an approved **Utility Template**.

### Step-by-Step Meta & Utility Template Approval
1. **Meta Business Portfolio & App**:
   - Create an App in [Meta for Developers](https://developers.facebook.com/) → Add Product **WhatsApp**.
   - Under **WhatsApp → API Setup**, link a dedicated business phone number and copy:
     - **Phone Number ID** (`WHATSAPP_PHONE_NUMBER_ID`)
     - **WhatsApp Business Account ID** (`WHATSAPP_BUSINESS_ACCOUNT_ID`)
   - Generate a permanent **System User Access Token** (`WHATSAPP_ACCESS_TOKEN`) in Meta Business Settings with `whatsapp_business_messaging` and `whatsapp_business_management` permissions.
2. **Utility Template Approval**:
   - In **WhatsApp Manager → Message Templates**, create a **Utility** template named `order_confirmation_utility` (`WHATSAPP_ORDER_TEMPLATE_NAME`) in language `en` (`WHATSAPP_TEMPLATE_LANGUAGE`):
     ```text
     Hi {{1}}, your OrderFlow order {{2}} for {{3}} ({{4}}) is currently {{5}}. Thank you for ordering with OrderFlow Enterprise.
     ```
   - Wait for Meta review approval before enabling live sends.
3. **Delivery Webhook Setup**:
   - Configure Webhook Callback URL: `https://<your-public-domain>/api/webhooks/whatsapp`
   - Verify Token: match `WHATSAPP_WEBHOOK_VERIFY_TOKEN`
   - Optional HMAC verification: set `WHATSAPP_APP_SECRET` from Meta App Settings so `X-Hub-Signature-256` is verified on every delivery/read callback.
   - Subscribe to webhook field: **`messages`** (so `sent`, `delivered`, `read`, and `failed` status events update OrderFlow's `message_notifications` table).

### Delivery Guarantees & Consent
- Customer order placement checks explicit `sms_consent` / `whatsapp_consent` and normalizes Indian mobile numbers to `+91XXXXXXXXXX`. Non-consented orders record `SKIPPED_NO_CONSENT` and are never messaged.
- Provider HTTP acceptance records **`ACCEPTED`** with `provider_message_id` — OrderFlow only transitions records to **`SENT`**, **`DELIVERED`**, or **`READ`** when confirmed by provider webhooks.
- Open **Admin Console → Notifications** to inspect masked phone numbers, SMS/WhatsApp/Email statuses separately, timestamps, errors, and trigger manual retries, or open **Integrations & Reports** to run separate SMS / WhatsApp test sends.
