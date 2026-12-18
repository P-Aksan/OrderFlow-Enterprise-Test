import type {
  AdminAnalytics,
  AuthUser,
  CustomerDirectoryRow,
  IntegrationsStatus,
  MyOrderLookupResult,
  NotificationStatusRow,
  OrderRecord,
  PaginatedOrders,
  Product,
} from './types';

const metaEnv = (
  import.meta as unknown as {
    env?: { VITE_API_URL?: string; BASE_URL?: string; DEV?: boolean };
  }
).env;

export const API_BASE = (
  metaEnv?.VITE_API_URL?.trim() ||
  (metaEnv?.DEV
    ? 'http://localhost:8000'
    : 'https://orderflow-enterprise.onrender.com')
).replace(/\/+$/, '');

export const BASE_URL = (metaEnv?.BASE_URL || '/').replace(/\/?$/, '/');

export const FALLBACK_PRODUCT_IMAGE =
  "data:image/svg+xml;utf8," +
  encodeURIComponent(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 200"><rect width="320" height="200" fill="#f3f1fb"/><rect x="96" y="46" width="128" height="88" rx="12" fill="#e1daf8"/><circle cx="136" cy="78" r="10" fill="#7055c9"/><path d="M108 122l34-28 24 20 18-14 28 22H108z" fill="#7055c9"/><text x="160" y="164" font-family="sans-serif" font-size="13" font-weight="600" text-anchor="middle" fill="#5b5478">OrderFlow Product</text></svg>'
  );

export function resolveAssetUrl(url?: string | null): string {
  const raw = (url || '').trim();
  if (!raw) return FALLBACK_PRODUCT_IMAGE;
  if (raw.startsWith('data:')) return raw;
  if (/^https?:\/\//i.test(raw)) {
    try {
      const parsed = new URL(raw);
      if (parsed.hostname === 'localhost' || parsed.hostname === '127.0.0.1') {
        const cleanPath = parsed.pathname.replace(/^\/+/, '');
        return `${BASE_URL}${cleanPath}`;
      }
      return raw;
    } catch {
      return FALLBACK_PRODUCT_IMAGE;
    }
  }
  const cleanRel = raw.replace(/^\/+/, '');
  if (BASE_URL !== '/' && raw.startsWith(BASE_URL)) {
    return raw;
  }
  return `${BASE_URL}${cleanRel}`;
}

export const formatMoney = (amount: number): string =>
  new Intl.NumberFormat('en-IN', {
    style: 'currency',
    currency: 'INR',
    maximumFractionDigits: 0,
  }).format(amount);

export const formatDateTime = (iso?: string | null): string => {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString('en-IN', {
    dateStyle: 'medium',
    timeStyle: 'short',
  });
};

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

