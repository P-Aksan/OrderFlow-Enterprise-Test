import { useEffect, useState } from 'react';
import {
  AlertTriangle,
  Box,
  Download,
  Lock,
  LogOut,
  Mail,
  MessageSquare,
  RefreshCw,
  Search,
  ShoppingBag,
  Smartphone,
  Users,
  Wallet,
} from 'lucide-react';
import {
  ApiError,
  checkAdminSetupStatus,
  downloadExcelReport,
  fetchAdminAnalytics,
  fetchAdminCustomers,
  fetchAdminNotifications,
  fetchAdminOrderDetail,
  fetchAdminOrders,
  fetchIntegrationsStatus,
  formatDateTime,
  formatMoney,
  isTokenUsable,
  loginUser,
  retryAdminNotification,
  setupAdminAccount,
  testMsg91Integration,
  testSmtpIntegration,
  testWhatsappIntegration,
  triggerGoogleSheetsSync,
  updateAdminOrderStatus,
  updateProductStock,
} from '../api';
import type {
  AdminAnalytics,
  AuthUser,
  CustomerDirectoryRow,
  IntegrationsStatus,
  NotificationStatusRow,
  OrderRecord,
  PaginatedOrders,
} from '../types';
import { OrderTimeline, StatusBadge } from './StatusTimeline';

type AdminSubTab =
  | 'overview'
  | 'orders'
  | 'inventory'
  | 'customers'
  | 'notifications'
  | 'integrations';

