"""Comprehensive backend test suite for OrderFlow Enterprise."""
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from openpyxl import load_workbook
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.migrations import run_safe_migrations
from app import models
from app.security import rate_limiter


@pytest.fixture()
def test_env(tmp_path, monkeypatch):
    db_path = tmp_path / "test_orderflow.db"
    engine = create_engine(
        f"sqlite:///{db_path}", connect_args={"check_same_thread": False}
    )
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)

    db = TestingSession()
    run_safe_migrations(engine, db)
    db.add_all(
        [
            models.Product(
                sku="OF-LAP-001",
                name="NovaBook Pro 14",
                category="Laptops",
                price=55000,
                stock=10,
                active=True,
            ),
            models.Product(
                sku="OF-AUD-001",
                name="Sonic Wireless Headphones",
                category="Accessories",
                price=2000,
                stock=5,
                active=True,
            ),
        ]
    )
    db.commit()
    db.close()

    def override_get_db():
        s = TestingSession()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = override_get_db
    import app.main as main_mod
    monkeypatch.setattr(main_mod, "SessionLocal", TestingSession)
    rate_limiter.reset()
    monkeypatch.setattr(settings, "kafka_enabled", False)
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "email_from", "")
    monkeypatch.setattr(settings, "google_sheets_enabled", False)
    monkeypatch.setattr(settings, "reports_dir", str(tmp_path / "reports"))
    monkeypatch.setattr(settings, "auth_secret_key", "test-secret-key-at-least-32-chars")
    monkeypatch.setattr(settings, "admin_email", "")
    monkeypatch.setattr(settings, "admin_password", "")

    with TestClient(app) as client:
        yield client, TestingSession, tmp_path

    app.dependency_overrides.clear()


def test_health_and_products(test_env):
    client, _, _ = test_env
    res = client.get("/api/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["database"] == "connected"

    prod = client.get("/api/products")
    assert prod.status_code == 200
    items = prod.json()
    assert len(items) == 2
    assert items[0]["sku"] == "OF-LAP-001"


def test_guest_checkout_stock_and_my_orders_lookup(test_env):
    client, _, _ = test_env
    # Create guest order
    create_res = client.post(
        "/api/orders",
        json={
            "customer_name": "Priya Sharma",
            "customer_email": "priya@example.com",
            "product_sku": "OF-AUD-001",
            "quantity": 2,
        },
    )
    assert create_res.status_code == 201
    order_id = create_res.json()["order"]["order_id"]

    # Stock should drop from 5 to 3
    prods = {p["sku"]: p for p in client.get("/api/products").json()}
    assert prods["OF-AUD-001"]["stock"] == 3

    # Correct order_id + email succeeds in dev mode when SMTP is unconfigured
    lookup = client.get(f"/api/my-orders/{order_id}?email=priya@example.com")
    assert lookup.status_code == 200
    data = lookup.json()
    assert data["order_id"] == order_id
    assert data["customer_name"] == "Priya Sharma"
    assert data["quantity"] == 2
    assert data["unit_price"] == 2000.0
    assert data["amount"] == 4000.0
    assert data["otp_active"] is False
    assert data["security_mode"] == "development_only_no_smtp"
    assert len(data["timeline"]) == 1

    # Wrong email is denied (404)
    bad_email = client.get(f"/api/my-orders/{order_id}?email=other@example.com")
    assert bad_email.status_code == 404

    # Wrong order ID is denied (404)
    bad_id = client.get("/api/my-orders/OF-NONEXISTENT?email=priya@example.com")
    assert bad_id.status_code == 404


def test_my_orders_otp_mode_when_smtp_configured(test_env, monkeypatch):
    client, _, _ = test_env
    create_res = client.post(
        "/api/orders",
        json={
            "customer_name": "OTP User",
            "customer_email": "otp@example.com",
            "product_sku": "OF-LAP-001",
            "quantity": 1,
        },
    )
    order_id = create_res.json()["order"]["order_id"]

    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "email_from", "noreply@example.com")

    # Direct lookup without OTP token must be rejected
    unauth = client.get(f"/api/my-orders/{order_id}?email=otp@example.com")
    assert unauth.status_code == 401

    captured_code = {}

    def fake_send_otp(to_email, oid, code, expires_minutes, db=None):
        captured_code["code"] = code
        return {"sent": True, "status": "SENT", "message": "mocked"}

    with patch("app.main.send_otp_email", side_effect=fake_send_otp):
        req_res = client.post(
            "/api/my-orders/request-otp",
            json={"order_id": order_id, "email": "otp@example.com"},
        )
    assert req_res.status_code == 200
    assert req_res.json()["otp_sent"] is True

    ver_res = client.post(
        "/api/my-orders/verify-otp",
        json={
            "order_id": order_id,
            "email": "otp@example.com",
            "otp_code": captured_code["code"],
        },
    )
    assert ver_res.status_code == 200
    otp_token = ver_res.json()["otp_token"]

    ok_res = client.get(
        f"/api/my-orders/{order_id}?email=otp@example.com&otp_token={otp_token}"
    )
    assert ok_res.status_code == 200
    assert ok_res.json()["otp_active"] is True
    assert ok_res.json()["security_mode"] == "email_otp_verified"