export function normalizeToken(token?: string | null): string | null {
  if (!token) return null;
  let clean = token.trim().replace(/^['"]+|['"]+$/g, '');
  if (clean.toLowerCase().startsWith('bearer ')) {
    clean = clean.slice(7).trim().replace(/^['"]+|['"]+$/g, '');
  }
  return clean || null;
}

export function isTokenUsable(token?: string | null): boolean {
  const clean = normalizeToken(token);
  if (!clean) return false;
  const parts = clean.split('.');
  if (parts.length !== 3) return false;
  try {
    const b64 = parts[1].replace(/-/g, '+').replace(/_/g, '/');
    const pad = '='.repeat((4 - (b64.length % 4)) % 4);
    const payload = JSON.parse(atob(b64 + pad)) as { exp?: number };
    if (typeof payload.exp === 'number' && payload.exp * 1000 <= Date.now()) {
      return false;
    }
    return true;
  } catch {
    return false;
  }
}

async function fetchWithTimeout(
  url: string,
  init: RequestInit,
  timeoutMs = 35000
): Promise<Response> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...init, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

async function fetchResilient(
  url: string,
  init: RequestInit
): Promise<Response> {
  const method = (init.method || 'GET').toUpperCase();
  const maxAttempts = method === 'GET' || method === 'HEAD' ? 2 : 1;

  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    try {
      const res = await fetchWithTimeout(url, init);
      if (
        attempt < maxAttempts &&
        (res.status === 502 || res.status === 503 || res.status === 504)
      ) {
        await new Promise((r) => setTimeout(r, 2500));
        continue;
      }
      return res;
    } catch (err: unknown) {
      if (attempt < maxAttempts) {
        await new Promise((r) => setTimeout(r, 2500));
        continue;
      }
      if (err instanceof DOMException && err.name === 'AbortError') {
        throw new ApiError(
          'Backend request timed out while connecting. If the server was sleeping, please try again in a few seconds.',
          0
        );
      }
      throw new ApiError(
        'Network connection failed. The backend service may be waking up or temporarily unavailable.',
        0
      );
    }
  }
  throw new ApiError('Backend temporarily unavailable.', 0);
}

async function apiRequest<T>(
  path: string,
  options: RequestInit = {},
  token?: string | null
): Promise<T> {
  const headers: Record<string, string> = {
    ...(options.body ? { 'Content-Type': 'application/json' } : {}),
    ...(options.headers as Record<string, string> | undefined),
  };
  const validToken = isTokenUsable(token) ? normalizeToken(token) : null;
  if (validToken) {
    headers.Authorization = `Bearer ${validToken}`;
  }
  const response = await fetchResilient(`${API_BASE}${path}`, {
    ...options,
    headers,
  });
  if (!response.ok) {
    let detail =
      response.status >= 500
        ? `Backend temporarily unavailable (${response.status}). Please retry shortly.`
        : `Request failed (${response.status})`;
    try {
      const payload = await response.json();
      if (typeof payload?.detail === 'string') {
        detail = payload.detail;
      } else if (Array.isArray(payload?.detail) && payload.detail[0]?.msg) {
        detail = payload.detail[0].msg;
      }
    } catch {
      // ignore non-JSON body
    }
    throw new ApiError(detail, response.status);
  }
  return response.json() as Promise<T>;
}

export const fetchHealth = () =>
  apiRequest<{
    status: string;
    service: string;
    database: string;
    kafka_enabled: boolean;
    smtp_configured: boolean;
    msg91_configured?: boolean;
    whatsapp_configured?: boolean;
    google_sheets_status: string;
  }>('/api/health');

export const fetchProducts = () => apiRequest<Product[]>('/api/products');

export const placeOrderApi = (
  payload: {
    customer_name: string;
    customer_email?: string | null;
    customer_phone?: string | null;
    sms_consent?: boolean;
    whatsapp_consent?: boolean;
    product_sku: string;
    quantity: number;
    notes?: string;
  },
  token?: string | null
) =>
  apiRequest<{
    message: string;
    order: OrderRecord;
    event_published: boolean;
    email_notification: string;
    messaging_notifications?: Record<string, string>;
  }>(
    '/api/orders',
    {
      method: 'POST',
      body: JSON.stringify({
        ...payload,
        customer_email: payload.customer_email?.trim() || null,
        customer_phone: payload.customer_phone?.trim() || null,
      }),
    },
    token
  );

export const fetchMyOrdersMode = () =>
  apiRequest<{
    otp_active: boolean;
    security_mode: string;
    message: string;
  }>('/api/my-orders/mode');

export const requestOrderOtp = (order_id: string, email: string) =>
  apiRequest<{
    otp_sent: boolean;
    otp_active: boolean;
    message: string;
  }>('/api/my-orders/request-otp', {
    method: 'POST',
    body: JSON.stringify({ order_id, email }),
  });

export const verifyOrderOtp = (order_id: string, email: string, otp_code: string) =>
  apiRequest<{ verified: boolean; otp_token: string }>('/api/my-orders/verify-otp', {
    method: 'POST',
    body: JSON.stringify({ order_id, email, otp_code }),
  });

export const lookupMyOrder = (
  orderId: string,
  email: string,
  otpToken?: string | null,
  authToken?: string | null
) => {
  const params = new URLSearchParams({ email: email.trim() });
  if (otpToken) params.set('otp_token', otpToken);
  return apiRequest<MyOrderLookupResult>(
    `/api/my-orders/${encodeURIComponent(orderId.trim().toUpperCase())}?${params.toString()}`,
    {},
    authToken
  );
};

export const registerCustomer = (payload: {
  name: string;
  email: string;
  password: string;
  phone?: string;
  sms_consent?: boolean;
  whatsapp_consent?: boolean;
}) =>
  apiRequest<{ access_token: string; token_type: string; user: AuthUser }>(
    '/api/auth/register',
    {
      method: 'POST',
      body: JSON.stringify(payload),
    }
  );

export const loginUser = (email: string, password: string) =>
  apiRequest<{ access_token: string; token_type: string; user: AuthUser }>(
    '/api/auth/login',
    {
      method: 'POST',
      body: JSON.stringify({ email, password }),
    }
  );

export const logoutUser = (token: string) =>
  apiRequest<{ message: string }>('/api/auth/logout', { method: 'POST' }, token);

export const checkAdminSetupStatus = () =>
  apiRequest<{ admin_configured: boolean }>('/api/auth/admin/status');

export const setupAdminAccount = (payload: {
  name: string;
  email: string;
  password: string;
}) =>
  apiRequest<{ access_token: string; token_type: string; user: AuthUser }>(
    '/api/auth/admin/setup',
    {
      method: 'POST',
      body: JSON.stringify(payload),
    }
  );

export const fetchCustomerProfile = (token: string) =>
  apiRequest<AuthUser>('/api/customer/profile', {}, token);

export const updateCustomerProfile = (
  token: string,
  payload: {
    name: string;
    phone?: string;
    sms_consent?: boolean;
    whatsapp_consent?: boolean;
  }
) =>
  apiRequest<AuthUser>(
    '/api/customer/profile',
    {
      method: 'PUT',
      body: JSON.stringify(payload),
    },
    token
  );

export const fetchCustomerOrders = (token: string) =>
  apiRequest<OrderRecord[]>('/api/customer/orders', {}, token);

export const fetchCustomerOrderDetail = (token: string, orderId: string) =>
  apiRequest<OrderRecord>(
    `/api/customer/orders/${encodeURIComponent(orderId)}`,
    {},
    token
  );

export const fetchAdminOrders = (
  token: string,
  params: {
    search?: string;
    status?: string;
    date_from?: string;
    date_to?: string;
    page?: number;
    page_size?: number;
  }
) => {
  const qs = new URLSearchParams();
  if (params.search) qs.set('search', params.search);
  if (params.status) qs.set('status', params.status);
  if (params.date_from) qs.set('date_from', params.date_from);
  if (params.date_to) qs.set('date_to', params.date_to);
  qs.set('page', String(params.page || 1));
  qs.set('page_size', String(params.page_size || 10));
  return apiRequest<PaginatedOrders>(`/api/admin/orders?${qs.toString()}`, {}, token);
};

export const fetchAdminOrderDetail = (token: string, orderId: string) =>
  apiRequest<OrderRecord>(`/api/admin/orders/${encodeURIComponent(orderId)}`, {}, token);

export const updateAdminOrderStatus = (
  token: string,
  orderId: string,
  status: string,
  note?: string
) =>
  apiRequest<{ message: string; order: OrderRecord; email_notification: string }>(
    `/api/admin/orders/${encodeURIComponent(orderId)}/status`,
    {
      method: 'PATCH',
      body: JSON.stringify({ status, note: note || null }),
    },
    token
  );

export const fetchAdminAnalytics = (
  token: string,
  params?: { date_from?: string; date_to?: string }
) => {
  const qs = new URLSearchParams();
  if (params?.date_from) qs.set('date_from', params.date_from);
  if (params?.date_to) qs.set('date_to', params.date_to);
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  return apiRequest<AdminAnalytics>(`/api/admin/analytics${suffix}`, {}, token);
};

export const fetchAdminCustomers = (token: string) =>
  apiRequest<CustomerDirectoryRow[]>('/api/admin/customers', {}, token);

export const updateProductStock = (token: string, sku: string, stock: number) =>
  apiRequest<{ sku: string; name: string; stock: number; low_stock: boolean }>(
    `/api/admin/products/${encodeURIComponent(sku)}/stock`,
    {
      method: 'PATCH',
      body: JSON.stringify({ stock }),
    },
    token
  );

export const fetchIntegrationsStatus = (token: string) =>
  apiRequest<IntegrationsStatus>('/api/admin/integrations/status', {}, token);

export const triggerGoogleSheetsSync = (token: string) =>
  apiRequest<{ status: string; message: string }>(
    '/api/admin/integrations/google-sheets/sync',
    { method: 'POST' },
    token
  );

export const testSmtpIntegration = (token: string) =>
  apiRequest<{ sent?: boolean; status: string; message: string }>(
    '/api/admin/integrations/smtp/test',
    { method: 'POST' },
    token
  );

export const testMsg91Integration = (token: string, phone: string) =>
  apiRequest<{
    accepted: boolean;
    status: string;
    message: string;
    phone_masked?: string;
    provider_message_id?: string | null;
    missing_fields?: string[];
  }>(
    '/api/admin/integrations/msg91/test',
    { method: 'POST', body: JSON.stringify({ phone }) },
    token
  );

export const testWhatsappIntegration = (token: string, phone: string) =>
  apiRequest<{
    accepted: boolean;
    status: string;
    message: string;
    phone_masked?: string;
    provider_message_id?: string | null;
    missing_fields?: string[];
  }>(
    '/api/admin/integrations/whatsapp/test',
    { method: 'POST', body: JSON.stringify({ phone }) },
    token
  );

export const fetchAdminNotifications = (
  token: string,
  params?: { order_id?: string; channel?: string; status?: string; limit?: number }
) => {
  const qs = new URLSearchParams();
  if (params?.order_id) qs.set('order_id', params.order_id);
  if (params?.channel) qs.set('channel', params.channel);
  if (params?.status) qs.set('status', params.status);
  if (params?.limit) qs.set('limit', String(params.limit));
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  return apiRequest<NotificationStatusRow[]>(`/api/admin/notifications${suffix}`, {}, token);
};

export const retryAdminNotification = (
  token: string,
  orderId: string,
  channel: 'SMS' | 'WHATSAPP' | 'EMAIL' | 'ALL' = 'ALL'
) =>
  apiRequest<{ order_id: string; results: Record<string, string> }>(
    `/api/admin/notifications/${encodeURIComponent(orderId)}/retry`,
    { method: 'POST', body: JSON.stringify({ channel }) },
    token
  );

export async function downloadExcelReport(token: string): Promise<void> {
  const res = await fetchResilient(`${API_BASE}/api/admin/reports/excel`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!res.ok) {
    throw new ApiError(`Could not download Excel report (${res.status})`, res.status);
  }
  const blob = await res.blob();
  const disposition = res.headers.get('content-disposition') || '';
  const match = /filename="?([^";]+)"?/i.exec(disposition);
  const filename = match?.[1] || 'OrderFlow_Reports.xlsx';

  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}
