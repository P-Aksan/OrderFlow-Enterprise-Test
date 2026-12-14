from datetime import datetime
from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, ConfigDict, EmailStr, Field

OrderStatus = Literal[
    "PLACED",
    "CONFIRMED",
    "PROCESSING",
    "SHIPPED",
    "DELIVERED",
    "CANCELLED",
]


class OrderCreate(BaseModel):
    customer_name: str = Field(min_length=2, max_length=120)
    customer_email: EmailStr | None = None
    customer_phone: str | None = Field(default=None, max_length=30)
    sms_consent: bool | None = None
    whatsapp_consent: bool | None = None
    product_sku: str = Field(min_length=3, max_length=40)
    quantity: int = Field(default=1, ge=1, le=20)
    notes: str | None = Field(default=None, max_length=500)


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    order_id: str
    customer_name: str
    product_name: str
    quantity: int
    amount: Decimal
    status: str
    order_time: datetime


class OrderStatusUpdate(BaseModel):
    status: OrderStatus
    note: str | None = Field(default=None, max_length=500)


class StatusHistoryItem(BaseModel):
    from_status: str | None
    to_status: str
    changed_by: str
    note: str | None
    created_at: datetime


class CustomerRegister(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    phone: str | None = Field(default=None, max_length=30)
    sms_consent: bool = False
    whatsapp_consent: bool = False


class CustomerLogin(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class AdminSetupRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class ProfileUpdate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    phone: str | None = Field(default=None, max_length=30)
    sms_consent: bool = False
    whatsapp_consent: bool = False


class OtpRequestPayload(BaseModel):
    order_id: str = Field(min_length=4, max_length=40)
    email: EmailStr


class OtpVerifyPayload(BaseModel):
    order_id: str = Field(min_length=4, max_length=40)
    email: EmailStr
    otp_code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")


class ProductStockUpdate(BaseModel):
    stock: int = Field(ge=0, le=100000)


class ProviderTestPayload(BaseModel):
    phone: str = Field(min_length=7, max_length=30)


class NotificationRetryPayload(BaseModel):
    channel: Literal["SMS", "WHATSAPP", "EMAIL", "ALL"] = "ALL"