def test_my_orders_rate_limiting(test_env):
    client, _, _ = test_env
    for _ in range(25):
        client.get("/api/my-orders/OF-000000000000?email=test@example.com")
    limited = client.get("/api/my-orders/OF-000000000000?email=test@example.com")
    assert limited.status_code == 429


def test_customer_auth_and_authorization(test_env):
    client, _, _ = test_env
    # Unauthenticated access to admin orders must fail
    assert client.get("/api/orders").status_code == 401
    assert client.get("/api/customer/orders").status_code == 401

    # Register customer A
    reg_a = client.post(
        "/api/auth/register",
        json={
            "name": "Alice Customer",
            "email": "alice@example.com",
            "password": "Password123",
            "phone": "9999999999",
        },
    )
    assert reg_a.status_code == 201
    token_a = reg_a.json()["access_token"]

    # Duplicate registration blocked
    dup = client.post(
        "/api/auth/register",
        json={
            "name": "Alice Again",
            "email": "alice@example.com",
            "password": "Password123",
        },
    )
    assert dup.status_code == 409

    # Register customer B
    reg_b = client.post(
        "/api/auth/register",
        json={
            "name": "Bob Customer",
            "email": "bob@example.com",
            "password": "Password123",
        },
    )
    token_b = reg_b.json()["access_token"]

    # Alice places an order
    order_a = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {token_a}"},
        json={
            "customer_name": "Alice Customer",
            "customer_email": "alice@example.com",
            "product_sku": "OF-LAP-001",
            "quantity": 1,
        },
    )
    assert order_a.status_code == 201
    oid_a = order_a.json()["order"]["order_id"]

    # Alice sees her order
    my_list = client.get(
        "/api/customer/orders", headers={"Authorization": f"Bearer {token_a}"}
    )
    assert my_list.status_code == 200
    assert len(my_list.json()) == 1
    assert my_list.json()[0]["order_id"] == oid_a

    # Bob cannot access Alice's order (403)
    bob_get = client.get(
        f"/api/customer/orders/{oid_a}",
        headers={"Authorization": f"Bearer {token_b}"},
    )
    assert bob_get.status_code == 403

    # Customer cannot access admin endpoints (403)
    assert (
        client.get("/api/orders", headers={"Authorization": f"Bearer {token_a}"}).status_code
        == 403
    )

    # Logout revokes token
    logout_res = client.post(
        "/api/auth/logout", headers={"Authorization": f"Bearer {token_a}"}
    )
    assert logout_res.status_code == 200
    assert (
        client.get(
            "/api/customer/profile", headers={"Authorization": f"Bearer {token_a}"}
        ).status_code
        == 401
    )


def test_admin_order_tracking_excel_and_integrations(test_env):
    client, _, tmp_path = test_env

    # Admin initial setup
    setup = client.post(
        "/api/auth/admin/setup",
        json={
            "name": "Super Admin",
            "email": "admin@orderflow.com",
            "password": "AdminPassword123",
        },
    )
    assert setup.status_code == 201
    admin_token = setup.json()["access_token"]
    headers = {"Authorization": f"Bearer {admin_token}"}

    # Second admin setup blocked
    assert (
        client.post(
            "/api/auth/admin/setup",
            json={
                "name": "Rogue",
                "email": "rogue@orderflow.com",
                "password": "Password123",
            },
        ).status_code
        == 403
    )

    # Create order
    res = client.post(
        "/api/orders",
        json={
            "customer_name": "Ravi Verma",
            "customer_email": "ravi@example.com",
            "product_sku": "OF-AUD-001",
            "quantity": 2,
        },
    )
    oid = res.json()["order"]["order_id"]

    # Transition PLACED -> CONFIRMED -> SHIPPED -> DELIVERED
    for next_st in ("CONFIRMED", "SHIPPED", "DELIVERED"):
        upd = client.patch(
            f"/api/admin/orders/{oid}/status",
            headers=headers,
            json={"status": next_st, "note": f"Moved to {next_st}"},
        )
        assert upd.status_code == 200
        assert upd.json()["order"]["status"] == next_st

    # Invalid transition from DELIVERED -> CANCELLED
    bad_upd = client.patch(
        f"/api/admin/orders/{oid}/status",
        headers=headers,
        json={"status": "CANCELLED"},
    )
    assert bad_upd.status_code == 409

    # Excel export check
    xlsx_res = client.get("/api/admin/reports/excel", headers=headers)
    assert xlsx_res.status_code == 200
    out_xlsx = tmp_path / "downloaded.xlsx"
    out_xlsx.write_bytes(xlsx_res.content)
    wb = load_workbook(out_xlsx)
    assert wb.sheetnames == ["Orders", "Customers", "Revenue"]
    assert wb["Orders"].cell(2, 1).value == oid
    wb.close()

    # Integrations status check (NOT_CONFIGURED / DISABLED when unset)
    integ = client.get("/api/admin/integrations/status", headers=headers)
    assert integ.status_code == 200
    assert integ.json()["smtp"]["configured"] is False
    assert integ.json()["google_sheets"]["status"] == "DISABLED"


