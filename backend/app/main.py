from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import logging
import secrets
from typing import Any
import uuid

from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import desc, func, or_
from sqlalchemy.orm import Session

from .config import settings
from .database import SessionLocal, engine, get_db
from .kafka_client import close_producer, publish_order, publish_status_event
from .migrations import run_safe_migrations
from . import models
from .schemas import (
    AdminSetupRequest,
    CustomerLogin,
    CustomerRegister,
    NotificationRetryPayload,
    OrderCreate,
    OrderStatusUpdate,
    OtpRequestPayload,
    OtpVerifyPayload,
    ProductStockUpdate,
    ProfileUpdate,
    ProviderTestPayload,
)
from .security import (
    create_access_token,
    decode_access_token,
    enforce_rate_limit,
    get_optional_user,
    hash_otp,
    hash_password,
    require_admin,
    require_authenticated_user,
    revoke_token,
    validate_password_strength,
    verify_password,
)
from .services.email_service import (
    enqueue_account_welcome_email,
    enqueue_admin_order_alert,
    enqueue_order_confirmation_email,
    enqueue_order_status_update_email,
    get_smtp_status,
    send_account_welcome_email,
    send_email,
    send_order_confirmation_email,
    send_order_status_update_email,
    send_otp_email,
    start_outbox_worker,
    stop_outbox_worker,
)
from .services.excel_service import generate_excel_report, safe_report_filename
from .services.messaging_service import (
    enqueue_order_notifications,
    get_msg91_status,
    get_whatsapp_status,
    handle_msg91_webhook,
    handle_whatsapp_webhook,
    start_messaging_outbox_worker,
    stop_messaging_outbox_worker,
    test_msg91_connection,
    test_whatsapp_connection,
    verify_whatsapp_signature,
    wake_messaging_outbox_worker,
)
from .services.order_service import (
    ALLOWED_STATUSES,
    ALLOWED_TRANSITIONS,
    get_order_timeline,
    transition_order_status,
)
from .services.phone_utils import mask_phone, normalize_indian_phone
from .services.sheets_service import (
    get_google_sheets_status,
    sync_all_to_google_sheets,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("orderflow.api")

PRODUCT_IMAGES = {
    "OF-LAP-001": "/products/laptop.jpg",
    "OF-MOB-001": "/products/smartphone.jpg",
    "OF-AUD-001": "/products/headphones.jpg",
    "OF-WAT-001": "/products/watch.jpg",
}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db = SessionLocal()
    try:
        run_safe_migrations(engine, db)
        if db.query(models.Product).count() == 0:
            seed_products = [
                ("OF-LAP-001", "NovaBook Pro 14", "Laptops", 55000, 25),
                ("OF-MOB-001", "Pulse 5G Smartphone", "Mobiles", 20000, 40),
                ("OF-AUD-001", "Sonic Wireless Headphones", "Accessories", 2000, 100),
                ("OF-WAT-001", "FitTrack Smart Watch", "Wearables", 4500, 60),
            ]
            for sku, name, category, price, stock in seed_products:
                db.add(
                    models.Product(
                        sku=sku,
                        name=name,
                        category=category,
                        price=price,
                        stock=stock,
                        active=True,
                    )
                )
            db.commit()
    finally:
        db.close()

    start_outbox_worker(SessionLocal)
    start_messaging_outbox_worker(SessionLocal)
    yield
    stop_messaging_outbox_worker()
    stop_outbox_worker()
    close_producer()


app = FastAPI(
    title=settings.app_name,
    version="2.0.0",
    description="Real-time e-commerce order processing, tracking, and analytics API",
    lifespan=lifespan,
    swagger_ui_parameters={"persistAuthorization": False},
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error. Please try again later."},
    )


def _serialize_order(o: models.Order, include_timeline: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "order_id": o.order_id,
        "customer_name": o.customer_name,
        "customer_email": o.customer_email,
        "customer_phone_masked": mask_phone(o.customer_phone) if o.customer_phone else None,
        "sms_consent": bool(o.sms_consent),
        "whatsapp_consent": bool(o.whatsapp_consent),
        "product_sku": o.product_sku,
        "product_name": o.product_name,
        "quantity": int(o.quantity),
        "unit_price": float(o.unit_price),
        "amount": float(o.amount),
        "status": o.status,
        "order_time": o.order_time.isoformat() if o.order_time else None,
        "updated_at": o.updated_at.isoformat() if o.updated_at else None,
        "notes": o.notes,
        "partition": o.kafka_partition,
        "offset": o.kafka_offset,
        "allowed_next_statuses": sorted(ALLOWED_TRANSITIONS.get((o.status or "PLACED").upper(), set())),
    }
    if include_timeline is not None:
        data["timeline"] = include_timeline
    return data


def _serialize_user(user: models.Customer) -> dict[str, Any]:
    return {
        "id": user.id,
        "name": user.name,
        "email": user.email,
        "phone": user.phone,
        "sms_consent": bool(user.sms_consent),
        "whatsapp_consent": bool(user.whatsapp_consent),
        "role": user.role,
        "created_at": user.created_at.isoformat() if user.created_at else None,
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
    }


def _bg_send_order_email(event: dict[str, Any]) -> None:
    db = SessionLocal()
    try:
        send_order_confirmation_email(event, db=db)
    finally:
        db.close()


def _bg_send_status_email(order_id: str, from_status: str | None, to_status: str, note: str | None) -> None:
    db = SessionLocal()
    try:
        order = db.query(models.Order).filter(models.Order.order_id == order_id).first()
        if order:
            send_order_status_update_email(order, from_status, to_status, note, db=db)
    finally:
        db.close()


def _bg_send_welcome_email(email: str, name: str) -> None:
    db = SessionLocal()
    try:
        send_account_welcome_email(email, name, db=db)
    finally:
        db.close()


# --------------------------------------------------
# HEALTH CHECK
# --------------------------------------------------


@app.get("/")
def root_info():
    return {
        "service": settings.app_name,
        "status": "ok",
        "health": "/api/health",
        "docs": "/docs",
    }


@app.get("/api/health")
def health(db: Session = Depends(get_db)):
    try:
        db.query(models.Product).limit(1).all()
        database = "connected"
    except Exception:
        database = "unavailable"

    smtp_info = get_smtp_status()
    sheets_info = get_google_sheets_status()
    msg91_info = get_msg91_status()
    whatsapp_info = get_whatsapp_status()
    return {
        "status": "ok" if database == "connected" else "degraded",
        "service": settings.app_name,
        "database": database,
        "kafka_enabled": settings.kafka_enabled,
        "smtp_configured": smtp_info["configured"],
        "msg91_configured": msg91_info["configured"],
        "whatsapp_configured": whatsapp_info["configured"],
        "google_sheets_status": sheets_info["status"],
    }


# --------------------------------------------------
# PRODUCTS
# --------------------------------------------------


@app.get("/api/products")
def products(db: Session = Depends(get_db)):
    return [
        {
            "sku": p.sku,
            "name": p.name,
            "category": p.category,
            "price": float(p.price),
            "stock": p.stock,
            "low_stock": p.stock <= settings.low_stock_threshold,
            "image_url": PRODUCT_IMAGES.get(p.sku, ""),
        }
        for p in db.query(models.Product).filter_by(active=True).all()
    ]


# --------------------------------------------------
# AUTHENTICATION (CUSTOMER & ADMIN)
# --------------------------------------------------


@app.post(
    "/api/auth/register",
    status_code=201,
    dependencies=[Depends(enforce_rate_limit("auth_register", max_requests=15, window_seconds=60))],
)
def register_customer(
    payload: CustomerRegister,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    validate_password_strength(payload.password)
    email = str(payload.email).strip().lower()
    name = payload.name.strip()
    raw_phone = payload.phone.strip() if payload.phone else None
    phone = normalize_indian_phone(raw_phone) if raw_phone else None
    if raw_phone and (payload.sms_consent or payload.whatsapp_consent) and not phone:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Please enter a valid 10-digit Indian mobile number or +91 format for SMS/WhatsApp notifications.",
        )
    phone = phone or raw_phone
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    existing = db.query(models.Customer).filter(func.lower(models.Customer.email) == email).first()
    if existing and existing.password_hash:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists. Please sign in.",
        )

    pw_hash = hash_password(payload.password)
    if existing:
        existing.name = name
        existing.phone = phone or existing.phone
        existing.sms_consent = bool(payload.sms_consent)
        existing.whatsapp_consent = bool(payload.whatsapp_consent)
        existing.consent_updated_at = now
        existing.password_hash = pw_hash
        existing.role = existing.role or "CUSTOMER"
        existing.is_active = True
        existing.updated_at = now
        existing.last_login_at = now
        customer = existing
    else:
        customer = models.Customer(
            name=name,
            email=email,
            phone=phone,
            sms_consent=bool(payload.sms_consent),
            whatsapp_consent=bool(payload.whatsapp_consent),
            consent_updated_at=now,
            password_hash=pw_hash,
            role="CUSTOMER",
            is_active=True,
            last_login_at=now,
            updated_at=now,
        )
        db.add(customer)

    db.commit()
    db.refresh(customer)

    # Link any prior guest orders placed with this email to the new account
    db.query(models.Order).filter(
        func.lower(models.Order.customer_email) == email,
        models.Order.customer_id.is_(None),
    ).update({models.Order.customer_id: customer.id}, synchronize_session=False)
    db.commit()

    token, _jti, _exp = create_access_token(
        subject=customer.email or str(customer.id),
        role=customer.role,
        customer_id=customer.id,
    )
    enqueue_account_welcome_email(db, email, customer.name)

    return {
        "access_token": token,
        "token_type": "bearer",
        "user": _serialize_user(customer),
    }


