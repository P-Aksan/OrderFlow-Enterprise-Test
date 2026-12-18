import json
import logging
import secrets
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

_EPHEMERAL_SECRET = secrets.token_urlsafe(32)


class Settings(BaseSettings):
    app_name: str = "OrderFlow Enterprise"
    app_env: str = "development"
    database_url: str = "sqlite:///./orderflow.db"
    kafka_bootstrap_servers: str = "localhost:9092"
    kafka_topic_orders: str = "orders"
    kafka_consumer_group: str = "orderflow-reporting-v1"
    kafka_enabled: bool = True
    cors_origins: str = "http://localhost:5173,https://p-aksan.github.io"

    # Authentication & rate limiting
    auth_secret_key: str = ""
    auth_token_expire_minutes: int = 1440
    admin_password: str = ""
    admin_api_key: str = ""
    otp_expire_minutes: int = 10
    rate_limit_requests: int = 30
    rate_limit_window_seconds: int = 60

    # Inventory & reporting
    low_stock_threshold: int = 10
    reports_dir: str = "./reports"

    # SMTP Email
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_use_tls: bool = True
    smtp_use_ssl: bool = False
    email_from: str = ""
    admin_email: str = ""

    # Google Sheets
    google_sheets_enabled: bool = False
    google_spreadsheet_id: str = ""
    google_application_credentials: str = ""

    # SMS (MSG91 - Indian DLT compliant)
    msg91_auth_key: str = ""
    msg91_sender_id: str = ""
    msg91_dlt_entity_id: str = ""
    msg91_dlt_template_id: str = ""
    msg91_webhook_secret: str = ""

    # WhatsApp (Meta WhatsApp Cloud API)
    whatsapp_access_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_business_account_id: str = ""
    whatsapp_api_version: str = "v21.0"
    whatsapp_order_template_name: str = ""
    whatsapp_template_language: str = "en_US"
    whatsapp_webhook_verify_token: str = ""
    whatsapp_app_secret: str = ""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @property
    def origins(self) -> list[str]:
        return [
            x.strip().rstrip("/")
            for x in self.cors_origins.split(",")
            if x.strip()
        ]

    @property
    def jwt_secret(self) -> str:
        if self.auth_secret_key and len(self.auth_secret_key) >= 16:
            return self.auth_secret_key
        logger.warning(
            "AUTH_SECRET_KEY is not set; using ephemeral in-memory secret for this process."
        )
        return _EPHEMERAL_SECRET

    @property
    def smtp_configured(self) -> bool:
        return bool(self.smtp_host.strip() and self.email_from.strip())

    @property
    def google_credentials_valid(self) -> bool:
        creds_path = self.google_application_credentials.strip()
        if not creds_path:
            return False
        path_obj = Path(creds_path)
        if not path_obj.is_file():
            return False
        try:
            data = json.loads(path_obj.read_text(encoding="utf-8"))
            return bool(
                isinstance(data, dict)
                and data.get("client_email")
                and data.get("private_key")
            )
        except Exception:
            return False

    @property
    def google_sheets_configured(self) -> bool:
        return bool(
            self.google_sheets_enabled
            and self.google_spreadsheet_id.strip()
            and self.google_credentials_valid
        )

    @property
    def msg91_configured(self) -> bool:
        return bool(
            self.msg91_auth_key.strip()
            and self.msg91_sender_id.strip()
            and self.msg91_dlt_entity_id.strip()
            and self.msg91_dlt_template_id.strip()
        )

    @property
    def whatsapp_configured(self) -> bool:
        return bool(
            self.whatsapp_access_token.strip()
            and self.whatsapp_phone_number_id.strip()
            and self.whatsapp_order_template_name.strip()
        )


settings = Settings()