def test_kafka_consumer_idempotency(test_env, monkeypatch):
    _, TestingSession, tmp_path = test_env
    from app import consumer

    monkeypatch.setattr(consumer, "SessionLocal", TestingSession)
    monkeypatch.setattr(consumer, "REPORTS_DIR", tmp_path / "reports")
    (tmp_path / "reports").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(consumer, "JSONL_PATH", tmp_path / "reports" / "orders.jsonl")
    monkeypatch.setattr(consumer, "DLQ_PATH", tmp_path / "reports" / "orders_dlq.jsonl")

    sample_event = {
        "event_version": 1,
        "event_type": "order.placed",
        "order_id": "OF-TEST12345678",
        "customer_name": "Kafka Tester",
        "customer_email": "kafka@example.com",
        "product_sku": "OF-LAP-001",
        "product_name": "NovaBook Pro 14",
        "quantity": 1,
        "unit_price": 55000.0,
        "amount": 55000.0,
        "status": "PLACED",
        "order_time": "2026-12-13T10:00:00",
    }

    assert consumer.process_message(sample_event, partition=0, offset=10) is True
    # Duplicate delivery must be ignored safely
    assert consumer.process_message(sample_event, partition=0, offset=11) is True

    lines = (tmp_path / "reports" / "orders.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["order_id"] == "OF-TEST12345678"


def test_smtp_and_google_sheets_mocked_integrations(test_env, monkeypatch):
    client, TestingSession, tmp_path = test_env
    from app.services.email_service import send_order_confirmation_email
    from app.services.sheets_service import sync_all_to_google_sheets

    # 1. SMTP unconfigured returns NOT_CONFIGURED and never claims sent
    res_unconf = send_order_confirmation_email(
        {
            "order_id": "OF-MAIL001",
            "customer_name": "Mail Tester",
            "customer_email": "mail@example.com",
            "product_name": "NovaBook Pro 14",
            "quantity": 1,
            "amount": 55000.0,
            "status": "PLACED",
        }
    )
    assert res_unconf["sent"] is False
    assert res_unconf["status"] == "NOT_CONFIGURED"

    # 2. SMTP configured uses smtplib.SMTP and confirms delivery
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "email_from", "orders@example.com")
    smtp_instance = MagicMock()
    smtp_instance.__enter__.return_value = smtp_instance
    smtp_instance.send_message.return_value = {}
    with patch("app.services.email_service.smtplib.SMTP", return_value=smtp_instance):
        res_sent = send_order_confirmation_email(
            {
                "order_id": "OF-MAIL001",
                "customer_name": "Mail Tester",
                "customer_email": "mail@example.com",
                "product_name": "NovaBook Pro 14",
                "quantity": 1,
                "amount": 55000.0,
                "status": "PLACED",
            }
        )
    assert res_sent["sent"] is True
    assert res_sent["status"] == "SENT"
    smtp_instance.send_message.assert_called_once()

    # 3. Google Sheets enabled but missing credentials reports NOT_CONFIGURED
    monkeypatch.setattr(settings, "google_sheets_enabled", True)
    monkeypatch.setattr(settings, "google_spreadsheet_id", "")
    db = TestingSession()
    assert sync_all_to_google_sheets(db)["status"] == "NOT_CONFIGURED"

    # 4. Google Sheets configured syncs Orders, Customers, Revenue idempotently
    with patch("app.services.email_service.smtplib.SMTP", return_value=smtp_instance):
        client.post(
            "/api/orders",
            json={
                "customer_name": "Sheet Buyer",
                "customer_email": "sheet@example.com",
                "product_sku": "OF-LAP-001",
                "quantity": 1,
            },
        )
    sa_file = tmp_path / "sa.json"
    sa_file.write_text(
        json.dumps(
            {
                "type": "service_account",
                "client_email": "test@example.iam.gserviceaccount.com",
                "private_key": "mock-test-key",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "google_spreadsheet_id", "sheet-123")
    monkeypatch.setattr(settings, "google_application_credentials", str(sa_file))

    mock_service = MagicMock()
    mock_spreadsheets = mock_service.spreadsheets.return_value
    mock_spreadsheets.get.return_value.execute.return_value = {
        "sheets": [
            {"properties": {"title": "Orders"}},
            {"properties": {"title": "Customers"}},
            {"properties": {"title": "Revenue"}},
        ]
    }
    mock_spreadsheets.values.return_value.get.return_value.execute.return_value = {
        "values": []
    }
    with patch("app.services.sheets_service._get_sheets_service", return_value=mock_service):
        sync_res = sync_all_to_google_sheets(db)
    assert sync_res["status"] == "SUCCESS"
    assert sync_res["new_orders_synced"] == 1
    db.close()


def test_kafka_producer_idempotence_config_and_admin_smtp_test(test_env, monkeypatch):
    client, _, _ = test_env
    from app import kafka_client

    # Ensure KafkaProducer receives max_in_flight_requests_per_connection=1 when enable_idempotence=True
    captured_kwargs = {}

    class DummyProducer:
        def __init__(self, **kwargs):
            captured_kwargs.update(kwargs)

    monkeypatch.setattr(kafka_client, "_producer", None)
    with patch("app.kafka_client.KafkaProducer", DummyProducer):
        kafka_client._get_producer()
    assert captured_kwargs["enable_idempotence"] is True
    assert captured_kwargs["max_in_flight_requests_per_connection"] == 1
    kafka_client._producer = None

    # Admin test endpoint returns NOT_CONFIGURED cleanly when SMTP is missing
    setup = client.post(
        "/api/auth/admin/setup",
        json={
            "name": "Test Admin",
            "email": "admin@orderflow.com",
            "password": "AdminPassword123",
        },
    )
    admin_headers = {"Authorization": f"Bearer {setup.json()['access_token']}"}
    smtp_res = client.post("/api/admin/integrations/smtp/test", headers=admin_headers)
    assert smtp_res.status_code == 200
    assert smtp_res.json()["status"] == "NOT_CONFIGURED"
    assert "SMTP_HOST" in smtp_res.json()["missing_fields"]


def test_swagger_oauth2_token_normalization_and_smtp_auth_error(test_env, monkeypatch):
    client, _, _ = test_env
    import smtplib
    from app.security import create_access_token
    from app.services.email_service import send_email

    # 1. Setup admin and verify Swagger OAuth2 password endpoint (/api/auth/token)
    setup = client.post(
        "/api/auth/admin/setup",
        json={
            "name": "Swagger Admin",
            "email": "admin@orderflow.com",
            "password": "AdminPassword123",
        },
    )
    assert setup.status_code == 201
    admin_id = setup.json()["user"]["id"]

    tok_res = client.post(
        "/api/auth/token",
        data={"username": "admin@orderflow.com", "password": "AdminPassword123"},
    )
    assert tok_res.status_code == 200
    fresh_token = tok_res.json()["access_token"]

    # 2. Fresh token, quoted token, and redundant 'Bearer ' token all resolve cleanly
    for auth_val in (
        f"Bearer {fresh_token}",
        f'Bearer "{fresh_token}"',
        f"Bearer Bearer {fresh_token}",
    ):
        r = client.get("/api/orders", headers={"Authorization": auth_val})
        assert r.status_code == 200

    # 3. Expired token returns clear 401 message
    expired_tok, _, _ = create_access_token(
        subject="admin@orderflow.com",
        role="ADMIN",
        customer_id=admin_id,
        expires_minutes=-5,
    )
    exp_res = client.get(
        "/api/orders", headers={"Authorization": f"Bearer {expired_tok}"}
    )
    assert exp_res.status_code == 401
    assert "expired" in exp_res.json()["detail"].lower()

    # 4. Tampered token rejected cleanly with 401
    tampered = fresh_token[:-4] + "XXXX"
    bad_res = client.get(
        "/api/orders", headers={"Authorization": f"Bearer {tampered}"}
    )
    assert bad_res.status_code == 401

    # 5. SMTPAuthenticationError fails fast (1 attempt, no retries, no secret leak)
    monkeypatch.setattr(settings, "smtp_host", "smtp.gmail.com")
    monkeypatch.setattr(settings, "email_from", "orders@example.com")
    monkeypatch.setattr(settings, "smtp_password", "super-secret-app-pw")
    with patch(
        "app.services.email_service._deliver_via_smtp",
        side_effect=smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted"),
    ) as mock_deliver:
        fail_res = send_email(
            "user@example.com", "Test", "body", "<p>body</p>", max_retries=3
        )
    assert mock_deliver.call_count == 1
    assert fail_res["sent"] is False
    assert fail_res["status"] == "FAILED"
    assert "super-secret-app-pw" not in fail_res["message"]


def test_email_outbox_retry_recovery_and_deduplication(test_env, monkeypatch):
    client, TestingSession, tmp_path = test_env
    from datetime import datetime, timedelta, timezone
    import smtplib
    from app import consumer
    from app.services import email_service

    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "email_from", "orders@example.com")
    monkeypatch.setattr(settings, "admin_email", "admin@example.com")
    monkeypatch.setattr(consumer, "SessionLocal", TestingSession)
    monkeypatch.setattr(consumer, "REPORTS_DIR", tmp_path / "reports")
    (tmp_path / "reports").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(consumer, "JSONL_PATH", tmp_path / "reports" / "orders.jsonl")
    monkeypatch.setattr(consumer, "DLQ_PATH", tmp_path / "reports" / "orders_dlq.jsonl")

    # Prevent background outbox thread from racing with deterministic test assertions
    email_service.stop_outbox_worker()

    # 1. Place order -> enqueues customer confirmation in email_outbox
    res = client.post(
        "/api/orders",
        json={
            "customer_name": "Outbox Buyer",
            "customer_email": "buyer@example.com",
            "product_sku": "OF-AUD-001",
            "quantity": 1,
        },
    )
    assert res.status_code == 201
    oid = res.json()["order"]["order_id"]
    order_event = res.json()["order"]

    # 2. Consumer processes Kafka event -> enqueues admin alert in email_outbox
    assert consumer.process_message(order_event, partition=0, offset=1) is True
    # Duplicate Kafka replay must NOT enqueue another admin alert
    assert consumer.process_message(order_event, partition=0, offset=2) is True

    db = TestingSession()
    rows = db.query(models.EmailOutbox).filter_by(order_id=oid).order_by(models.EmailOutbox.id.asc()).all()
    assert len(rows) == 2
    assert {r.email_type for r in rows} == {"order_confirmation", "admin_alert"}
    db.close()

    # 3. Attempt 1 fails with transient SMTPServerDisconnected -> stays PENDING with next_retry_at
    with patch(
        "app.services.email_service._deliver_via_smtp",
        side_effect=smtplib.SMTPServerDisconnected("Connection unexpectedly closed"),
    ):
        processed = email_service.process_pending_outbox_once(TestingSession, limit=10)
    assert processed == 2

    db = TestingSession()
    rows = db.query(models.EmailOutbox).filter_by(order_id=oid).all()
    assert all(r.status == "PENDING" and r.attempts == 1 for r in rows)
    # Fast-forward next_retry_at to simulate backoff elapsed
    past = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=10)
    for r in rows:
        r.next_retry_at = past
    db.commit()
    db.close()

    # 4. Attempt 2 succeeds -> both marked SENT, subsequent run sends 0 duplicates
    with patch("app.services.email_service._deliver_via_smtp", return_value="SENT") as ok_mock:
        processed2 = email_service.process_pending_outbox_once(TestingSession, limit=10)
        processed3 = email_service.process_pending_outbox_once(TestingSession, limit=10)
    assert processed2 == 2
    assert processed3 == 0
    assert ok_mock.call_count == 2

    # 5. Stale PROCESSING row (simulating container crash mid-send) recovers on restart
    db = TestingSession()
    stale_time = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=300)
    db.add(
        models.EmailOutbox(
            idempotency_key="recover-test:1",
            email_type="welcome",
            order_id=None,
            recipient_email="recover@example.com",
            subject="Recover",
            text_body="Recover",
            html_body="<p>Recover</p>",
            status="PROCESSING",
            attempts=0,
            max_attempts=5,
            next_retry_at=stale_time,
            created_at=stale_time,
            updated_at=stale_time,
        )
    )
    db.commit()
    db.close()

    with patch("app.services.email_service._deliver_via_smtp", return_value="SENT") as rec_mock:
        recovered_count = email_service.process_pending_outbox_once(TestingSession, limit=10)
    assert recovered_count == 1
    assert rec_mock.call_count == 1

    # 6. Permanent recipient error marks FAILED_PERMANENT immediately
    db = TestingSession()
    email_service.enqueue_email(
        db,
        idempotency_key="perm-fail:1",
        email_type="welcome",
        recipient_email="bad@example.com",
        subject="Bad",
        text_body="Bad",
        html_body="<p>Bad</p>",
    )
    db.close()
    with patch(
        "app.services.email_service._deliver_via_smtp",
        side_effect=email_service._SmtpDeliveryError(
            "SEND_MESSAGE", smtplib.SMTPRecipientsRefused({"bad@example.com": (550, b"No such user")}), permanent=True
        ),
    ):
        email_service.process_pending_outbox_once(TestingSession, limit=10)
    db = TestingSession()
    perm_row = db.query(models.EmailOutbox).filter_by(idempotency_key="perm-fail:1").first()
    assert perm_row.status == "FAILED_PERMANENT"
    assert perm_row.attempts == 1
    db.close()