def _authenticate_user(db: Session, raw_email: str, password: str) -> dict[str, Any]:
    email = raw_email.strip().lower()
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    # Optional env-based admin credentials
    if (
        settings.admin_email
        and settings.admin_password
        and email == settings.admin_email.strip().lower()
        and password == settings.admin_password
    ):
        admin_row = (
            db.query(models.Customer)
            .filter(func.lower(models.Customer.email) == email)
            .first()
        )
        if not admin_row:
            admin_row = models.Customer(
                name="Operations Admin",
                email=email,
                password_hash=hash_password(password),
                role="ADMIN",
                is_active=True,
                last_login_at=now,
            )
            db.add(admin_row)
        else:
            admin_row.role = "ADMIN"
            admin_row.last_login_at = now
        db.commit()
        db.refresh(admin_row)
        token, _jti, _exp = create_access_token(
            subject=email, role="ADMIN", customer_id=admin_row.id
        )
        return {
            "access_token": token,
            "token_type": "bearer",
            "user": _serialize_user(admin_row),
        }

    customer = (
        db.query(models.Customer)
        .filter(func.lower(models.Customer.email) == email)
        .first()
    )
    if (
        not customer
        or not customer.password_hash
        or not verify_password(password, customer.password_hash)
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )
    if not customer.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This account has been deactivated.",
        )

    customer.last_login_at = now
    db.commit()
    db.refresh(customer)

    token, _jti, _exp = create_access_token(
        subject=customer.email or str(customer.id),
        role=customer.role or "CUSTOMER",
        customer_id=customer.id,
    )
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": _serialize_user(customer),
    }


@app.post(
    "/api/auth/login",
    dependencies=[Depends(enforce_rate_limit("auth_login", max_requests=20, window_seconds=60))],
)
def login(payload: CustomerLogin, db: Session = Depends(get_db)):
    return _authenticate_user(db, str(payload.email), payload.password)


@app.post(
    "/api/auth/token",
    dependencies=[Depends(enforce_rate_limit("auth_login", max_requests=20, window_seconds=60))],
)
def login_for_swagger_oauth2(
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
):
    """OAuth2 password flow endpoint for Swagger UI Authorize modal."""
    return _authenticate_user(db, form_data.username, form_data.password)


@app.post("/api/auth/logout")
def logout(
    user: dict[str, Any] = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    if user and user.get("jti"):
        exp_ts = int(user.get("exp", 0))
        exp_dt = (
            datetime.fromtimestamp(exp_ts, tz=timezone.utc).replace(tzinfo=None)
            if exp_ts
            else datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=1)
        )
        revoke_token(db, str(user["jti"]), exp_dt)
    return {"message": "Logged out successfully."}


@app.get("/api/auth/admin/status")
def admin_setup_status(db: Session = Depends(get_db)):
    has_db_admin = (
        db.query(models.Customer.id)
        .filter(models.Customer.role == "ADMIN", models.Customer.password_hash.is_not(None))
        .first()
        is not None
    )
    has_env_admin = bool(settings.admin_email.strip() and settings.admin_password.strip())
    return {"admin_configured": has_db_admin or has_env_admin}


@app.post("/api/auth/admin/setup", status_code=201)
def admin_initial_setup(payload: AdminSetupRequest, db: Session = Depends(get_db)):
    has_db_admin = (
        db.query(models.Customer.id)
        .filter(models.Customer.role == "ADMIN", models.Customer.password_hash.is_not(None))
        .first()
        is not None
    )
    has_env_admin = bool(settings.admin_email.strip() and settings.admin_password.strip())
    if has_db_admin or has_env_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="An administrator account is already configured. Please sign in.",
        )

    validate_password_strength(payload.password)
    email = str(payload.email).strip().lower()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    existing = (
        db.query(models.Customer)
        .filter(func.lower(models.Customer.email) == email)
        .first()
    )
    pw_hash = hash_password(payload.password)
    if existing:
        existing.name = payload.name.strip()
        existing.password_hash = pw_hash
        existing.role = "ADMIN"
        existing.is_active = True
        existing.last_login_at = now
        existing.updated_at = now
        admin_user = existing
    else:
        admin_user = models.Customer(
            name=payload.name.strip(),
            email=email,
            password_hash=pw_hash,
            role="ADMIN",
            is_active=True,
            last_login_at=now,
            updated_at=now,
        )
        db.add(admin_user)
    db.commit()
    db.refresh(admin_user)

    token, _jti, _exp = create_access_token(
        subject=email, role="ADMIN", customer_id=admin_user.id
    )
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": _serialize_user(admin_user),
    }


# --------------------------------------------------
# AUTHENTICATED CUSTOMER PROFILE & ORDERS
# --------------------------------------------------


