import { useEffect, useState } from 'react';
import {
  Activity,
  ArrowDownRight,
  LayoutDashboard,
  Menu,
  PackageSearch,
  Plus,
  Shield,
  ShoppingBag,
  User,
  X,
  Zap,
} from 'lucide-react';
import {
  API_BASE,
  ApiError,
  FALLBACK_PRODUCT_IMAGE,
  fetchCustomerProfile,
  fetchHealth,
  fetchProducts,
  formatMoney,
  isTokenUsable,
  logoutUser,
  normalizeToken,
  placeOrderApi,
  resolveAssetUrl,
} from './api';
import { AccountView } from './components/AccountView';
import { AdminView } from './components/AdminView';
import { MyOrdersView } from './components/MyOrdersView';
import { PRODUCT_DETAILS, StorefrontView } from './components/StorefrontView';
import type { AuthUser, Product } from './types';

type NavTab = 'Storefront' | 'My Orders' | 'My Account' | 'Admin';

const CUSTOMER_TOKEN_KEY = 'orderflow_customer_token';
const CUSTOMER_USER_KEY = 'orderflow_customer_user';
const ADMIN_TOKEN_KEY = 'orderflow_admin_token';
const ADMIN_USER_KEY = 'orderflow_admin_user';

function loadStoredSession(
  tokenKey: string,
  userKey: string,
  expectedRole?: 'ADMIN' | 'CUSTOMER'
): { token: string | null; user: AuthUser | null } {
  const rawToken = normalizeToken(localStorage.getItem(tokenKey));
  if (!isTokenUsable(rawToken)) {
    localStorage.removeItem(tokenKey);
    localStorage.removeItem(userKey);
    return { token: null, user: null };
  }
  try {
    const rawUser = localStorage.getItem(userKey);
    const parsed = rawUser ? (JSON.parse(rawUser) as AuthUser) : null;
    if (!parsed || (expectedRole && parsed.role !== expectedRole)) {
      localStorage.removeItem(tokenKey);
      localStorage.removeItem(userKey);
      return { token: null, user: null };
    }
    return { token: rawToken, user: parsed };
  } catch {
    localStorage.removeItem(tokenKey);
    localStorage.removeItem(userKey);
    return { token: null, user: null };
  }
}