def test_admin_outbox_and_manual_resend_endpoints(test_env, monkeypatch):
    client, TestingSession, _ = test_env
    from app.services import email_service

    email_service.stop_outbox_worker()
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "email_from", "orders@example.com")
    monkeypatch.setattr(settings, "admin_email", "admin@example.com")

    setup = client.post(
        "/api/auth/admin/setup",
        json={
            "name": "Outbox Admin",
            "email": "admin@orderflow.com",
            "password": "AdminPassword123",
        },
    )
    adm_hdr = {"Authorization": f"Bearer {setup.json()['access_token']}"}

    ord_res = client.post(
        "/api/orders",
        json={
            "customer_name": "Retry Customer",
            "customer_email": "retry@example.com",
            "product_sku": "OF-LAP-001",
            "quantity": 1,
        },
    )
    oid = ord_res.json()["order"]["order_id"]

    # Mark customer_confirmation as FAILED_PERMANENT to simulate earlier exhausted retries
    db = TestingSession()
    row = db.query(models.EmailOutbox).filter_by(idempotency_key=f"order_confirmation:{oid}").first()
    row.status = "FAILED_PERMANENT"
    row.attempts = 5
    db.commit()
    db.close()

    resend_res = client.post(f"/api/admin/orders/{oid}/resend-emails", headers=adm_hdr)
    assert resend_res.status_code == 200
    assert resend_res.json()["notifications"]["customer_confirmation"] == "PENDING"

    outbox_list = client.get(f"/api/admin/emails/outbox?order_id={oid}", headers=adm_hdr)
    assert outbox_list.status_code == 200
    assert len(outbox_list.json()) == 2