@app.get("/api/customer/profile")
def get_customer_profile(
    current_user: models.Customer = Depends(require_authenticated_user),
    db: Session = Depends(get_db),
):
    order_count = (
        db.query(func.count(models.Order.id))
        .filter(
            or_(
                models.Order.customer_id == current_user.id,
                func.lower(models.Order.customer_email) == (current_user.email or "").lower(),
            )
        )
        .scalar()
        or 0
    )
    total_spent = (
        db.query(func.coalesce(func.sum(models.Order.amount), 0))
        .filter(
            models.Order.status != "CANCELLED",
            or_(
                models.Order.customer_id == current_user.id,
                func.lower(models.Order.customer_email) == (current_user.email or "").lower(),
            ),
        )
        .scalar()
        or 0
    )
    return {
        **_serialize_user(current_user),
        "total_orders": int(order_count),
        "total_spent": float(total_spent),
    }


@app.put("/api/customer/profile")
def update_customer_profile(
    payload: ProfileUpdate,
    current_user: models.Customer = Depends(require_authenticated_user),
    db: Session = Depends(get_db),
):
    raw_phone = payload.phone.strip() if payload.phone else None
    normalized_phone = normalize_indian_phone(raw_phone) if raw_phone else None
    if raw_phone and (payload.sms_consent or payload.whatsapp_consent) and not normalized_phone:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Please enter a valid 10-digit Indian mobile number or +91 format for SMS/WhatsApp notifications.",
        )
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    current_user.name = payload.name.strip()
    current_user.phone = normalized_phone or raw_phone
    if (
        bool(current_user.sms_consent) != bool(payload.sms_consent)
        or bool(current_user.whatsapp_consent) != bool(payload.whatsapp_consent)
        or current_user.consent_updated_at is None
    ):
        current_user.consent_updated_at = now
    current_user.sms_consent = bool(payload.sms_consent)
    current_user.whatsapp_consent = bool(payload.whatsapp_consent)
    current_user.updated_at = now
    db.commit()
    db.refresh(current_user)
    return _serialize_user(current_user)


@app.get("/api/customer/orders")
def list_customer_orders(
    current_user: models.Customer = Depends(require_authenticated_user),
    db: Session = Depends(get_db),
):
    user_email = (current_user.email or "").lower()
    rows = (
        db.query(models.Order)
        .filter(
            or_(
                models.Order.customer_id == current_user.id,
                func.lower(models.Order.customer_email) == user_email,
            )
        )
        .order_by(desc(models.Order.order_time))
        .all()
    )
    return [_serialize_order(o, include_timeline=get_order_timeline(db, o.order_id)) for o in rows]


@app.get("/api/customer/orders/{order_id}")
def get_customer_order_detail(
    order_id: str,
    current_user: models.Customer = Depends(require_authenticated_user),
    db: Session = Depends(get_db),
):
    order = (
        db.query(models.Order)
        .filter(models.Order.order_id == order_id.strip().upper())
        .first()
    )
    if not order:
        raise HTTPException(status_code=404, detail="Order not found.")

    user_email = (current_user.email or "").lower()
    owns_order = (
        order.customer_id == current_user.id
        or (order.customer_email and order.customer_email.lower() == user_email)
    )
    if not owns_order and current_user.role != "ADMIN":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to view this order.",
        )
    return _serialize_order(order, include_timeline=get_order_timeline(db, order.order_id))


# --------------------------------------------------
# CREATE ORDER (PRESERVES GUEST + AUTHENTICATED CHECKOUT)
# --------------------------------------------------


@app.post("/api/orders", status_code=201)
def create_order(
    payload: OrderCreate,
    background_tasks: BackgroundTasks,
    user: dict[str, Any] | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    product = (
        db.query(models.Product)
        .filter_by(sku=payload.product_sku.strip(), active=True)
        .first()
    )
    if not product:
        raise HTTPException(404, "Product not found")
    if product.stock < payload.quantity:
        raise HTTPException(409, "Insufficient stock")

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    order_id = "OF-" + uuid.uuid4().hex[:12].upper()
    amount = Decimal(str(product.price)) * payload.quantity

    customer_name = payload.customer_name.strip()
    customer_email = (
        str(payload.customer_email).strip().lower()
        if payload.customer_email
        else None
    )

    customer = None
    if user and user.get("cid"):
        customer = db.query(models.Customer).filter(models.Customer.id == user["cid"]).first()
        if customer and not customer_email and customer.email:
            customer_email = customer.email.lower()

    if not customer and customer_email:
        customer = (
            db.query(models.Customer)
            .filter(func.lower(models.Customer.email) == customer_email)
            .first()
        )

    if not customer:
        raw_phone = payload.customer_phone.strip() if payload.customer_phone else None
        norm_phone = normalize_indian_phone(raw_phone) if raw_phone else None
        customer = models.Customer(
            name=customer_name,
            email=customer_email,
            phone=norm_phone or raw_phone,
            sms_consent=bool(payload.sms_consent),
            whatsapp_consent=bool(payload.whatsapp_consent),
            consent_updated_at=now if (payload.sms_consent or payload.whatsapp_consent) else None,
            role="CUSTOMER",
        )
        db.add(customer)
        db.flush()
    else:
        if not customer.password_hash:
            customer.name = customer_name

    raw_order_phone = (
        payload.customer_phone.strip()
        if payload.customer_phone
        else (customer.phone if customer else None)
    )
    normalized_order_phone = normalize_indian_phone(raw_order_phone) if raw_order_phone else None
    effective_phone = normalized_order_phone or raw_order_phone
    if customer and effective_phone and not customer.phone:
        customer.phone = effective_phone

    effective_sms_consent = (
        bool(payload.sms_consent)
        if payload.sms_consent is not None
        else bool(customer.sms_consent if customer else False)
    )
    effective_whatsapp_consent = (
        bool(payload.whatsapp_consent)
        if payload.whatsapp_consent is not None
        else bool(customer.whatsapp_consent if customer else False)
    )
    if effective_sms_consent and raw_order_phone and not normalized_order_phone:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Please provide a valid 10-digit Indian mobile number (+91) for SMS notifications.",
        )
    if effective_whatsapp_consent and raw_order_phone and not normalized_order_phone:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Please provide a valid 10-digit Indian mobile number (+91) for WhatsApp notifications.",
        )

    order = models.Order(
        order_id=order_id,
        customer_id=customer.id if customer else None,
        customer_name=customer_name,
        customer_email=customer_email,
        customer_phone=effective_phone,
        sms_consent=effective_sms_consent,
        whatsapp_consent=effective_whatsapp_consent,
        product_sku=product.sku,
        product_name=product.name,
        quantity=payload.quantity,
        unit_price=product.price,
        amount=amount,
        status="PLACED",
        order_time=now,
        updated_at=now,
        notes=payload.notes.strip() if payload.notes else None,
    )
    product.stock -= payload.quantity
    db.add(order)
    db.add(
        models.OrderStatusHistory(
            order_id=order_id,
            from_status=None,
            to_status="PLACED",
            changed_by=customer_email or "guest-checkout",
            note="Order placed successfully",
            created_at=now,
        )
    )

    try:
        db.commit()
        db.refresh(order)
    except Exception:
        db.rollback()
        logger.exception("Database error saving order %s", order_id)
        raise HTTPException(
            status_code=500,
            detail="Could not save order to database",
        )

    event = {
        "event_version": 1,
        "event_type": "order.placed",
        "order_id": order.order_id,
        "customer_name": order.customer_name,
        "customer_email": order.customer_email,
        "product_sku": order.product_sku,
        "product_name": order.product_name,
        "quantity": order.quantity,
        "unit_price": float(order.unit_price),
        "amount": float(order.amount),
        "status": order.status,
        "order_time": order.order_time.isoformat(),
    }

    kafka_info = None
    try:
        kafka_info = publish_order(event)
    except Exception:
        logger.exception("Order %s saved in MySQL but Kafka publish failed", order.order_id)

    if kafka_info:
        order.kafka_partition = kafka_info["partition"]
        order.kafka_offset = kafka_info["offset"]
        db.commit()

    outbox_entry = None
    if customer_email:
        outbox_entry = enqueue_order_confirmation_email(db, event)

    messaging_statuses = enqueue_order_notifications(
        db,
        event,
        customer_phone=order.customer_phone,
        sms_consent=bool(order.sms_consent),
        whatsapp_consent=bool(order.whatsapp_consent),
        customer_id=customer.id if customer else None,
    )

    return {
        "message": "Order placed successfully",
        "order": event,
        "kafka": kafka_info,
        "event_published": kafka_info is not None,
        "email_notification": (
            "queued"
            if (outbox_entry is not None and settings.smtp_configured)
            else "not_configured_or_no_email"
        ),
        "messaging_notifications": messaging_statuses,
    }