export default function App() {
  const [tab, setTab] = useState<NavTab>('Storefront');
  const [mobileNavOpen, setMobileNavOpen] = useState(false);

  const [products, setProducts] = useState<Product[]>([]);
  const [loading, setLoading] = useState(true);
  const [apiError, setApiError] = useState('');
  const [healthText, setHealthText] = useState('System operational');

  const [customerToken, setCustomerToken] = useState<string | null>(() => {
    localStorage.removeItem('orderflow_token');
    localStorage.removeItem('orderflow_user');
    return loadStoredSession(CUSTOMER_TOKEN_KEY, CUSTOMER_USER_KEY, 'CUSTOMER').token;
  });
  const [customerUser, setCustomerUser] = useState<AuthUser | null>(
    () => loadStoredSession(CUSTOMER_TOKEN_KEY, CUSTOMER_USER_KEY, 'CUSTOMER').user
  );
  const [customerAuthBanner, setCustomerAuthBanner] = useState('');

  const [adminToken, setAdminToken] = useState<string | null>(
    () => loadStoredSession(ADMIN_TOKEN_KEY, ADMIN_USER_KEY, 'ADMIN').token
  );
  const [adminUser, setAdminUser] = useState<AuthUser | null>(
    () => loadStoredSession(ADMIN_TOKEN_KEY, ADMIN_USER_KEY, 'ADMIN').user
  );
  const [adminAuthBanner, setAdminAuthBanner] = useState('');

  const [selectedProduct, setSelectedProduct] = useState<Product | null>(null);
  const [checkoutOpen, setCheckoutOpen] = useState(false);
  const [checkoutAsGuest, setCheckoutAsGuest] = useState(false);
  const [busy, setBusy] = useState(false);
  const [orderNotice, setOrderNotice] = useState<{
    orderId: string;
    message: string;
  } | null>(null);
  const [checkoutError, setCheckoutError] = useState('');

  const [form, setForm] = useState({
    customer_name: customerUser?.name || '',
    customer_email: customerUser?.email || '',
    customer_phone: customerUser?.phone || '',
    sms_consent: Boolean(customerUser?.sms_consent),
    whatsapp_consent: Boolean(customerUser?.whatsapp_consent),
    product_sku: '',
    quantity: 1,
    notes: '',
  });

  async function refreshCore() {
    setLoading(true);
    try {
      const [prods, health] = await Promise.all([fetchProducts(), fetchHealth()]);
      setProducts(prods);
      setHealthText(
        health.status === 'ok' ? 'System operational' : 'Degraded connectivity'
      );
      setApiError('');
    } catch (err: unknown) {
      const msg =
        err instanceof Error && err.message
          ? err.message
          : 'Backend temporarily unavailable or waking up.';
      setApiError(
        `${msg} (${API_BASE})`
      );
    } finally {
      setLoading(false);
    }
  }

  // Validate stored customer token silently on startup so stale tokens never break checkout or My Account
  useEffect(() => {
    if (!customerToken) return;
    fetchCustomerProfile(customerToken).catch((err: unknown) => {
      if (err instanceof ApiError && err.status === 401) {
        clearCustomerSession('Your previous session expired. Please sign in again.');
      }
    });
  }, []);

  useEffect(() => {
    refreshCore();
    const timer = setInterval(refreshCore, 20000);
    return () => clearInterval(timer);
  }, []);

  function clearCustomerSession(banner = '') {
    setCustomerToken(null);
    setCustomerUser(null);
    localStorage.removeItem(CUSTOMER_TOKEN_KEY);
    localStorage.removeItem(CUSTOMER_USER_KEY);
    if (banner) setCustomerAuthBanner(banner);
  }

  function clearAdminSession(banner = '') {
    setAdminToken(null);
    setAdminUser(null);
    localStorage.removeItem(ADMIN_TOKEN_KEY);
    localStorage.removeItem(ADMIN_USER_KEY);
    if (banner) setAdminAuthBanner(banner);
  }

  function handleCustomerAuthSuccess(token: string, user: AuthUser) {
    const clean = normalizeToken(token);
    if (!clean) return;
    setCustomerToken(clean);
    setCustomerUser(user);
    setCustomerAuthBanner('');
    localStorage.setItem(CUSTOMER_TOKEN_KEY, clean);
    localStorage.setItem(CUSTOMER_USER_KEY, JSON.stringify(user));
    setForm((prev) => ({
      ...prev,
      customer_name: prev.customer_name || user.name,
      customer_email: prev.customer_email || user.email || '',
    }));
  }

  function handleAdminAuthSuccess(token: string, user: AuthUser) {
    const clean = normalizeToken(token);
    if (!clean) return;
    setAdminToken(clean);
    setAdminUser(user);
    setAdminAuthBanner('');
    localStorage.setItem(ADMIN_TOKEN_KEY, clean);
    localStorage.setItem(ADMIN_USER_KEY, JSON.stringify(user));
  }

  async function handleCustomerLogout() {
    if (customerToken && isTokenUsable(customerToken)) {
      try {
        await logoutUser(customerToken);
      } catch {
        // ignore logout network errors
      }
    }
    clearCustomerSession('');
    setForm((prev) => ({
      ...prev,
      customer_name: '',
      customer_email: '',
    }));
  }

  async function handleAdminLogout() {
    if (adminToken && isTokenUsable(adminToken)) {
      try {
        await logoutUser(adminToken);
      } catch {
        // ignore logout network errors
      }
    }
    clearAdminSession('');
  }

  function openCheckout(product?: Product) {
    setCheckoutError('');
    const hasValidCustomer = Boolean(
      customerToken && isTokenUsable(customerToken) && customerUser
    );
    setCheckoutAsGuest(!hasValidCustomer);
    setForm((prev) => ({
      ...prev,
      customer_name:
        hasValidCustomer && customerUser
          ? prev.customer_name || customerUser.name
          : prev.customer_name,
      customer_email:
        hasValidCustomer && customerUser
          ? prev.customer_email || customerUser.email || ''
          : prev.customer_email,
      customer_phone:
        hasValidCustomer && customerUser
          ? prev.customer_phone || customerUser.phone || ''
          : prev.customer_phone,
      sms_consent:
        hasValidCustomer && customerUser
          ? Boolean(customerUser.sms_consent)
          : prev.sms_consent,
      whatsapp_consent:
        hasValidCustomer && customerUser
          ? Boolean(customerUser.whatsapp_consent)
          : prev.whatsapp_consent,
      product_sku: product?.sku || prev.product_sku || products[0]?.sku || '',
      quantity: 1,
    }));
    setCheckoutOpen(true);
  }

  async function handlePlaceOrder(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setCheckoutError('');

    const tokenToSend =
      !checkoutAsGuest && customerToken && isTokenUsable(customerToken)
        ? customerToken
        : null;

    try {
      const res = await placeOrderApi(
        {
          customer_name: form.customer_name,
          customer_email: form.customer_email || null,
          customer_phone: form.customer_phone || null,
          sms_consent: Boolean(form.sms_consent),
          whatsapp_consent: Boolean(form.whatsapp_consent),
          product_sku: form.product_sku,
          quantity: Number(form.quantity),
          notes: form.notes || undefined,
        },
        tokenToSend
      );
      setCheckoutOpen(false);
      setOrderNotice({
        orderId: res.order.order_id,
        message: `Order ${res.order.order_id} placed successfully for ${res.order.product_name}.`,
      });
      setForm((prev) => ({ ...prev, quantity: 1, notes: '' }));
      await refreshCore();
    } catch (err: unknown) {
      if (err instanceof ApiError && err.status === 401) {
        clearCustomerSession(
          'Your previous login session expired. Please sign in again or place the order as a guest.'
        );
        setCheckoutAsGuest(true);
        setCheckoutError(
          'Your login session expired and was cleared. Click "Confirm Order" again to submit as guest, or sign in under My Account.'
        );
      } else {
        setCheckoutError(
          err instanceof Error ? err.message : 'Could not place order.'
        );
      }
    } finally {
      setBusy(false);
    }
  }

  const navItems: { id: NavTab; label: string; icon: typeof ShoppingBag }[] = [
    { id: 'Storefront', label: 'Storefront', icon: ShoppingBag },
    { id: 'My Orders', label: 'My Orders', icon: PackageSearch },
    { id: 'My Account', label: 'My Account', icon: User },
    { id: 'Admin', label: 'Admin Console', icon: LayoutDashboard },
  ];

  const activeDisplayUser =
    tab === 'Admin' ? adminUser : customerUser;

  return (
    <div className="shell">
      {mobileNavOpen && (
        <div
          className="drawer-backdrop"
          onClick={() => setMobileNavOpen(false)}
        />
      )}

      <aside className={`sidebar ${mobileNavOpen ? 'open' : ''}`}>
        <div className="brand-row">
          <div className="brand">
            <div className="brand-icon">
              <Zap size={21} />
            </div>
            <div>
              <b>orderflow</b>
              <small>ENTERPRISE</small>
            </div>
          </div>
          <button
            type="button"
            className="mobile-close"
            onClick={() => setMobileNavOpen(false)}
            aria-label="Close navigation"
          >
            <X size={18} />
          </button>
        </div>

        <div className="workspace">
          <span className="workspace-dot" /> Commerce &amp; Streaming
        </div>

        <p className="nav-label">NAVIGATION</p>
        {navItems.map(({ id, label, icon: Icon }) => (
          <button
            key={id}
            type="button"
            className={`nav-item ${tab === id ? 'active' : ''}`}
            onClick={() => {
              setTab(id);
              setMobileNavOpen(false);
            }}
          >
            <Icon size={18} />
            {label}
          </button>
        ))}

        <div className="sidebar-bottom">
          <div className="profile">
            <div className="avatar">
              {activeDisplayUser
                ? activeDisplayUser.name.slice(0, 2).toUpperCase()
                : 'OF'}
            </div>
            <span>
              <b>{activeDisplayUser ? activeDisplayUser.name : 'Guest Visitor'}</b>
              <small>
                {activeDisplayUser
                  ? activeDisplayUser.role
                  : 'Sign in or shop as guest'}
              </small>
            </span>
          </div>
        </div>
      </aside>

      <main className="main">
        <header className="topbar">
          <button
            type="button"
            className="mobile-menu"
            onClick={() => setMobileNavOpen(true)}
            aria-label="Open menu"
          >
            <Menu size={20} />
          </button>

          <div className="breadcrumb">
            OrderFlow <span>/</span> <b>{tab}</b>
          </div>

          <div className="top-actions">
            <span className="live">
              <i /> {healthText}
            </span>
            {activeDisplayUser && (
              <span className="user-pill">
                <Shield size={13} /> {activeDisplayUser.name}
              </span>
            )}
            <button
              type="button"
              className="icon-btn"
              onClick={refreshCore}
              title="Refresh catalogue"
              aria-label="Refresh catalogue"
            >
              <Activity size={17} />
            </button>
          </div>
        </header>

        <div className="content">
          <div className="page-head">
            <div>
              <div className="eyebrow">ORDERFLOW ENTERPRISE PLATFORM</div>
              <h1>
                {tab === 'Storefront'
                  ? 'Shop & Order Instantly'
                  : tab === 'My Orders'
                  ? 'Order Lookup & Tracking'
                  : tab === 'My Account'
                  ? 'Customer Account'
                  : 'Operations & Analytics'}
              </h1>
              <p className="sub">
                {tab === 'Storefront'
                  ? 'Real-time product availability backed by MySQL and Apache Kafka.'
                  : tab === 'My Orders'
                  ? 'Securely inspect your order status and timeline.'
                  : tab === 'My Account'
                  ? 'Manage your profile and view personal order history.'
                  : 'Monitor revenue, status lifecycle, inventory alerts, and Excel/Sheets reports.'}
              </p>
            </div>
            <div className="head-actions">
              <button
                type="button"
                className="btn secondary"
                onClick={() => setTab('My Orders')}
              >
                <PackageSearch size={16} /> Track Order
              </button>
              <button
                type="button"
                className="btn primary"
                onClick={() => openCheckout()}
              >
                <Plus size={16} /> New Order
              </button>
            </div>
          </div>

          {apiError && <div className="alert error-alert">{apiError}</div>}

          {orderNotice && (
            <div className="alert success-alert order-banner">
              <div>
                <strong>{orderNotice.message}</strong>{' '}
                <span>
                  Save Order ID <code>{orderNotice.orderId}</code> to track your
                  delivery.
                </span>
              </div>
              <div className="banner-actions">
                <button
                  type="button"
                  className="btn secondary"
                  onClick={() => setTab('My Orders')}
                >
                  Track Now
                </button>
                <button
                  type="button"
                  className="close"
                  onClick={() => setOrderNotice(null)}
                >
                  ×
                </button>
              </div>
            </div>
          )}

          {tab === 'Storefront' && (
            <StorefrontView
              products={products}
              loading={loading}
              onSelectProduct={(p) => setSelectedProduct(p)}
              onBuyProduct={(p) => openCheckout(p)}
              onGoMyOrders={() => setTab('My Orders')}
            />
          )}

          {tab === 'My Orders' && (
            <MyOrdersView
              authToken={customerToken}
              customerEmail={customerUser?.email}
            />
          )}

          {tab === 'My Account' && (
            <AccountView
              token={customerToken}
              user={customerUser}
              sessionNotice={customerAuthBanner}
              onAuthSuccess={handleCustomerAuthSuccess}
              onLogout={handleCustomerLogout}
              onSessionExpired={(msg) => clearCustomerSession(msg)}
            />
          )}

          {tab === 'Admin' && (
            <AdminView
              token={adminToken}
              user={adminUser}
              sessionNotice={adminAuthBanner}
              onAdminLogin={handleAdminAuthSuccess}
              onAdminLogout={handleAdminLogout}
              onSessionExpired={(msg) => clearAdminSession(msg)}
            />
          )}

          <footer>
            © 2026 OrderFlow Enterprise{' '}
            <span>
              Real-time commerce &amp; data engineering <ArrowDownRight size={14} />
            </span>
          </footer>
        </div>
      </main>

      {selectedProduct && (
        <div
          className="modal-backdrop"
          onClick={() => setSelectedProduct(null)}
        >
          <section
            className="product-details-modal"
            onClick={(e) => e.stopPropagation()}
          >
            <button
              type="button"
              className="close details-close"
              onClick={() => setSelectedProduct(null)}
            >
              ×
            </button>
            <div className="details-image">
              <img
                src={resolveAssetUrl(selectedProduct.image_url)}
                alt={selectedProduct.name}
                onError={(e) => {
                  if (e.currentTarget.src !== FALLBACK_PRODUCT_IMAGE) {
                    e.currentTarget.src = FALLBACK_PRODUCT_IMAGE;
                  }
                }}
              />
            </div>
            <div className="details-content">
              <span className="tag">{selectedProduct.category}</span>
              <h2>{selectedProduct.name}</h2>
              <p className="details-sku">{selectedProduct.sku}</p>
              <h3 className="details-price">
                {formatMoney(selectedProduct.price)}
              </h3>
              <p>
                {PRODUCT_DETAILS[selectedProduct.sku]?.description ||
                  'Enterprise hardware product.'}
              </p>
              <h3>Product highlights</h3>
              <ul>
                {(PRODUCT_DETAILS[selectedProduct.sku]?.features || []).map(
                  (feature) => (
                    <li key={feature}>{feature}</li>
                  )
                )}
              </ul>
              <p className="details-stock">
                {selectedProduct.stock > 0
                  ? `${selectedProduct.stock} units available`
                  : 'Currently out of stock'}
              </p>
              <button
                type="button"
                className="btn primary details-buy"
                disabled={selectedProduct.stock < 1}
                onClick={() => {
                  const chosen = selectedProduct;
                  setSelectedProduct(null);
                  openCheckout(chosen);
                }}
              >
                Buy Now
              </button>
            </div>
          </section>
        </div>
      )}

      {checkoutOpen && (
        <div
          className="modal-backdrop"
          onClick={() => setCheckoutOpen(false)}
        >
          <form
            className="modal"
            onSubmit={handlePlaceOrder}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="modal-head">
              <div>
                <span className="eyebrow">CHECKOUT</span>
                <h2>Place an Order</h2>
                <p>
                  {customerToken && customerUser && !checkoutAsGuest
                    ? `Signed in as ${customerUser.name} (${customerUser.email})`
                    : 'Guest checkout — no account login required.'}
                </p>
              </div>
              <button
                type="button"
                className="close"
                onClick={() => setCheckoutOpen(false)}
              >
                ×
              </button>
            </div>

            {customerToken && customerUser && (
              <div className="checkout-mode-row">
                <button
                  type="button"
                  className="text-btn"
                  onClick={() => setCheckoutAsGuest((g) => !g)}
                >
                  {checkoutAsGuest
                    ? `Use account (${customerUser.email})`
                    : 'Switch to guest checkout'}
                </button>
              </div>
            )}

            {checkoutError && (
              <div className="alert error-alert">{checkoutError}</div>
            )}

            <label>
              Customer Name
              <input
                required
                minLength={2}
                value={form.customer_name}
                onChange={(e) =>
                  setForm({ ...form, customer_name: e.target.value })
                }
                placeholder="e.g. Aksan Kumar"
              />
            </label>
            <label>
              Customer Email{' '}
              <span className="optional">Recommended for order lookup</span>
              <input
                type="email"
                value={form.customer_email}
                onChange={(e) =>
                  setForm({ ...form, customer_email: e.target.value })
                }
                placeholder="customer@example.com"
              />
            </label>
            <label>
              Mobile Number{' '}
              <span className="optional">Indian +91 or 10 digits for SMS / WhatsApp</span>
              <input
                type="tel"
                value={form.customer_phone}
                onChange={(e) =>
                  setForm({ ...form, customer_phone: e.target.value })
                }
                placeholder="+91 98765 43210"
              />
            </label>
            <div className="consent-group">
              <label className="checkbox-row">
                <input
                  type="checkbox"
                  checked={form.sms_consent}
                  onChange={(e) =>
                    setForm({ ...form, sms_consent: e.target.checked })
                  }
                />
                <span>Receive DLT SMS order updates via MSG91</span>
              </label>
              <label className="checkbox-row">
                <input
                  type="checkbox"
                  checked={form.whatsapp_consent}
                  onChange={(e) =>
                    setForm({ ...form, whatsapp_consent: e.target.checked })
                  }
                />
                <span>Receive order updates on WhatsApp</span>
              </label>
            </div>
            <label>
              Product
              <select
                required
                value={form.product_sku}
                onChange={(e) =>
                  setForm({ ...form, product_sku: e.target.value })
                }
              >
                <option value="">Select a product</option>
                {products.map((p) => (
                  <option
                    key={p.sku}
                    value={p.sku}
                    disabled={p.stock < 1}
                  >
                    {p.name} — {formatMoney(p.price)} ({p.stock} left)
                  </option>
                ))}
              </select>
            </label>
            <label>
              Quantity
              <input
                type="number"
                min={1}
                max={20}
                required
                value={form.quantity}
                onChange={(e) =>
                  setForm({ ...form, quantity: Number(e.target.value) })
                }
              />
            </label>
            <label>
              Delivery Note <span className="optional">Optional</span>
              <input
                type="text"
                maxLength={500}
                value={form.notes}
                onChange={(e) => setForm({ ...form, notes: e.target.value })}
                placeholder="Optional delivery instructions"
              />
            </label>
            <button
              type="submit"
              className="btn primary submit"
              disabled={busy || !products.length}
            >
              {busy ? 'Placing order...' : 'Confirm Order'}
            </button>
          </form>
        </div>
      )}
    </div>
  );
}