def test_indian_phone_normalization_and_masking():
    from app.services.phone_utils import mask_phone, normalize_indian_phone, to_msg91_mobile, to_whatsapp_mobile

    assert normalize_indian_phone("9876543210") == "+919876543210"
    assert normalize_indian_phone("09876543210") == "+919876543210"
    assert normalize_indian_phone("91 98765 43210") == "+919876543210"
    assert normalize_indian_phone("+91-9876543210") == "+919876543210"
    assert normalize_indian_phone("12345") is None
    assert to_msg91_mobile("+919876543210") == "919876543210"
    assert to_whatsapp_mobile("+919876543210") == "919876543210"
    assert mask_phone("+919876543210") == "+91******3210"


def test_sms_and_whatsapp_consent_enforced(test_env, monkeypatch):
    client, TestingSession, _ = test_env
    from unittest.mock import patch
    from app.services import messaging_service

    messaging_service.stop_messaging_outbox_worker()
    monkeypatch.setattr(settings, "msg91_auth_key", "msg91-test-key")
    monkeypatch.setattr(settings, "msg91_sender_id", "ORDFLE")
    monkeypatch.setattr(settings, "msg91_dlt_entity_id", "1234567890")
    monkeypatch.setattr(settings, "msg91_dlt_template_id", "tpl-123")
    monkeypatch.setattr(settings, "whatsapp_access_token", "wa-test-token")
    monkeypatch.setattr(settings, "whatsapp_phone_number_id", "1122334455")
    monkeypatch.setattr(settings, "whatsapp_business_account_id", "9988776655")
    monkeypatch.setattr(settings, "whatsapp_order_template_name", "order_confirmation_utility")

    setup = client.post(
        "/api/auth/admin/setup",
        json={
            "name": "Consent Admin",
            "email": "admin@orderflow.com",
            "password": "AdminPassword123",
        },
    )
    adm_hdr = {"Authorization": f"Bearer {setup.json()['access_token']}"}

    # Customer places order WITHOUT consent -> must record SKIPPED_NO_CONSENT & send zero API calls
    with patch("app.services.messaging_service.httpx.Client") as mock_http:
        res = client.post(
            "/api/orders",
            json={
                "customer_name": "No Consent User",
                "customer_email": "noconsent@example.com",
                "customer_phone": "9876543210",
                "sms_consent": False,
                "whatsapp_consent": False,
                "product_sku": "OF-AUD-001",
                "quantity": 1,
            },
        )
        assert res.status_code == 201
        messaging_service.process_pending_messages_once(TestingSession, limit=10)
        assert mock_http.call_count == 0

    oid = res.json()["order"]["order_id"]
    assert res.json()["messaging_notifications"]["SMS"] == "SKIPPED_NO_CONSENT"
    assert res.json()["messaging_notifications"]["WHATSAPP"] == "SKIPPED_NO_CONSENT"

    # Manual retry must also respect missing consent
    retry_res = client.post(
        f"/api/admin/notifications/{oid}/retry",
        json={"channel": "ALL"},
        headers=adm_hdr,
    )
    assert retry_res.status_code == 200
    assert retry_res.json()["results"]["SMS"] == "SKIPPED_NO_CONSENT"
    assert retry_res.json()["results"]["WHATSAPP"] == "SKIPPED_NO_CONSENT"