# --------------------------------------------------
# CUSTOMER ORDER LOOKUP (/api/my-orders) WITH OTP & RATE LIMIT
# --------------------------------------------------


@app.get("/api/my-orders/mode")
def my_orders_security_mode():
    if settings.smtp_configured:
        return {
            "otp_active": True,
            "security_mode": "email_otp_verified",
            "message": "Email OTP verification is active for guest order lookup.",
        }
    return {
        "otp_active": False,
        "security_mode": "development_only_no_smtp",
        "message": "Development-only lookup mode: SMTP is not configured, so email OTP verification is inactive.",
    }


@app.post(
    "/api/my-orders/request-otp",
    dependencies=[Depends(enforce_rate_limit("my_orders_otp", max_requests=10, window_seconds=60))],
)
def request_order_otp(payload: OtpRequestPayload, db: Session = Depends(get_db)):
    if not settings.smtp_configured:
        return {
            "otp_sent": False,
            "otp_active": False,
            "security_mode": "development_only_no_smtp",
            "message": "SMTP is not configured. OTP verification is inactive; use development-only lookup mode.",
        }

    oid = payload.order_id.strip().upper()
    email = str(payload.email).strip().lower()
    order = (
        db.query(models.Order)
        .filter(
            models.Order.order_id == oid,
            func.lower(models.Order.customer_email) == email,
        )
        .first()
    )
    if not order:
        raise HTTPException(
            status_code=404,
            detail="No matching order found. Check your email and order ID.",
        )

    code = f"{secrets.randbelow(1_000_000):06d}"
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    expires_at = now + timedelta(minutes=settings.otp_expire_minutes)

    db.add(
        models.OrderOtpCode(
            order_id=oid,
            email=email,
            code_hash=hash_otp(code, oid, email),
            expires_at=expires_at,
            attempts=0,
            used=False,
            created_at=now,
        )
    )
    db.commit()

    email_res = send_otp_email(email, oid, code, settings.otp_expire_minutes, db=db)
    if not email_res.get("sent"):
        raise HTTPException(
            status_code=503,
            detail=f"Could not deliver OTP email: {email_res.get('message')}",
        )
    return {
        "otp_sent": True,
        "otp_active": True,
        "expires_in_minutes": settings.otp_expire_minutes,
        "message": f"A 6-digit verification code was sent to {email}.",
    }


@app.post(
    "/api/my-orders/verify-otp",
    dependencies=[Depends(enforce_rate_limit("my_orders_verify", max_requests=15, window_seconds=60))],
)
def verify_order_otp(payload: OtpVerifyPayload, db: Session = Depends(get_db)):
    oid = payload.order_id.strip().upper()
    email = str(payload.email).strip().lower()
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    otp_row = (
        db.query(models.OrderOtpCode)
        .filter(
            models.OrderOtpCode.order_id == oid,
            models.OrderOtpCode.email == email,
            models.OrderOtpCode.used.is_(False),
        )
        .order_by(desc(models.OrderOtpCode.created_at))
        .first()
    )
    if not otp_row or otp_row.expires_at < now:
        raise HTTPException(
            status_code=401,
            detail="Verification code is invalid or expired. Request a new code.",
        )
    if otp_row.attempts >= 5:
        raise HTTPException(
            status_code=429,
            detail="Too many invalid OTP attempts. Request a new code.",
        )

    expected_hash = hash_otp(payload.otp_code, oid, email)
    if not secrets.compare_digest(otp_row.code_hash, expected_hash):
        otp_row.attempts += 1
        db.commit()
        raise HTTPException(status_code=401, detail="Incorrect OTP code.")

    otp_row.used = True
    db.commit()

    otp_token, _jti, _exp = create_access_token(
        subject=email,
        role="OTP_LOOKUP",
        customer_id=None,
        expires_minutes=15,
        extra_claims={"order_id": oid},
    )
    return {"verified": True, "otp_token": otp_token}


@app.get(
    "/api/my-orders/{order_id}",
    dependencies=[Depends(enforce_rate_limit("my_orders_lookup", max_requests=25, window_seconds=60))],
)
def lookup_my_order(
    order_id: str,
    email: str = Query(..., min_length=5, max_length=190),
    otp_token: str | None = Query(default=None),
    user: dict[str, Any] | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    customer_email = email.strip().lower()
    if "@" not in customer_email or "." not in customer_email.split("@")[-1]:
        raise HTTPException(status_code=422, detail="Please enter a valid email address.")

    clean_order_id = order_id.strip().upper()
    if len(clean_order_id) < 4:
        raise HTTPException(status_code=422, detail="Invalid order ID format.")

    # When SMTP is configured, require either verified OTP token or matching signed-in user
    if settings.smtp_configured:
        signed_in_matches = bool(
            user and str(user.get("sub", "")).lower() == customer_email
        )
        otp_matches = False
        if otp_token:
            claims = decode_access_token(otp_token)
            otp_matches = (
                claims.get("role") == "OTP_LOOKUP"
                and str(claims.get("sub", "")).lower() == customer_email
                and str(claims.get("order_id", "")).upper() == clean_order_id
            )
        if not signed_in_matches and not otp_matches:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="OTP verification required. Request a code via /api/my-orders/request-otp.",
            )

    order = (
        db.query(models.Order)
        .filter(
            models.Order.order_id == clean_order_id,
            func.lower(models.Order.customer_email) == customer_email,
        )
        .first()
    )
    if not order:
        raise HTTPException(
            status_code=404,
            detail="No matching order found. Check your email and order ID.",
        )

    timeline = get_order_timeline(db, order.order_id)
    return {
        "order_id": order.order_id,
        "customer_name": order.customer_name,
        "customer_email": order.customer_email,
        "product_sku": order.product_sku,
        "product_name": order.product_name,
        "quantity": int(order.quantity),
        "unit_price": float(order.unit_price),
        "amount": float(order.amount),
        "status": order.status,
        "order_time": order.order_time.isoformat(),
        "timeline": timeline,
        "otp_active": settings.smtp_configured,
        "security_mode": (
            "email_otp_verified"
            if settings.smtp_configured
            else "development_only_no_smtp"
        ),
        "security_notice": (
            "Verified via email OTP."
            if settings.smtp_configured
            else "Development-only lookup mode: SMTP is not configured, so OTP verification is inactive."
        ),
    }