export function AdminView({
  token,
  user,
  sessionNotice,
  onAdminLogin,
  onAdminLogout,
  onSessionExpired,
}: {
  token: string | null;
  user: AuthUser | null;
  sessionNotice?: string;
  onAdminLogin: (token: string, user: AuthUser) => void;
  onAdminLogout: () => void;
  onSessionExpired: (message: string) => void;
}) {
  const isAdmin = Boolean(token && isTokenUsable(token) && user?.role === 'ADMIN');

  const [adminConfigured, setAdminConfigured] = useState<boolean | null>(null);
  const [authName, setAuthName] = useState('Operations Admin');
  const [authEmail, setAuthEmail] = useState('');
  const [authPassword, setAuthPassword] = useState('');
  const [authBusy, setAuthBusy] = useState(false);
  const [authError, setAuthError] = useState('');

  const [subTab, setSubTab] = useState<AdminSubTab>('overview');
  const [analytics, setAnalytics] = useState<AdminAnalytics | null>(null);
  const [ordersPage, setOrdersPage] = useState<PaginatedOrders | null>(null);
  const [customers, setCustomers] = useState<CustomerDirectoryRow[]>([]);
  const [integrations, setIntegrations] = useState<IntegrationsStatus | null>(null);
  const [notifications, setNotifications] = useState<NotificationStatusRow[]>([]);
  const [testSmsPhone, setTestSmsPhone] = useState('');
  const [testWaPhone, setTestWaPhone] = useState('');

  const [search, setSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [dateFrom, setDateFrom] = useState('');
  const [dateTo, setDateTo] = useState('');
  const [page, setPage] = useState(1);

  const [selectedOrder, setSelectedOrder] = useState<OrderRecord | null>(null);
  const [nextStatus, setNextStatus] = useState('');
  const [statusNote, setStatusNote] = useState('');
  const [stockDrafts, setStockDrafts] = useState<Record<string, number>>({});
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState('');
  const [err, setErr] = useState('');

  useEffect(() => {
    if (!isAdmin) {
      checkAdminSetupStatus()
        .then((res) => setAdminConfigured(res.admin_configured))
        .catch(() => setAdminConfigured(true));
    }
  }, [isAdmin]);

  async function loadAllAdminData() {
    if (!token || !isAdmin) return;
    setErr('');
    try {
      const [ana, ord, cust, integ, notif] = await Promise.all([
        fetchAdminAnalytics(token, {
          date_from: dateFrom || undefined,
          date_to: dateTo || undefined,
        }),
        fetchAdminOrders(token, {
          search: search || undefined,
          status: statusFilter || undefined,
          date_from: dateFrom || undefined,
          date_to: dateTo || undefined,
          page,
          page_size: 10,
        }),
        fetchAdminCustomers(token),
        fetchIntegrationsStatus(token),
        fetchAdminNotifications(token, { limit: 50 }),
      ]);
      setAnalytics(ana);
      setOrdersPage(ord);
      setCustomers(cust);
      setIntegrations(integ);
      setNotifications(notif);
      const drafts: Record<string, number> = {};
      ana.inventory.forEach((p) => {
        drafts[p.sku] = p.stock;
      });
      setStockDrafts(drafts);
    } catch (e: unknown) {
      if (e instanceof ApiError && (e.status === 401 || e.status === 403)) {
        onSessionExpired('Your admin session expired or is invalid. Please sign in again.');
        return;
      }
      setErr(e instanceof Error ? e.message : 'Failed to load admin data.');
    }
  }

  useEffect(() => {
    if (isAdmin) {
      loadAllAdminData();
    }
  }, [isAdmin, page, statusFilter]);

  async function handleAdminAuth(e: React.FormEvent) {
    e.preventDefault();
    setAuthError('');
    setAuthBusy(true);
    try {
      const res =
        adminConfigured === false
          ? await setupAdminAccount({
              name: authName,
              email: authEmail,
              password: authPassword,
            })
          : await loginUser(authEmail, authPassword);
      if (res.user.role !== 'ADMIN') {
        throw new Error('This account does not have administrator privileges.');
      }
      onAdminLogin(res.access_token, res.user);
      setAuthPassword('');
    } catch (e: unknown) {
      setAuthError(e instanceof Error ? e.message : 'Admin sign-in failed.');
    } finally {
      setAuthBusy(false);
    }
  }

  async function openOrderModal(orderId: string) {
    if (!token) return;
    try {
      const detail = await fetchAdminOrderDetail(token, orderId);
      setSelectedOrder(detail);
      setNextStatus(detail.allowed_next_statuses?.[0] || '');
      setStatusNote('');
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : 'Failed to open order detail.');
    }
  }

  async function handleStatusSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!token || !selectedOrder || !nextStatus) return;
    setBusy(true);
    setErr('');
    setMsg('');
    try {
      const res = await updateAdminOrderStatus(
        token,
        selectedOrder.order_id,
        nextStatus,
        statusNote
      );
      setSelectedOrder(res.order);
      setNextStatus(res.order.allowed_next_statuses?.[0] || '');
      setStatusNote('');
      setMsg(res.message);
      await loadAllAdminData();
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : 'Status update failed.');
    } finally {
      setBusy(false);
    }
  }

  async function handleStockSave(sku: string) {
    if (!token) return;
    setBusy(true);
    setErr('');
    setMsg('');
    try {
      const res = await updateProductStock(token, sku, Number(stockDrafts[sku] ?? 0));
      setMsg(`Updated stock for ${res.name} to ${res.stock} units.`);
      await loadAllAdminData();
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : 'Could not update stock.');
    } finally {
      setBusy(false);
    }
  }

  async function handleExcelDownload() {
    if (!token) return;
    try {
      await downloadExcelReport(token);
      setMsg('Excel report downloaded successfully.');
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : 'Excel export failed.');
    }
  }

  async function handleSheetsSync() {
    if (!token) return;
    setBusy(true);
    setErr('');
    setMsg('');
    try {
      const res = await triggerGoogleSheetsSync(token);
      if (res.status === 'SUCCESS') {
        setMsg(res.message);
      } else {
        setErr(`${res.status}: ${res.message}`);
      }
      await loadAllAdminData();
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : 'Google Sheets sync failed.');
    } finally {
      setBusy(false);
    }
  }

  async function handleSmtpTest() {
    if (!token) return;
    setBusy(true);
    setErr('');
    setMsg('');
    try {
      const res = await testSmtpIntegration(token);
      if (res.sent) {
        setMsg(res.message);
      } else {
        setErr(`${res.status}: ${res.message}`);
      }
      await loadAllAdminData();
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : 'SMTP test failed.');
    } finally {
      setBusy(false);
    }
  }

  async function handleMsg91Test() {
    if (!token) return;
    if (!testSmsPhone.trim()) {
      setErr('Enter a test Indian mobile number (+91...) for MSG91 SMS test.');
      return;
    }
    setBusy(true);
    setErr('');
    setMsg('');
    try {
      const res = await testMsg91Integration(token, testSmsPhone.trim());
      if (res.accepted) {
        setMsg(`MSG91 ${res.status}: ${res.message} (ID: ${res.provider_message_id || 'n/a'})`);
      } else {
        setErr(`MSG91 ${res.status}: ${res.message}`);
      }
      await loadAllAdminData();
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : 'MSG91 SMS test failed.');
    } finally {
      setBusy(false);
    }
  }

  async function handleWhatsappTest() {
    if (!token) return;
    if (!testWaPhone.trim()) {
      setErr('Enter a test Indian mobile number (+91...) for WhatsApp test.');
      return;
    }
    setBusy(true);
    setErr('');
    setMsg('');
    try {
      const res = await testWhatsappIntegration(token, testWaPhone.trim());
      if (res.accepted) {
        setMsg(`WhatsApp ${res.status}: ${res.message} (ID: ${res.provider_message_id || 'n/a'})`);
      } else {
        setErr(`WhatsApp ${res.status}: ${res.message}`);
      }
      await loadAllAdminData();
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : 'WhatsApp test failed.');
    } finally {
      setBusy(false);
    }
  }

  async function handleNotificationRetry(
    orderId: string,
    channel: 'SMS' | 'WHATSAPP' | 'EMAIL' | 'ALL'
  ) {
    if (!token) return;
    setBusy(true);
    setErr('');
    setMsg('');
    try {
      const res = await retryAdminNotification(token, orderId, channel);
      const summary = Object.entries(res.results)
        .map(([k, v]) => `${k}: ${v}`)
        .join(', ');
      setMsg(`Retry processed for ${orderId} (${summary}).`);
      await loadAllAdminData();
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : 'Notification retry failed.');
    } finally {
      setBusy(false);
    }
  }

  if (!isAdmin) {
    return (
      <div className="auth-shell">
        <section className="panel auth-card">
          <div className="admin-lock-badge">
            <Lock size={18} />
          </div>
          <h3>
            {adminConfigured === false
              ? 'Initial Admin Account Setup'
              : 'Administrator Sign In'}
          </h3>
          <p className="muted">
            {adminConfigured === false
              ? 'No administrator exists yet. Create the primary admin account to unlock order management, analytics, and Excel exports.'
              : 'Sign in with an administrator account to manage orders, inventory, and integrations.'}
          </p>
          {(authError || sessionNotice) && (
            <div className="alert error-alert">{authError || sessionNotice}</div>
          )}
          <form onSubmit={handleAdminAuth} className="stacked-form">
            {adminConfigured === false && (
              <label>
                Admin Name
                <input
                  type="text"
                  required
                  value={authName}
                  onChange={(e) => setAuthName(e.target.value)}
                />
              </label>
            )}
            <label>
              Admin Email
              <input
                type="email"
                required
                value={authEmail}
                onChange={(e) => setAuthEmail(e.target.value)}
                placeholder="admin@orderflow.com"
              />
            </label>
            <label>
              Password
              <input
                type="password"
                required
                minLength={adminConfigured === false ? 8 : 1}
                value={authPassword}
                onChange={(e) => setAuthPassword(e.target.value)}
                placeholder="Enter admin password"
              />
            </label>
            <button type="submit" className="btn primary submit" disabled={authBusy}>
              {authBusy
                ? 'Authenticating...'
                : adminConfigured === false
                ? 'Create Admin & Enter Dashboard'
                : 'Sign In to Admin Dashboard'}
            </button>
          </form>
        </section>
      </div>
    );
  }

  const maxProdRevenue = Math.max(
    ...(analytics?.products.map((p) => p.revenue) || [1]),
    1
  );

  return (
    <div className="admin-stack">
      <div className="admin-toolbar">
        <div className="subtab-bar">
          {(
            [
              ['overview', 'Overview & Analytics'],
              ['orders', 'Orders & Tracking'],
              ['inventory', 'Inventory'],
              ['customers', 'Customers'],
              ['notifications', 'Notifications'],
              ['integrations', 'Integrations & Reports'],
            ] as const
          ).map(([id, label]) => (
            <button
              key={id}
              type="button"
              className={`subtab-btn ${subTab === id ? 'active' : ''}`}
              onClick={() => setSubTab(id)}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="toolbar-actions">
          <button type="button" className="btn secondary" onClick={loadAllAdminData}>
            <RefreshCw size={15} /> Refresh
          </button>
          <button type="button" className="btn primary" onClick={handleExcelDownload}>
            <Download size={15} /> Export Excel
          </button>
          <button type="button" className="btn secondary" onClick={onAdminLogout}>
            <LogOut size={15} /> Sign Out
          </button>
        </div>
      </div>

      {msg && <div className="alert success-alert">{msg}</div>}
      {err && <div className="alert error-alert">{err}</div>}

      {subTab === 'overview' && analytics && (
        <>
          <div className="filter-bar panel">
            <label>
              From Date
              <input
                type="date"
                value={dateFrom}
                onChange={(e) => setDateFrom(e.target.value)}
              />
            </label>
            <label>
              To Date
              <input
                type="date"
                value={dateTo}
                onChange={(e) => setDateTo(e.target.value)}
              />
            </label>
            <button
              type="button"
              className="btn primary"
              onClick={() => {
                setPage(1);
                loadAllAdminData();
              }}
            >
              Apply Filter
            </button>
            {(dateFrom || dateTo) && (
              <button
                type="button"
                className="btn secondary"
                onClick={() => {
                  setDateFrom('');
                  setDateTo('');
                }}
              >
                Clear
              </button>
            )}
          </div>

          {analytics.low_stock_alerts.length > 0 && (
            <div className="alert mode-dev">
              <AlertTriangle size={16} />
              <div>
                <strong>Low Stock Alert:</strong>{' '}
                {analytics.low_stock_alerts
                  .map((i) => `${i.name} (${i.stock} left)`)
                  .join(', ')}
              </div>
            </div>
          )}

          <div className="stats">
            <div className="stat-card">
              <div className="stat-top">
                <span>Total orders</span>
                <div className="stat-icon purple">
                  <ShoppingBag size={17} />
                </div>
              </div>
              <strong>{analytics.total_orders.toLocaleString()}</strong>
              <div className="stat-foot">Real MySQL records</div>
            </div>
            <div className="stat-card">
              <div className="stat-top">
                <span>Total revenue</span>
                <div className="stat-icon blue">
                  <Wallet size={17} />
                </div>
              </div>
              <strong>{formatMoney(analytics.total_revenue)}</strong>
              <div className="stat-foot">Excludes cancelled orders</div>
            </div>
            <div className="stat-card">
              <div className="stat-top">
                <span>Total customers</span>
                <div className="stat-icon orange">
                  <Users size={17} />
                </div>
              </div>
              <strong>{analytics.total_customers.toLocaleString()}</strong>
              <div className="stat-foot">Registered &amp; guest buyers</div>
            </div>
            <div className="stat-card">
              <div className="stat-top">
                <span>Active products</span>
                <div className="stat-icon green">
                  <Box size={17} />
                </div>
              </div>
              <strong>{analytics.total_products}</strong>
              <div className="stat-foot">
                {analytics.low_stock_alerts.length} low-stock item(s)
              </div>
            </div>
          </div>

          <div className="dashboard-grid">
            <section className="panel">
              <div className="panel-head">
                <div>
                  <h3>Product-Wise Revenue</h3>
                  <p>Contribution across active products</p>
                </div>
              </div>
              {analytics.products.length ? (
                <div className="bars">
                  {analytics.products.map((p) => (
                    <div className="bar-row" key={p.product}>
                      <div className="bar-label">
                        <span>
                          {p.product} ({p.units} units)
                        </span>
                        <b>{formatMoney(p.revenue)}</b>
                      </div>
                      <div className="bar-track">
                        <div
                          className="bar-fill"
                          style={{
                            width: `${Math.max(4, (p.revenue / maxProdRevenue) * 100)}%`,
                          }}
                        />
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <div className="empty">No product sales in selected range.</div>
              )}
            </section>

            <section className="panel">
              <div className="panel-head">
                <div>
                  <h3>Order Status Distribution</h3>
                  <p>Live workflow breakdown</p>
                </div>
              </div>
              <div className="status-dist-grid">
                {analytics.status_distribution.map((item) => (
                  <div key={item.status} className="dist-item">
                    <StatusBadge status={item.status} />
                    <strong>{item.count}</strong>
                  </div>
                ))}
              </div>

              <div className="trend-mini">
                <h4>Daily Sales Trends</h4>
                {analytics.sales_trends.length ? (
                  <table>
                    <thead>
                      <tr>
                        <th>DATE</th>
                        <th>ORDERS</th>
                        <th>REVENUE</th>
                      </tr>
                    </thead>
                    <tbody>
                      {analytics.sales_trends.slice(-7).map((d) => (
                        <tr key={d.date}>
                          <td>{d.date}</td>
                          <td>{d.orders}</td>
                          <td className="amount">{formatMoney(d.revenue)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                ) : (
                  <p className="muted">No trend data yet.</p>
                )}
              </div>
            </section>
          </div>
        </>
      )}

      {(subTab === 'orders' || subTab === 'overview') && ordersPage && (
        <section className="panel">
          <div className="panel-head">
            <div>
              <h3>Order Management &amp; Tracking</h3>
              <p>Search, filter, inspect timeline, and update order status</p>
            </div>
            <span className="muted">{ordersPage.total} matching order(s)</span>
          </div>

          <div className="table-tools wrap-tools">
            <div className="search">
              <Search size={15} />
              <input
                placeholder="Search Order ID, customer, email, product..."
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    setPage(1);
                    loadAllAdminData();
                  }
                }}
              />
            </div>
            <select
              className="filter-select"
              value={statusFilter}
              onChange={(e) => {
                setStatusFilter(e.target.value);
                setPage(1);
              }}
            >
              <option value="">All Statuses</option>
              {ordersPage.allowed_statuses.map((st) => (
                <option key={st} value={st}>
                  {st}
                </option>
              ))}
            </select>
            <button
              type="button"
              className="btn secondary"
              onClick={() => {
                setPage(1);
                loadAllAdminData();
              }}
            >
              Search
            </button>
          </div>

          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>ORDER ID</th>
                  <th>CUSTOMER</th>
                  <th>EMAIL</th>
                  <th>PRODUCT</th>
                  <th>QTY</th>
                  <th>AMOUNT</th>
                  <th>DATE</th>
                  <th>STATUS</th>
                  <th>MANAGE</th>
                </tr>
              </thead>
              <tbody>
                {ordersPage.items.map((o) => (
                  <tr key={o.order_id}>
                    <td className="order-id">{o.order_id}</td>
                    <td>
                      <b>{o.customer_name}</b>
                    </td>
                    <td>{o.customer_email || 'Guest'}</td>
                    <td>{o.product_name}</td>
                    <td>{o.quantity}</td>
                    <td className="amount">{formatMoney(o.amount)}</td>
                    <td>{formatDateTime(o.order_time)}</td>
                    <td>
                      <StatusBadge status={o.status} />
                    </td>
                    <td>
                      <button
                        type="button"
                        className="text-btn"
                        onClick={() => openOrderModal(o.order_id)}
                      >
                        Manage
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!ordersPage.items.length && (
              <div className="empty">No orders match the current filters.</div>
            )}
          </div>

          <div className="pagination-bar">
            <span className="muted">
              Page {ordersPage.page} of {ordersPage.total_pages}
            </span>
            <div className="pagination-btns">
              <button
                type="button"
                className="btn secondary"
                disabled={page <= 1}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
              >
                Previous
              </button>
              <button
                type="button"
                className="btn secondary"
                disabled={page >= ordersPage.total_pages}
                onClick={() => setPage((p) => p + 1)}
              >
                Next
              </button>
            </div>
          </div>
        </section>
      )}

      {subTab === 'inventory' && analytics && (
        <section className="panel">
          <div className="panel-head">
            <div>
              <h3>Inventory &amp; Low-Stock Alerts</h3>
              <p>Low-stock threshold: {analytics.low_stock_threshold} units</p>
            </div>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>SKU</th>
                  <th>PRODUCT</th>
                  <th>CATEGORY</th>
                  <th>PRICE</th>
                  <th>STOCK</th>
                  <th>HEALTH</th>
                  <th>UPDATE STOCK</th>
                </tr>
              </thead>
              <tbody>
                {analytics.inventory.map((item) => (
                  <tr key={item.sku}>
                    <td className="order-id">{item.sku}</td>
                    <td>
                      <b>{item.name}</b>
                    </td>
                    <td>{item.category}</td>
                    <td className="amount">{formatMoney(item.price)}</td>
                    <td>{item.stock}</td>
                    <td>
                      {item.low_stock ? (
                        <span className="status-badge status-cancelled">LOW STOCK</span>
                      ) : (
                        <span className="status-badge status-delivered">HEALTHY</span>
                      )}
                    </td>
                    <td>
                      <div className="inline-stock-edit">
                        <input
                          type="number"
                          min={0}
                          value={stockDrafts[item.sku] ?? item.stock}
                          onChange={(e) =>
                            setStockDrafts((prev) => ({
                              ...prev,
                              [item.sku]: Number(e.target.value),
                            }))
                          }
                        />
                        <button
                          type="button"
                          className="btn secondary"
                          disabled={busy}
                          onClick={() => handleStockSave(item.sku)}
                        >
                          Save
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {subTab === 'customers' && (
        <section className="panel">
          <div className="panel-head">
            <div>
              <h3>Customer Directory</h3>
              <p>Real MySQL customer records and lifetime spend</p>
            </div>
            <span className="muted">{customers.length} customer(s)</span>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>ID</th>
                  <th>NAME</th>
                  <th>EMAIL</th>
                  <th>ACCOUNT TYPE</th>
                  <th>TOTAL ORDERS</th>
                  <th>TOTAL SPENDING</th>
                </tr>
              </thead>
              <tbody>
                {customers.map((c) => (
                  <tr key={c.id}>
                    <td>#{c.id}</td>
                    <td>
                      <b>{c.name}</b>
                    </td>
                    <td>{c.email || '—'}</td>
                    <td>{c.registered ? 'Registered' : 'Guest Checkout'}</td>
                    <td>{c.total_orders}</td>
                    <td className="amount">{formatMoney(c.total_spending)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {subTab === 'notifications' && (
        <section className="panel">
          <div className="panel-head">
            <div>
              <h3>Customer Notification Delivery</h3>
              <p>
                Separate tracking for MSG91 DLT SMS, Meta WhatsApp Cloud API, and Gmail SMTP
              </p>
            </div>
            <span className="muted">{notifications.length} order(s)</span>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>ORDER ID</th>
                  <th>CUSTOMER</th>
                  <th>MOBILE (MASKED)</th>
                  <th>SMS (MSG91)</th>
                  <th>WHATSAPP (META)</th>
                  <th>EMAIL (SMTP)</th>
                  <th>ATTEMPTS</th>
                  <th>TIMESTAMPS</th>
                  <th>LAST ERROR</th>
                  <th>RETRY</th>
                </tr>
              </thead>
              <tbody>
                {notifications.map((n) => {
                  const canRetrySms =
                    n.sms_consent &&
                    (n.sms_status === 'FAILED_PERMANENT' || n.sms_status === 'NOT_CONFIGURED');
                  const canRetryWa =
                    n.whatsapp_consent &&
                    (n.whatsapp_status === 'FAILED_PERMANENT' ||
                      n.whatsapp_status === 'NOT_CONFIGURED');
                  const canRetryEmail =
                    n.email_status === 'FAILED_PERMANENT' || n.email_status === 'NOT_CONFIGURED';
                  const canRetryAny = canRetrySms || canRetryWa || canRetryEmail;
                  return (
                    <tr key={n.order_id}>
                      <td className="order-id">{n.order_id}</td>
                      <td>
                        <b>{n.customer_name}</b>
                      </td>
                      <td className="mono">{n.mobile_masked}</td>
                      <td>
                        <span className={`notif-badge notif-${n.sms_status.toLowerCase()}`}>
                          {n.sms_status}
                        </span>
                      </td>
                      <td>
                        <span className={`notif-badge notif-${n.whatsapp_status.toLowerCase()}`}>
                          {n.whatsapp_status}
                        </span>
                      </td>
                      <td>
                        <span className={`notif-badge notif-${n.email_status.toLowerCase()}`}>
                          {n.email_status}
                        </span>
                      </td>
                      <td>{n.attempts}</td>
                      <td className="small-note">
                        {n.sms_delivered_at
                          ? `SMS Del: ${formatDateTime(n.sms_delivered_at)}`
                          : n.sms_sent_at
                          ? `SMS Sent: ${formatDateTime(n.sms_sent_at)}`
                          : n.sms_accepted_at
                          ? `SMS Acc: ${formatDateTime(n.sms_accepted_at)}`
                          : ''}
                        {n.whatsapp_delivered_at
                          ? ` WA Del: ${formatDateTime(n.whatsapp_delivered_at)}`
                          : n.whatsapp_sent_at
                          ? ` WA Sent: ${formatDateTime(n.whatsapp_sent_at)}`
                          : n.whatsapp_accepted_at
                          ? ` WA Acc: ${formatDateTime(n.whatsapp_accepted_at)}`
                          : ''}
                        {n.email_sent_at ? ` Mail: ${formatDateTime(n.email_sent_at)}` : ''}
                        {!n.sms_delivered_at &&
                          !n.sms_sent_at &&
                          !n.sms_accepted_at &&
                          !n.whatsapp_delivered_at &&
                          !n.whatsapp_sent_at &&
                          !n.whatsapp_accepted_at &&
                          !n.email_sent_at &&
                          '—'}
                      </td>
                      <td className="small-note">{n.last_error || '—'}</td>
                      <td>
                        {canRetryAny ? (
                          <button
                            type="button"
                            className="btn secondary compact-btn"
                            disabled={busy}
                            onClick={() => handleNotificationRetry(n.order_id, 'ALL')}
                          >
                            Retry Failed
                          </button>
                        ) : (
                          <span className="muted">—</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            {!notifications.length && (
              <div className="empty">No order notification records yet.</div>
            )}
          </div>
        </section>
      )}

      {subTab === 'integrations' && integrations && (
        <div className="integrations-stack">
          <div className="integrations-grid">
            <section className="panel">
              <h3>SMTP Email Service</h3>
              <p className="muted">
                Status: <strong>{integrations.smtp.status}</strong>
              </p>
              <p className="small-note">
                {integrations.smtp.configured
                  ? `Connected to ${integrations.smtp.host}:${integrations.smtp.port}`
                  : integrations.smtp.message}
              </p>
              <button
                type="button"
                className="btn secondary"
                disabled={busy}
                onClick={handleSmtpTest}
              >
                <Mail size={15} /> Send Test Email
              </button>
            </section>

            <section className="panel">
              <h3>Google Sheets Sync</h3>
              <p className="muted">
                Status: <strong>{integrations.google_sheets.status}</strong>
              </p>
              <p className="small-note">
                {integrations.google_sheets.configured
                  ? `Spreadsheet ID: ${integrations.google_sheets.spreadsheet_id}`
                  : integrations.google_sheets.message}
              </p>
              <button
                type="button"
                className="btn secondary"
                disabled={busy}
                onClick={handleSheetsSync}
              >
                Sync Now
              </button>
            </section>

            <section className="panel">
              <h3>Apache Kafka &amp; Excel</h3>
              <p className="muted">
                Topic: <strong>{integrations.kafka.topic}</strong> (3 partitions)
              </p>
              <p className="small-note">
                Consumer group: {integrations.kafka.consumer_group}
              </p>
              <button
                type="button"
                className="btn primary"
                onClick={handleExcelDownload}
              >
                <Download size={15} /> Download Excel Report
              </button>
            </section>

            <section className="panel">
              <h3>SMS Notifications (MSG91 DLT)</h3>
              <p className="muted">
                Status: <strong>{integrations.msg91?.status || 'NOT_CONFIGURED'}</strong>
              </p>
              <p className="small-note">
                {integrations.msg91?.configured
                  ? `Sender ${integrations.msg91.sender_id} · Template ${integrations.msg91.dlt_template_id}`
                  : `Missing: ${(integrations.msg91?.missing_fields || ['MSG91 credentials']).join(', ')}`}
              </p>
              <div className="inline-stock-edit">
                <input
                  type="tel"
                  value={testSmsPhone}
                  onChange={(e) => setTestSmsPhone(e.target.value)}
                  placeholder="+91 98765 43210"
                />
                <button
                  type="button"
                  className="btn secondary"
                  disabled={busy}
                  onClick={handleMsg91Test}
                >
                  <Smartphone size={15} /> Test SMS
                </button>
              </div>
            </section>

            <section className="panel">
              <h3>WhatsApp (Meta Cloud API)</h3>
              <p className="muted">
                Status: <strong>{integrations.whatsapp?.status || 'NOT_CONFIGURED'}</strong>
              </p>
              <p className="small-note">
                {integrations.whatsapp?.configured
                  ? `Template: ${integrations.whatsapp.template_name} (${integrations.whatsapp.api_version})`
                  : `Missing: ${(integrations.whatsapp?.missing_fields || ['WhatsApp Cloud API credentials']).join(', ')}`}
              </p>
              <div className="inline-stock-edit">
                <input
                  type="tel"
                  value={testWaPhone}
                  onChange={(e) => setTestWaPhone(e.target.value)}
                  placeholder="+91 98765 43210"
                />
                <button
                  type="button"
                  className="btn secondary"
                  disabled={busy}
                  onClick={handleWhatsappTest}
                >
                  <MessageSquare size={15} /> Test WhatsApp
                </button>
              </div>
            </section>
          </div>

          <section className="panel">
            <h3>Integration Activity Logs</h3>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>TIME</th>
                    <th>INTEGRATION</th>
                    <th>REFERENCE</th>
                    <th>STATUS</th>
                    <th>MESSAGE</th>
                  </tr>
                </thead>
                <tbody>
                  {integrations.logs.map((l) => (
                    <tr key={l.id}>
                      <td>{formatDateTime(l.created_at)}</td>
                      <td>{l.integration}</td>
                      <td className="order-id">{l.reference_id || '—'}</td>
                      <td>{l.status}</td>
                      <td>{l.message}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {!integrations.logs.length && (
                <div className="empty">No integration logs recorded yet.</div>
              )}
            </div>
          </section>
        </div>
      )}

      {selectedOrder && (
        <div className="modal-backdrop" onClick={() => setSelectedOrder(null)}>
          <div
            className="modal modal-wide"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="modal-head">
              <div>
                <span className="eyebrow">MANAGE ORDER</span>
                <h2>{selectedOrder.order_id}</h2>
                <p>
                  {selectedOrder.customer_name} (
                  {selectedOrder.customer_email || 'Guest'})
                </p>
              </div>
              <button
                type="button"
                className="close"
                onClick={() => setSelectedOrder(null)}
              >
                ×
              </button>
            </div>

            <div className="detail-kv-grid">
              <div className="kv-item">
                <span>Product</span>
                <strong>{selectedOrder.product_name}</strong>
              </div>
              <div className="kv-item">
                <span>Quantity</span>
                <strong>{selectedOrder.quantity}</strong>
              </div>
              <div className="kv-item">
                <span>Total Amount</span>
                <strong>{formatMoney(selectedOrder.amount)}</strong>
              </div>
              <div className="kv-item">
                <span>Current Status</span>
                <StatusBadge status={selectedOrder.status} />
              </div>
            </div>

            {(selectedOrder.allowed_next_statuses?.length || 0) > 0 ? (
              <form onSubmit={handleStatusSubmit} className="status-update-form">
                <h4>Update Order Status</h4>
                <div className="form-grid-2">
                  <label>
                    Next Status
                    <select
                      value={nextStatus}
                      onChange={(e) => setNextStatus(e.target.value)}
                      required
                    >
                      {selectedOrder.allowed_next_statuses?.map((st) => (
                        <option key={st} value={st}>
                          {st}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    Status Note <span className="optional">Optional</span>
                    <input
                      type="text"
                      value={statusNote}
                      onChange={(e) => setStatusNote(e.target.value)}
                      placeholder="e.g. Packed and handed to courier"
                    />
                  </label>
                </div>
                <button type="submit" className="btn primary" disabled={busy}>
                  {busy ? 'Updating...' : 'Save Status Update'}
                </button>
              </form>
            ) : (
              <div className="alert mode-dev">
                This order is in a terminal state ({selectedOrder.status}) and cannot
                transition further.
              </div>
            )}

            <OrderTimeline
              currentStatus={selectedOrder.status}
              timeline={selectedOrder.timeline || []}
            />
          </div>
        </div>
      )}
    </div>
  );
}