def test_msg91_and_whatsapp_delivery_webhooks_and_dedup(test_env, monkeypatch):
    client, TestingSession, _ = test_env
    from unittest.mock import MagicMock, patch
    from app.services import messaging_service

    messaging_service.stop_messaging_outbox_worker()
    monkeypatch.setattr(settings, "msg91_auth_key", "msg91-test-key")
    monkeypatch.setattr(settings, "msg91_sender_id", "ORDFLE")
    monkeypatch.setattr(settings, "msg91_dlt_entity_id", "1234567890")
    monkeypatch.setattr(settings, "msg91_dlt_template_id", "tpl-123")
    monkeypatch.setattr(settings, "msg91_webhook_secret", "msg91-sec")
    monkeypatch.setattr(settings, "whatsapp_access_token", "wa-test-token")
    monkeypatch.setattr(settings, "whatsapp_phone_number_id", "1122334455")
    monkeypatch.setattr(settings, "whatsapp_business_account_id", "9988776655")
    monkeypatch.setattr(settings, "whatsapp_order_template_name", "order_confirmation_utility")
    monkeypatch.setattr(settings, "whatsapp_webhook_verify_token", "wa-verify-tok")

    # 1. Register dedicated test customer with phone + consent -> phone normalized to +91
    reg = client.post(
        "/api/auth/register",
        json={
            "name": "Ravi Test",
            "email": "ravi.test@example.com",
            "password": "CustomerPassword123",
            "phone": "9876501234",
            "sms_consent": True,
            "whatsapp_consent": True,
        },
    )
    assert reg.status_code == 201
    assert reg.json()["user"]["phone"] == "+919876501234"
    cust_hdr = {"Authorization": f"Bearer {reg.json()['access_token']}"}

    # Place order inheriting customer's registered phone and consents
    ord_res = client.post(
        "/api/orders",
        json={
            "customer_name": "Ravi Test",
            "product_sku": "OF-LAP-001",
            "quantity": 1,
        },
        headers=cust_hdr,
    )
    assert ord_res.status_code == 201
    oid = ord_res.json()["order"]["order_id"]
    assert ord_res.json()["messaging_notifications"]["SMS"] == "PENDING"
    assert ord_res.json()["messaging_notifications"]["WHATSAPP"] == "PENDING"

    # 2. Deliver pending notifications with mocked HTTP 200 provider API responses
    def fake_post(url, headers=None, json=None):
        resp = MagicMock()
        resp.status_code = 200
        if "msg91.com" in url:
            assert json["recipients"][0]["mobiles"] == "919876501234"
            resp.json.return_value = {"type": "success", "request_id": "req-msg91-001"}
        else:
            assert "graph.facebook.com" in url
            assert json["to"] == "919876501234"
            resp.json.return_value = {
                "messages": [{"id": "wamid.HBgL12345", "message_status": "accepted"}]
            }
        return resp

    fake_client = MagicMock()
    fake_client.post.side_effect = fake_post
    ctx = MagicMock()
    ctx.__enter__.return_value = fake_client
    ctx.__exit__.return_value = False

    with patch("app.services.messaging_service.httpx.Client", return_value=ctx):
        processed = messaging_service.process_pending_messages_once(TestingSession, limit=10)
    assert processed == 2
    assert fake_client.post.call_count == 2

    # Must be ACCEPTED (NOT SENT or DELIVERED) until webhooks confirm delivery
    db = TestingSession()
    sms_row = db.query(models.MessageNotification).filter_by(order_id=oid, channel="SMS").first()
    wa_row = db.query(models.MessageNotification).filter_by(order_id=oid, channel="WHATSAPP").first()
    assert sms_row.status == "ACCEPTED"
    assert sms_row.provider_message_id == "req-msg91-001"
    assert sms_row.sent_at is None
    assert sms_row.delivered_at is None
    assert wa_row.status == "ACCEPTED"
    assert wa_row.provider_message_id == "wamid.HBgL12345"

    # 3. Duplicate enqueue for same order_id must NOT create new rows or reset status
    dup_res = messaging_service.enqueue_order_notifications(
        db,
        ord_res.json()["order"],
        customer_phone="+919876501234",
        sms_consent=True,
        whatsapp_consent=True,
    )
    assert dup_res["SMS"] == "ACCEPTED"
    assert dup_res["WHATSAPP"] == "ACCEPTED"
    assert db.query(models.MessageNotification).filter_by(order_id=oid).count() == 2
    db.close()

    # 4. Webhooks update ACCEPTED -> DELIVERED / READ
    bad_wh = client.post("/api/webhooks/msg91", json={"requestId": "req-msg91-001", "status": "delivered"})
    assert bad_wh.status_code == 403

    sms_wh = client.post(
        "/api/webhooks/msg91",
        headers={"X-Webhook-Secret": "msg91-sec"},
        json={"requestId": "req-msg91-001", "status": "1", "desc": "DELIVERED"},
    )
    assert sms_wh.status_code == 200
    assert sms_wh.json()["updates"][0]["status"] == "DELIVERED"

    wa_verify = client.get(
        "/api/webhooks/whatsapp",
        params={"hub.mode": "subscribe", "hub.verify_token": "wa-verify-tok", "hub.challenge": "998877"},
    )
    assert wa_verify.status_code == 200
    assert wa_verify.text == "998877"

    wa_wh = client.post(
        "/api/webhooks/whatsapp",
        json={
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "statuses": [{"id": "wamid.HBgL12345", "status": "read"}]
                            }
                        }
                    ]
                }
            ]
        },
    )
    assert wa_wh.status_code == 200
    assert wa_wh.json()["updates"][0]["status"] == "READ"

    # 5. Admin notifications endpoint returns masked phone and separate SMS/WA/Email statuses
    setup = client.post(
        "/api/auth/admin/setup",
        json={
            "name": "Notif Admin",
            "email": "admin@orderflow.com",
            "password": "AdminPassword123",
        },
    )
    adm_hdr = {"Authorization": f"Bearer {setup.json()['access_token']}"}
    notif_list = client.get(f"/api/admin/notifications?order_id={oid}", headers=adm_hdr)
    assert notif_list.status_code == 200
    item = notif_list.json()[0]
    assert item["mobile_masked"] == "+91******1234"
    assert "+919876501234" not in str(item)
    assert item["sms_status"] == "DELIVERED"
    assert item["whatsapp_status"] == "READ"
    assert item["sms_delivered_at"] is not None