# --------------------------------------------------
# ADMIN ORDERS, TRACKING, ANALYTICS & INTEGRATIONS
# --------------------------------------------------


@app.get("/api/orders")
def list_orders(
    limit: int = Query(100, ge=1, le=500),
    _admin: dict[str, Any] = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(models.Order)
        .order_by(desc(models.Order.order_time))
        .limit(limit)
        .all()
    )
    return [
        {
            "order_id": o.order_id,
            "customer_name": o.customer_name,
            "customer_email": o.customer_email,
            "product_name": o.product_name,
            "quantity": o.quantity,
            "amount": float(o.amount),
            "status": o.status,
            "order_time": o.order_time.isoformat(),
            "partition": o.kafka_partition,
            "offset": o.kafka_offset,
        }
        for o in rows
    ]


@app.get("/api/analytics")
def analytics(
    _admin: dict[str, Any] = Depends(require_admin),
    db: Session = Depends(get_db),
):
    total = db.query(func.count(models.Order.id)).scalar() or 0
    revenue = (
        db.query(func.coalesce(func.sum(models.Order.amount), 0))
        .filter(models.Order.status != "CANCELLED")
        .scalar()
        or 0
    )
    customers = (
        db.query(func.count(func.distinct(models.Order.customer_email)))
        .filter(models.Order.customer_email.is_not(None))
        .scalar()
        or 0
    )
    grouped = (
        db.query(
            models.Order.product_name,
            func.sum(models.Order.quantity),
            func.sum(models.Order.amount),
        )
        .filter(models.Order.status != "CANCELLED")
        .group_by(models.Order.product_name)
        .all()
    )
    recent = (
        db.query(models.Order)
        .order_by(desc(models.Order.order_time))
        .limit(5)
        .all()
    )
    return {
        "total_orders": total,
        "total_revenue": float(revenue),
        "unique_customers": customers,
        "products": [
            {
                "product": name,
                "units": int(quantity or 0),
                "revenue": float(product_revenue or 0),
            }
            for name, quantity, product_revenue in grouped
        ],
        "recent_orders": [
            {
                "order_id": o.order_id,
                "customer": o.customer_name,
                "amount": float(o.amount),
                "status": o.status,
            }
            for o in recent
        ],
    }


