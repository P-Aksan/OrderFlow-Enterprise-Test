CREATE DATABASE IF NOT EXISTS orderflow;
USE orderflow;
CREATE TABLE IF NOT EXISTS customers (
  id BIGINT AUTO_INCREMENT PRIMARY KEY, name VARCHAR(120) NOT NULL, email VARCHAR(190) NULL UNIQUE,
  password_hash VARCHAR(255) NULL, phone VARCHAR(30) NULL,
  sms_consent BOOLEAN NOT NULL DEFAULT FALSE, whatsapp_consent BOOLEAN NOT NULL DEFAULT FALSE, consent_updated_at DATETIME(6) NULL,
  role VARCHAR(30) NOT NULL DEFAULT 'CUSTOMER',
  is_active BOOLEAN NOT NULL DEFAULT TRUE, last_login_at DATETIME(6) NULL, updated_at DATETIME(6) NULL,
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS products (
  id BIGINT AUTO_INCREMENT PRIMARY KEY, sku VARCHAR(40) NOT NULL UNIQUE, name VARCHAR(140) NOT NULL,
  category VARCHAR(80) NOT NULL, price DECIMAL(12,2) NOT NULL, stock INT NOT NULL DEFAULT 0, active BOOLEAN NOT NULL DEFAULT TRUE
);
INSERT IGNORE INTO products(sku,name,category,price,stock) VALUES
('OF-LAP-001','NovaBook Pro 14','Laptops',55000,25),
('OF-MOB-001','Pulse 5G Smartphone','Mobiles',20000,40),
('OF-AUD-001','Sonic Wireless Headphones','Accessories',2000,100),
('OF-WAT-001','FitTrack Smart Watch','Wearables',4500,60);
CREATE TABLE IF NOT EXISTS orders (
  id BIGINT AUTO_INCREMENT PRIMARY KEY, order_id VARCHAR(40) NOT NULL UNIQUE,
  customer_id BIGINT NULL, customer_name VARCHAR(120) NOT NULL,
  customer_email VARCHAR(190) NULL, customer_phone VARCHAR(30) NULL,
  sms_consent BOOLEAN NOT NULL DEFAULT FALSE, whatsapp_consent BOOLEAN NOT NULL DEFAULT FALSE,
  product_sku VARCHAR(40) NOT NULL, product_name VARCHAR(140) NOT NULL,
  quantity INT NOT NULL, unit_price DECIMAL(12,2) NOT NULL, amount DECIMAL(12,2) NOT NULL,
  status VARCHAR(30) NOT NULL DEFAULT 'PLACED', order_time DATETIME(6) NOT NULL,
  kafka_partition INT NULL, kafka_offset BIGINT NULL, notes VARCHAR(500) NULL, updated_at DATETIME(6) NULL,
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_orders_time(order_time), INDEX idx_orders_status(status), INDEX idx_orders_customer_email(customer_email)
);
CREATE TABLE IF NOT EXISTS order_status_history (
  id BIGINT AUTO_INCREMENT PRIMARY KEY, order_id VARCHAR(40) NOT NULL, from_status VARCHAR(30) NULL,
  to_status VARCHAR(30) NOT NULL, changed_by VARCHAR(120) NOT NULL DEFAULT 'system',
  note VARCHAR(500) NULL, created_at DATETIME(6) NOT NULL,
  INDEX idx_history_order_id(order_id)
);
CREATE TABLE IF NOT EXISTS order_otp_codes (
  id BIGINT AUTO_INCREMENT PRIMARY KEY, order_id VARCHAR(40) NOT NULL, email VARCHAR(190) NOT NULL,
  code_hash VARCHAR(128) NOT NULL, expires_at DATETIME(6) NOT NULL, attempts INT NOT NULL DEFAULT 0,
  used BOOLEAN NOT NULL DEFAULT FALSE, created_at DATETIME(6) NOT NULL,
  INDEX idx_otp_lookup(order_id, email)
);
CREATE TABLE IF NOT EXISTS revoked_tokens (
  id BIGINT AUTO_INCREMENT PRIMARY KEY, jti VARCHAR(64) NOT NULL UNIQUE,
  expires_at DATETIME(6) NOT NULL, created_at DATETIME(6) NOT NULL
);
CREATE TABLE IF NOT EXISTS processed_events (
  id BIGINT AUTO_INCREMENT PRIMARY KEY, event_key VARCHAR(120) NOT NULL UNIQUE,
  event_type VARCHAR(50) NOT NULL, order_id VARCHAR(40) NOT NULL,
  kafka_partition INT NULL, kafka_offset BIGINT NULL, status VARCHAR(30) NOT NULL DEFAULT 'PROCESSED',
  processed_at DATETIME(6) NOT NULL,
  INDEX idx_processed_order(order_id)
);
CREATE TABLE IF NOT EXISTS integration_logs (
  id BIGINT AUTO_INCREMENT PRIMARY KEY, integration VARCHAR(40) NOT NULL, reference_id VARCHAR(80) NULL,
  status VARCHAR(30) NOT NULL, message TEXT NULL, created_at DATETIME(6) NOT NULL,
  INDEX idx_integration_name(integration)
);
CREATE TABLE IF NOT EXISTS email_outbox (
  id BIGINT AUTO_INCREMENT PRIMARY KEY, idempotency_key VARCHAR(120) NOT NULL UNIQUE,
  email_type VARCHAR(40) NOT NULL, order_id VARCHAR(40) NULL, recipient_email VARCHAR(190) NOT NULL,
  subject VARCHAR(255) NOT NULL, text_body TEXT NOT NULL, html_body TEXT NOT NULL,
  status VARCHAR(30) NOT NULL DEFAULT 'PENDING', attempts INT NOT NULL DEFAULT 0,
  max_attempts INT NOT NULL DEFAULT 5, next_retry_at DATETIME(6) NOT NULL,
  last_stage VARCHAR(40) NULL, last_error TEXT NULL, sent_at DATETIME(6) NULL,
  created_at DATETIME(6) NOT NULL, updated_at DATETIME(6) NOT NULL,
  INDEX idx_outbox_status_retry(status, next_retry_at), INDEX idx_outbox_order(order_id)
);
CREATE TABLE IF NOT EXISTS message_notifications (
  id BIGINT AUTO_INCREMENT PRIMARY KEY, idempotency_key VARCHAR(120) NOT NULL UNIQUE,
  channel VARCHAR(20) NOT NULL, event_type VARCHAR(40) NOT NULL, order_id VARCHAR(40) NOT NULL,
  customer_id BIGINT NULL, customer_name VARCHAR(120) NOT NULL, recipient_phone VARCHAR(30) NOT NULL,
  template_name VARCHAR(120) NOT NULL, payload_json TEXT NOT NULL,
  status VARCHAR(30) NOT NULL DEFAULT 'PENDING', provider VARCHAR(30) NOT NULL,
  provider_message_id VARCHAR(120) NULL, provider_status VARCHAR(60) NULL,
  attempts INT NOT NULL DEFAULT 0, max_attempts INT NOT NULL DEFAULT 5, next_retry_at DATETIME(6) NOT NULL,
  last_error TEXT NULL, accepted_at DATETIME(6) NULL, sent_at DATETIME(6) NULL,
  delivered_at DATETIME(6) NULL, failed_at DATETIME(6) NULL,
  created_at DATETIME(6) NOT NULL, updated_at DATETIME(6) NOT NULL,
  INDEX idx_msg_status_retry(status, next_retry_at),
  INDEX idx_msg_order(order_id),
  INDEX idx_msg_provider_id(provider_message_id)
);