def test_messaging_timeout_retry_and_permanent_failure(test_env, monkeypatch):
    client, TestingSession, _ = test_env
    from datetime import datetime, timezone
    from unittest.mock import MagicMock, patch
    import httpx
    from app.services import messaging_service

    messaging_service.stop_messaging_outbox_worker()
    monkeypatch.setattr(settings, "msg91_auth_key", "msg91-test-key")
    monkeypatch.setattr(settings, "msg91_sender_id", "ORDFLE")
    monkeypatch.setattr(settings, "msg91_dlt_entity_id", "1234567890")
    monkeypatch.setattr(settings, "msg91_dlt_template_id", "tpl-123")
    monkeypatch.setattr(settings, "whatsapp_access_token", "wa-test-token")
    monkeypatch.setattr(settings, "whatsapp_phone_number_id", "1122334455")
    monkeypatch.setattr(settings, "whatsapp_business_account_id", "9988776655")
    monkeypatch.setattr(settings, "whatsapp_order_template_name", "order_confirmation_utility")

    setup = client.post(
        "/api/auth/admin/setup",
        json={
            "name": "Retry Admin",
            "email": "admin@orderflow.com",
            "password": "AdminPassword123",
        },
    )
    adm_hdr = {"Authorization": f"Bearer {setup.json()['access_token']}"}

    # Test separate provider test endpoints (mocked)
    ok_resp = MagicMock()
    ok_resp.status_code = 200
    ok_resp.json.side_effect = [
        {"type": "success", "request_id": "req-test-1"},
        {"messages": [{"id": "wamid.test1"}]},
    ]
    mock_cli = MagicMock()
    mock_cli.post.return_value = ok_resp
    mock_ctx = MagicMock()
    mock_ctx.__enter__.return_value = mock_cli
    mock_ctx.__exit__.return_value = False
    with patch("app.services.messaging_service.httpx.Client", return_value=mock_ctx):
        sms_test = client.post("/api/admin/integrations/msg91/test", json={"phone": "9876543210"}, headers=adm_hdr)
        wa_test = client.post("/api/admin/integrations/whatsapp/test", json={"phone": "+919876543210"}, headers=adm_hdr)
    assert sms_test.status_code == 200 and sms_test.json()["status"] == "ACCEPTED"
    assert wa_test.status_code == 200 and wa_test.json()["status"] == "ACCEPTED"

    # Place order with both SMS and WhatsApp consent
    ord_res = client.post(
        "/api/orders",
        json={
            "customer_name": "Timeout Case",
            "customer_phone": "+919123456789",
            "sms_consent": True,
            "whatsapp_consent": True,
            "product_sku": "OF-AUD-001",
            "quantity": 1,
        },
    )
    oid = ord_res.json()["order"]["order_id"]

    # Simulate timeout on SMS and 400 permanent template error on WhatsApp
    def mixed_post(url, headers=None, json=None):
        if "msg91.com" in url:
            raise httpx.ReadTimeout("MSG91 timed out")
        bad = MagicMock()
        bad.status_code = 400
        bad.text = "Template not approved"
        bad.json.return_value = {"error": {"code": 132001, "message": "Template name does not exist"}}
        return bad

    err_cli = MagicMock()
    err_cli.post.side_effect = mixed_post
    err_ctx = MagicMock()
    err_ctx.__enter__.return_value = err_cli
    err_ctx.__exit__.return_value = False
    with patch("app.services.messaging_service.httpx.Client", return_value=err_ctx):
        messaging_service.process_pending_messages_once(TestingSession, limit=10)

    db = TestingSession()
    sms_row = db.query(models.MessageNotification).filter_by(order_id=oid, channel="SMS").first()
    wa_row = db.query(models.MessageNotification).filter_by(order_id=oid, channel="WHATSAPP").first()
    assert sms_row.status == "PENDING"
    assert sms_row.attempts == 1
    assert "timed out" in (sms_row.last_error or "").lower()
    assert wa_row.status == "FAILED_PERMANENT"
    assert wa_row.attempts == 1

    # Advance SMS retry window and deliver successfully
    sms_row.next_retry_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.commit()
    db.close()

    rec_resp = MagicMock()
    rec_resp.status_code = 200
    rec_resp.json.return_value = {"type": "success", "request_id": "req-msg91-retry-ok"}
    rec_cli = MagicMock()
    rec_cli.post.return_value = rec_resp
    rec_ctx = MagicMock()
    rec_ctx.__enter__.return_value = rec_cli
    rec_ctx.__exit__.return_value = False
    with patch("app.services.messaging_service.httpx.Client", return_value=rec_ctx):
        messaging_service.process_pending_messages_once(TestingSession, limit=10)

    db = TestingSession()
    sms_row = db.query(models.MessageNotification).filter_by(order_id=oid, channel="SMS").first()
    assert sms_row.status == "ACCEPTED"
    assert sms_row.attempts == 2
    db.close()

    # Manual admin retry requeues FAILED_PERMANENT WhatsApp without resending ACCEPTED SMS
    retry_res = client.post(
        f"/api/admin/notifications/{oid}/retry",
        json={"channel": "ALL"},
        headers=adm_hdr,
    )
    assert retry_res.status_code == 200
    assert retry_res.json()["results"]["SMS"] == "ALREADY_ACCEPTED"
    assert retry_res.json()["results"]["WHATSAPP"] == "QUEUED"


def test_production_root_and_cors_origin_handling(test_env):
    client, _, _ = test_env
    root = client.get("/")
    assert root.status_code == 200
    assert root.json()["status"] == "ok"

    from app.config import Settings

    s = Settings(cors_origins="http://localhost:5173, https://p-aksan.github.io/")
    assert s.origins == ["http://localhost:5173", "https://p-aksan.github.io"]
    assert "*" not in s.origins