@app.get("/api/admin/orders")
def admin_list_orders(
    search: str = Query(default="", max_length=120),
    status_filter: str = Query(default="", alias="status", max_length=30),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=15, ge=1, le=100),
    _admin: dict[str, Any] = Depends(require_admin),
    db: Session = Depends(get_db),
):
    query = db.query(models.Order)
    if search.strip():
        like = f"%{search.strip()}%"
        query = query.filter(
            or_(
                models.Order.order_id.ilike(like),
                models.Order.customer_name.ilike(like),
                models.Order.customer_email.ilike(like),
                models.Order.product_name.ilike(like),
            )
        )
    if status_filter.strip():
        query = query.filter(models.Order.status == status_filter.strip().upper())

    if date_from:
        try:
            dt_from = datetime.fromisoformat(date_from)
            query = query.filter(models.Order.order_time >= dt_from)
        except ValueError as exc:
            raise HTTPException(422, "Invalid date_from format; use ISO YYYY-MM-DD.") from exc

    if date_to:
        try:
            dt_to = datetime.fromisoformat(date_to)
            if len(date_to) == 10:
                dt_to = dt_to + timedelta(days=1)
            query = query.filter(models.Order.order_time < dt_to)
        except ValueError as exc:
            raise HTTPException(422, "Invalid date_to format; use ISO YYYY-MM-DD.") from exc

    total = query.count()
    rows = (
        query.order_by(desc(models.Order.order_time))
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    total_pages = max(1, (total + page_size - 1) // page_size)
    return {
        "items": [_serialize_order(o) for o in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "allowed_statuses": list(ALLOWED_STATUSES),
    }


@app.get("/api/admin/orders/{order_id}")
def admin_order_detail(
    order_id: str,
    _admin: dict[str, Any] = Depends(require_admin),
    db: Session = Depends(get_db),
):
    order = (
        db.query(models.Order)
        .filter(models.Order.order_id == order_id.strip().upper())
        .first()
    )
    if not order:
        raise HTTPException(404, "Order not found")
    return _serialize_order(order, include_timeline=get_order_timeline(db, order.order_id))


@app.patch("/api/admin/orders/{order_id}/status")
def admin_update_order_status(
    order_id: str,
    payload: OrderStatusUpdate,
    background_tasks: BackgroundTasks,
    admin: dict[str, Any] = Depends(require_admin),
    db: Session = Depends(get_db),
):
    order = (
        db.query(models.Order)
        .filter(models.Order.order_id == order_id.strip().upper())
        .first()
    )
    if not order:
        raise HTTPException(404, "Order not found")

    prev_status = order.status
    actor = str(admin.get("sub") or "admin")
    updated_order, history = transition_order_status(
        db, order, payload.status, changed_by=actor, note=payload.note
    )

    publish_status_event(
        {
            "event_version": 1,
            "event_type": "order.status_updated",
            "order_id": updated_order.order_id,
            "from_status": prev_status,
            "to_status": updated_order.status,
            "changed_by": actor,
            "note": payload.note,
            "timestamp": history.created_at.isoformat(),
        }
    )

    outbox_entry = None
    if updated_order.customer_email:
        outbox_entry = enqueue_order_status_update_email(
            db,
            updated_order,
            prev_status,
            updated_order.status,
            payload.note,
            history_id=history.id,
        )

    return {
        "message": f"Order {updated_order.order_id} updated to {updated_order.status}.",
        "order": _serialize_order(
            updated_order, include_timeline=get_order_timeline(db, updated_order.order_id)
        ),
        "email_notification": (
            "queued"
            if (outbox_entry is not None and settings.smtp_configured)
            else "not_configured_or_no_email"
        ),
    }


@app.get("/api/admin/analytics")
def admin_detailed_analytics(
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    _admin: dict[str, Any] = Depends(require_admin),
    db: Session = Depends(get_db),
):
    order_query = db.query(models.Order)
    if date_from:
        try:
            order_query = order_query.filter(
                models.Order.order_time >= datetime.fromisoformat(date_from)
            )
        except ValueError as exc:
            raise HTTPException(422, "Invalid date_from format.") from exc
    if date_to:
        try:
            dt_to = datetime.fromisoformat(date_to)
            if len(date_to) == 10:
                dt_to = dt_to + timedelta(days=1)
            order_query = order_query.filter(models.Order.order_time < dt_to)
        except ValueError as exc:
            raise HTTPException(422, "Invalid date_to format.") from exc

    orders = order_query.order_by(desc(models.Order.order_time)).all()
    total_orders = len(orders)
    total_revenue = sum(float(o.amount) for o in orders if o.status != "CANCELLED")
    total_customers = (
        db.query(func.count(models.Customer.id))
        .filter(models.Customer.role != "ADMIN")
        .scalar()
        or 0
    )
    products_list = db.query(models.Product).filter(models.Product.active.is_(True)).all()

    status_counts: dict[str, int] = {s: 0 for s in ALLOWED_STATUSES}
    product_map: dict[str, dict[str, Any]] = {}
    daily_map: dict[str, dict[str, Any]] = {}

    for o in orders:
        st = (o.status or "PLACED").upper()
        status_counts[st] = status_counts.get(st, 0) + 1

        if st != "CANCELLED":
            p_entry = product_map.setdefault(
                o.product_name, {"product": o.product_name, "units": 0, "revenue": 0.0}
            )
            p_entry["units"] += int(o.quantity)
            p_entry["revenue"] += float(o.amount)

        day_key = o.order_time.strftime("%Y-%m-%d") if o.order_time else "unknown"
        d_entry = daily_map.setdefault(
            day_key, {"date": day_key, "orders": 0, "revenue": 0.0}
        )
        d_entry["orders"] += 1
        if st != "CANCELLED":
            d_entry["revenue"] += float(o.amount)

    inventory = [
        {
            "sku": p.sku,
            "name": p.name,
            "category": p.category,
            "price": float(p.price),
            "stock": p.stock,
            "low_stock": p.stock <= settings.low_stock_threshold,
        }
        for p in products_list
    ]
    low_stock_alerts = [item for item in inventory if item["low_stock"]]

    return {
        "total_orders": total_orders,
        "total_revenue": total_revenue,
        "total_customers": int(total_customers),
        "total_products": len(products_list),
        "low_stock_threshold": settings.low_stock_threshold,
        "products": sorted(product_map.values(), key=lambda x: x["revenue"], reverse=True),
        "status_distribution": [
            {"status": st, "count": cnt} for st, cnt in status_counts.items()
        ],
        "sales_trends": sorted(daily_map.values(), key=lambda x: x["date"]),
        "inventory": inventory,
        "low_stock_alerts": low_stock_alerts,
        "recent_orders": [_serialize_order(o) for o in orders[:5]],
    }


@app.get("/api/admin/customers")
def admin_list_customers(
    _admin: dict[str, Any] = Depends(require_admin),
    db: Session = Depends(get_db),
):
    customers = (
        db.query(models.Customer)
        .filter(models.Customer.role != "ADMIN")
        .order_by(desc(models.Customer.created_at))
        .all()
    )
    orders = db.query(models.Order).all()

    result = []
    for c in customers:
        cust_orders = [
            o
            for o in orders
            if o.customer_id == c.id
            or (c.email and o.customer_email and o.customer_email.lower() == c.email.lower())
        ]
        result.append(
            {
                "id": c.id,
                "name": c.name,
                "email": c.email,
                "phone": c.phone,
                "registered": bool(c.password_hash),
                "total_orders": len(cust_orders),
                "total_spending": sum(
                    float(o.amount) for o in cust_orders if o.status != "CANCELLED"
                ),
                "created_at": c.created_at.isoformat() if c.created_at else None,
            }
        )
    return result


@app.patch("/api/admin/products/{sku}/stock")
def admin_update_stock(
    sku: str,
    payload: ProductStockUpdate,
    _admin: dict[str, Any] = Depends(require_admin),
    db: Session = Depends(get_db),
):
    product = (
        db.query(models.Product)
        .filter(models.Product.sku == sku.strip())
        .first()
    )
    if not product:
        raise HTTPException(404, "Product not found")
    product.stock = payload.stock
    db.commit()
    db.refresh(product)
    return {
        "sku": product.sku,
        "name": product.name,
        "stock": product.stock,
        "low_stock": product.stock <= settings.low_stock_threshold,
    }


@app.get("/api/admin/reports/excel")
def download_excel_report(
    _admin: dict[str, Any] = Depends(require_admin),
    db: Session = Depends(get_db),
):
    report_path = generate_excel_report(db)
    filename = safe_report_filename("OrderFlow_Reports")
    return FileResponse(
        path=str(report_path),
        filename=filename,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.get("/api/admin/integrations/status")
def admin_integrations_status(
    _admin: dict[str, Any] = Depends(require_admin),
    db: Session = Depends(get_db),
):
    recent_logs = (
        db.query(models.IntegrationLog)
        .order_by(desc(models.IntegrationLog.created_at))
        .limit(20)
        .all()
    )
    return {
        "smtp": get_smtp_status(),
        "msg91": get_msg91_status(),
        "whatsapp": get_whatsapp_status(),
        "google_sheets": get_google_sheets_status(),
        "kafka": {
            "enabled": settings.kafka_enabled,
            "topic": settings.kafka_topic_orders,
            "consumer_group": settings.kafka_consumer_group,
        },
        "logs": [
            {
                "id": log.id,
                "integration": log.integration,
                "reference_id": log.reference_id,
                "status": log.status,
                "message": log.message,
                "created_at": log.created_at.isoformat() if log.created_at else None,
            }
            for log in recent_logs
        ],
    }


@app.post("/api/admin/integrations/google-sheets/sync")
def admin_trigger_sheets_sync(
    _admin: dict[str, Any] = Depends(require_admin),
    db: Session = Depends(get_db),
):
    return sync_all_to_google_sheets(db)


@app.post("/api/admin/integrations/smtp/test")
def admin_test_smtp(
    admin: dict[str, Any] = Depends(require_admin),
    db: Session = Depends(get_db),
):
    smtp_info = get_smtp_status()
    if not smtp_info["configured"]:
        return smtp_info

    recipient = settings.admin_email.strip() or str(admin.get("sub") or "").strip()
    if "@" not in recipient:
        raise HTTPException(
            status_code=400,
            detail="Set ADMIN_EMAIL in .env or sign in with a valid admin email to test SMTP.",
        )

    return send_email(
        recipient,
        "OrderFlow Enterprise SMTP Integration Test",
        "SMTP integration test succeeded for OrderFlow Enterprise.",
        "<p><strong>SMTP integration test succeeded</strong> for OrderFlow Enterprise.</p>",
        reference_id="smtp-test",
        db=db,
    )


@app.post("/api/admin/kafka/replay-unpublished")
def admin_replay_unpublished_orders(
    _admin: dict[str, Any] = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if not settings.kafka_enabled:
        return {"replayed": 0, "message": "KAFKA_ENABLED is false."}

    pending = (
        db.query(models.Order)
        .filter(models.Order.kafka_partition.is_(None))
        .order_by(models.Order.order_time.asc())
        .all()
    )
    replayed_ids: list[str] = []
    failed_ids: list[str] = []
    for order in pending:
        event = {
            "event_version": 1,
            "event_type": "order.placed",
            "order_id": order.order_id,
            "customer_name": order.customer_name,
            "customer_email": order.customer_email,
            "product_sku": order.product_sku,
            "product_name": order.product_name,
            "quantity": int(order.quantity),
            "unit_price": float(order.unit_price),
            "amount": float(order.amount),
            "status": order.status,
            "order_time": order.order_time.isoformat(),
        }
        try:
            kafka_info = publish_order(event)
            if kafka_info:
                order.kafka_partition = kafka_info["partition"]
                order.kafka_offset = kafka_info["offset"]
                db.commit()
                replayed_ids.append(order.order_id)
        except Exception:
            db.rollback()
            failed_ids.append(order.order_id)

    return {
        "replayed": len(replayed_ids),
        "replayed_order_ids": replayed_ids,
        "failed_order_ids": failed_ids,
    }


@app.get("/api/admin/emails/outbox")
def admin_list_email_outbox(
    order_id: str | None = Query(default=None, max_length=40),
    email_status: str | None = Query(default=None, alias="status", max_length=30),
    limit: int = Query(default=50, ge=1, le=200),
    _admin: dict[str, Any] = Depends(require_admin),
    db: Session = Depends(get_db),
):
    query = db.query(models.EmailOutbox)
    if order_id and order_id.strip():
        query = query.filter(models.EmailOutbox.order_id == order_id.strip().upper())
    if email_status and email_status.strip():
        query = query.filter(models.EmailOutbox.status == email_status.strip().upper())

    rows = query.order_by(desc(models.EmailOutbox.id)).limit(limit).all()
    return [
        {
            "id": r.id,
            "idempotency_key": r.idempotency_key,
            "email_type": r.email_type,
            "order_id": r.order_id,
            "recipient_email": r.recipient_email,
            "subject": r.subject,
            "status": r.status,
            "attempts": r.attempts,
            "max_attempts": r.max_attempts,
            "last_stage": r.last_stage,
            "last_error": r.last_error,
            "next_retry_at": r.next_retry_at.isoformat() if r.next_retry_at else None,
            "sent_at": r.sent_at.isoformat() if r.sent_at else None,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


@app.post("/api/admin/orders/{order_id}/resend-emails")
def admin_resend_order_emails(
    order_id: str,
    include_customer: bool = Query(default=True),
    include_admin: bool = Query(default=True),
    _admin: dict[str, Any] = Depends(require_admin),
    db: Session = Depends(get_db),
):
    clean_id = order_id.strip().upper()
    order = db.query(models.Order).filter(models.Order.order_id == clean_id).first()
    if not order:
        raise HTTPException(404, "Order not found")

    if not settings.smtp_configured:
        return get_smtp_status()

    event = {
        "order_id": order.order_id,
        "customer_name": order.customer_name,
        "customer_email": order.customer_email,
        "product_sku": order.product_sku,
        "product_name": order.product_name,
        "quantity": int(order.quantity),
        "unit_price": float(order.unit_price),
        "amount": float(order.amount),
        "status": order.status,
    }
    results: dict[str, Any] = {}

    if include_customer:
        if order.customer_email:
            c_row = enqueue_order_confirmation_email(db, event, allow_requeue_failed=True)
            results["customer_confirmation"] = c_row.status if c_row else "SKIPPED"
        else:
            results["customer_confirmation"] = "SKIPPED_NO_EMAIL"

    if include_admin:
        a_row = enqueue_admin_order_alert(db, event, allow_requeue_failed=True)
        results["admin_alert"] = a_row.status if a_row else "SKIPPED_NO_ADMIN_EMAIL"

    return {
        "order_id": order.order_id,
        "notifications": results,
    }


@app.post("/api/admin/integrations/msg91/test")
def admin_test_msg91(
    payload: ProviderTestPayload,
    _admin: dict[str, Any] = Depends(require_admin),
    db: Session = Depends(get_db),
):
    result = test_msg91_connection(payload.phone)
    db.add(
        models.IntegrationLog(
            integration="MSG91",
            reference_id="msg91-test",
            status=result["status"],
            message=f"{result['message']} ({result.get('phone_masked') or ''})",
            created_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )
    )
    db.commit()
    return result


@app.post("/api/admin/integrations/whatsapp/test")
def admin_test_whatsapp(
    payload: ProviderTestPayload,
    _admin: dict[str, Any] = Depends(require_admin),
    db: Session = Depends(get_db),
):
    result = test_whatsapp_connection(payload.phone)
    db.add(
        models.IntegrationLog(
            integration="WHATSAPP",
            reference_id="whatsapp-test",
            status=result["status"],
            message=f"{result['message']} ({result.get('phone_masked') or ''})",
            created_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )
    )
    db.commit()
    return result


@app.get("/api/admin/notifications")
def admin_list_notifications(
    order_id: str | None = Query(default=None, max_length=40),
    channel: str | None = Query(default=None, max_length=20),
    status_filter: str | None = Query(default=None, alias="status", max_length=30),
    limit: int = Query(default=50, ge=1, le=200),
    _admin: dict[str, Any] = Depends(require_admin),
    db: Session = Depends(get_db),
):
    query = db.query(models.Order)
    if order_id and order_id.strip():
        query = query.filter(models.Order.order_id == order_id.strip().upper())

    orders = query.order_by(desc(models.Order.order_time)).limit(limit).all()
    if not orders:
        return []

    order_ids = [o.order_id for o in orders]
    msg_rows = (
        db.query(models.MessageNotification)
        .filter(models.MessageNotification.order_id.in_(order_ids))
        .all()
    )
    email_rows = (
        db.query(models.EmailOutbox)
        .filter(
            models.EmailOutbox.order_id.in_(order_ids),
            models.EmailOutbox.email_type == "ORDER_CONFIRMATION",
        )
        .all()
    )

    msg_by_key = {(m.order_id, m.channel): m for m in msg_rows}
    email_by_order = {e.order_id: e for e in email_rows}

    channel_upper = channel.strip().upper() if channel and channel.strip() else None
    status_upper = status_filter.strip().upper() if status_filter and status_filter.strip() else None

    items: list[dict[str, Any]] = []
    for o in orders:
        sms = msg_by_key.get((o.order_id, "SMS"))
        wa = msg_by_key.get((o.order_id, "WHATSAPP"))
        em = email_by_order.get(o.order_id)

        raw_mobile = o.customer_phone or (sms.recipient_phone if sms else None) or (wa.recipient_phone if wa else None)
        mobile_masked = mask_phone(raw_mobile) if raw_mobile and raw_mobile not in ("NOT_PROVIDED", "MISSING") else "-"

        sms_status = sms.status if sms else ("CONSENTED_NOT_QUEUED" if o.sms_consent else "SKIPPED_NO_CONSENT")
        wa_status = wa.status if wa else ("CONSENTED_NOT_QUEUED" if o.whatsapp_consent else "SKIPPED_NO_CONSENT")
        email_status = em.status if em else ("NOT_QUEUED" if o.customer_email else "SKIPPED_NO_EMAIL")

        if channel_upper == "SMS" and sms_status in ("SKIPPED_NO_CONSENT", "CONSENTED_NOT_QUEUED") and not sms:
            continue
        if channel_upper == "WHATSAPP" and wa_status in ("SKIPPED_NO_CONSENT", "CONSENTED_NOT_QUEUED") and not wa:
            continue
        if status_upper and status_upper not in (sms_status, wa_status, email_status):
            continue

        attempts = max(
            sms.attempts if sms else 0,
            wa.attempts if wa else 0,
            em.attempts if em else 0,
        )
        errors = [
            f"SMS: {sms.last_error}" if sms and sms.last_error else None,
            f"WhatsApp: {wa.last_error}" if wa and wa.last_error else None,
            f"Email: {em.last_error}" if em and em.last_error else None,
        ]
        last_error = " | ".join([e for e in errors if e]) or None

        items.append(
            {
                "order_id": o.order_id,
                "customer_name": o.customer_name,
                "mobile_masked": mobile_masked,
                "sms_consent": bool(o.sms_consent),
                "whatsapp_consent": bool(o.whatsapp_consent),
                "sms_status": sms_status,
                "sms_attempts": sms.attempts if sms else 0,
                "sms_provider_message_id": sms.provider_message_id if sms else None,
                "sms_sent_at": sms.sent_at.isoformat() if sms and sms.sent_at else None,
                "sms_delivered_at": sms.delivered_at.isoformat() if sms and sms.delivered_at else None,
                "sms_accepted_at": sms.accepted_at.isoformat() if sms and sms.accepted_at else None,
                "sms_error": sms.last_error if sms else None,
                "whatsapp_status": wa_status,
                "whatsapp_attempts": wa.attempts if wa else 0,
                "whatsapp_provider_message_id": wa.provider_message_id if wa else None,
                "whatsapp_sent_at": wa.sent_at.isoformat() if wa and wa.sent_at else None,
                "whatsapp_delivered_at": wa.delivered_at.isoformat() if wa and wa.delivered_at else None,
                "whatsapp_accepted_at": wa.accepted_at.isoformat() if wa and wa.accepted_at else None,
                "whatsapp_error": wa.last_error if wa else None,
                "email_status": email_status,
                "email_attempts": em.attempts if em else 0,
                "email_sent_at": em.sent_at.isoformat() if em and em.sent_at else None,
                "email_error": em.last_error if em else None,
                "attempts": attempts,
                "last_error": last_error,
                "order_time": o.order_time.isoformat() if o.order_time else None,
            }
        )
    return items


@app.post("/api/admin/notifications/{order_id}/retry")
def admin_retry_order_notifications(
    order_id: str,
    payload: NotificationRetryPayload,
    _admin: dict[str, Any] = Depends(require_admin),
    db: Session = Depends(get_db),
):
    clean_id = order_id.strip().upper()
    order = db.query(models.Order).filter(models.Order.order_id == clean_id).first()
    if not order:
        raise HTTPException(404, "Order not found")

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    results: dict[str, Any] = {}
    channels_to_retry = (
        ["SMS", "WHATSAPP", "EMAIL"] if payload.channel == "ALL" else [payload.channel]
    )
    wake_msg_worker = False

    event = {
        "order_id": order.order_id,
        "customer_name": order.customer_name,
        "customer_email": order.customer_email,
        "product_sku": order.product_sku,
        "product_name": order.product_name,
        "quantity": int(order.quantity),
        "unit_price": float(order.unit_price),
        "amount": float(order.amount),
        "status": order.status,
    }

    for ch in channels_to_retry:
        if ch in ("SMS", "WHATSAPP"):
            has_consent = bool(order.sms_consent) if ch == "SMS" else bool(order.whatsapp_consent)
            is_configured = settings.msg91_configured if ch == "SMS" else settings.whatsapp_configured
            if not has_consent:
                results[ch] = "SKIPPED_NO_CONSENT"
                continue

            cust = (
                db.query(models.Customer).filter(models.Customer.id == order.customer_id).first()
                if order.customer_id
                else None
            )
            norm_phone = normalize_indian_phone(order.customer_phone or (cust.phone if cust else None))
            if not norm_phone:
                results[ch] = "SKIPPED_NO_PHONE"
                continue
            if not is_configured:
                results[ch] = "NOT_CONFIGURED"
                continue

            row = (
                db.query(models.MessageNotification)
                .filter(
                    models.MessageNotification.order_id == order.order_id,
                    models.MessageNotification.channel == ch,
                )
                .first()
            )
            if row:
                if row.status in ("ACCEPTED", "SENT", "DELIVERED", "READ"):
                    results[ch] = f"ALREADY_{row.status}"
                    continue
                row.recipient_phone = norm_phone
                row.status = "PENDING"
                row.attempts = 0
                row.next_retry_at = now
                row.last_error = None
                row.failed_at = None
                row.updated_at = now
                db.commit()
                results[ch] = "QUEUED"
                wake_msg_worker = True
            else:
                res = enqueue_order_notifications(
                    db,
                    event,
                    customer_phone=norm_phone,
                    sms_consent=(ch == "SMS"),
                    whatsapp_consent=(ch == "WHATSAPP"),
                    customer_id=order.customer_id,
                )
                results[ch] = res.get(ch, "QUEUED")
        elif ch == "EMAIL":
            if not order.customer_email:
                results["EMAIL"] = "SKIPPED_NO_EMAIL"
            elif not settings.smtp_configured:
                results["EMAIL"] = "NOT_CONFIGURED"
            else:
                c_row = enqueue_order_confirmation_email(db, event, allow_requeue_failed=True)
                results["EMAIL"] = c_row.status if c_row else "SKIPPED"

    if wake_msg_worker:
        wake_messaging_outbox_worker()

    return {"order_id": order.order_id, "results": results}


@app.post("/api/webhooks/msg91")
async def webhook_msg91_delivery(
    request: Request,
    db: Session = Depends(get_db),
):
    secret_header = request.headers.get("X-Webhook-Secret") or request.query_params.get("secret")
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(400, f"Invalid JSON payload: {exc}") from exc
    try:
        return handle_msg91_webhook(db, payload, secret_header=secret_header)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc


@app.get("/api/webhooks/whatsapp")
def webhook_whatsapp_verify(
    hub_mode: str | None = Query(default=None, alias="hub.mode"),
    hub_verify_token: str | None = Query(default=None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(default=None, alias="hub.challenge"),
):
    expected_token = (settings.whatsapp_webhook_verify_token or "").strip()
    if (
        hub_mode == "subscribe"
        and expected_token
        and hub_verify_token
        and secrets.compare_digest(expected_token, hub_verify_token.strip())
    ):
        return PlainTextResponse(content=hub_challenge or "", status_code=200)
    raise HTTPException(status_code=403, detail="WhatsApp webhook verification failed.")


@app.post("/api/webhooks/whatsapp")
async def webhook_whatsapp_events(
    request: Request,
    db: Session = Depends(get_db),
):
    raw_body = await request.body()
    sig = request.headers.get("X-Hub-Signature-256")
    if not verify_whatsapp_signature(raw_body, sig):
        raise HTTPException(status_code=403, detail="Invalid X-Hub-Signature-256 signature.")
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(400, f"Invalid JSON payload: {exc}") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "Expected JSON object payload.")
    return handle_whatsapp_webhook(db, payload)
