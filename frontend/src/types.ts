export type OrderStatus =
  | 'PLACED'
  | 'CONFIRMED'
  | 'PROCESSING'
  | 'SHIPPED'
  | 'DELIVERED'
  | 'CANCELLED';

export interface Product {
  sku: string;
  name: string;
  category: string;
  price: number;
  stock: number;
  low_stock?: boolean;
  image_url: string;
}

export interface StatusTimelineItem {
  from_status: string | null;
  to_status: string;
  changed_by: string;
  note: string | null;
  created_at: string;
}

export interface OrderRecord {
  order_id: string;
  customer_name: string;
  customer_email: string | null;
  customer_phone_masked?: string | null;
  sms_consent?: boolean;
  whatsapp_consent?: boolean;
  product_sku?: string;
  product_name: string;
  quantity: number;
  unit_price: number;
  amount: number;
  status: OrderStatus | string;
  order_time: string;
  updated_at?: string | null;
  notes?: string | null;
  partition?: number | null;
  offset?: number | null;
  allowed_next_statuses?: string[];
  timeline?: StatusTimelineItem[];
}

export interface MyOrderLookupResult extends OrderRecord {
  otp_active: boolean;
  security_mode: 'email_otp_verified' | 'development_only_no_smtp';
  security_notice: string;
}

export interface AuthUser {
  id: number;
  name: string;
  email: string;
  phone: string | null;
  sms_consent?: boolean;
  whatsapp_consent?: boolean;
  role: 'CUSTOMER' | 'ADMIN' | string;
  created_at?: string | null;
  last_login_at?: string | null;
  total_orders?: number;
  total_spent?: number;
}

export interface AdminAnalytics {
  total_orders: number;
  total_revenue: number;
  total_customers: number;
  total_products: number;
  low_stock_threshold: number;
  products: { product: string; units: number; revenue: number }[];
  status_distribution: { status: string; count: number }[];
  sales_trends: { date: string; orders: number; revenue: number }[];
  inventory: {
    sku: string;
    name: string;
    category: string;
    price: number;
    stock: number;
    low_stock: boolean;
  }[];
  low_stock_alerts: {
    sku: string;
    name: string;
    stock: number;
  }[];
  recent_orders: OrderRecord[];
}

export interface PaginatedOrders {
  items: OrderRecord[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  allowed_statuses: string[];
}

export interface CustomerDirectoryRow {
  id: number;
  name: string;
  email: string | null;
  phone: string | null;
  registered: boolean;
  total_orders: number;
  total_spending: number;
  created_at: string | null;
}

export interface IntegrationsStatus {
  smtp: {
    configured: boolean;
    status: string;
    message?: string;
    host?: string;
    port?: number;
  };
  google_sheets: {
    enabled: boolean;
    configured: boolean;
    status: string;
    message?: string;
    spreadsheet_id?: string;
  };
  msg91?: {
    provider: string;
    configured: boolean;
    status: string;
    sender_id?: string | null;
    dlt_template_id?: string | null;
    webhook_secret_configured?: boolean;
    missing_fields?: string[];
  };
  whatsapp?: {
    provider: string;
    configured: boolean;
    status: string;
    api_version?: string;
    template_name?: string;
    template_language?: string;
    webhook_verify_configured?: boolean;
    app_secret_configured?: boolean;
    missing_fields?: string[];
  };
  kafka: {
    enabled: boolean;
    topic: string;
    consumer_group: string;
  };
  logs: {
    id: number;
    integration: string;
    reference_id: string | null;
    status: string;
    message: string | null;
    created_at: string | null;
  }[];
}

export interface NotificationStatusRow {
  order_id: string;
  customer_name: string;
  mobile_masked: string;
  sms_consent: boolean;
  whatsapp_consent: boolean;
  sms_status: string;
  sms_attempts: number;
  sms_provider_message_id: string | null;
  sms_accepted_at: string | null;
  sms_sent_at: string | null;
  sms_delivered_at: string | null;
  sms_error: string | null;
  whatsapp_status: string;
  whatsapp_attempts: number;
  whatsapp_provider_message_id: string | null;
  whatsapp_accepted_at: string | null;
  whatsapp_sent_at: string | null;
  whatsapp_delivered_at: string | null;
  whatsapp_error: string | null;
  email_status: string;
  email_attempts: number;
  email_sent_at: string | null;
  email_error: string | null;
  attempts: number;
  last_error: string | null;
  order_time: string | null;
}
