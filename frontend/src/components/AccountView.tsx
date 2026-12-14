import { useEffect, useState } from 'react';
import { LogOut, Package, Save, UserCheck, UserPlus } from 'lucide-react';
import {
  ApiError,
  fetchCustomerOrderDetail,
  fetchCustomerOrders,
  fetchCustomerProfile,
  formatDateTime,
  formatMoney,
  isTokenUsable,
  loginUser,
  registerCustomer,
  updateCustomerProfile,
} from '../api';
import type { AuthUser, OrderRecord } from '../types';
import { OrderTimeline, StatusBadge } from './StatusTimeline';

export function AccountView({
  token,
  user,
  sessionNotice,
  onAuthSuccess,
  onLogout,
  onSessionExpired,
}: {
  token: string | null;
  user: AuthUser | null;
  sessionNotice?: string;
  onAuthSuccess: (token: string, user: AuthUser) => void;
  onLogout: () => void;
  onSessionExpired: (message: string) => void;
}) {
  const [mode, setMode] = useState<'login' | 'register'>('login');
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [phone, setPhone] = useState('');
  const [smsConsent, setSmsConsent] = useState(false);
  const [whatsappConsent, setWhatsappConsent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const [profile, setProfile] = useState<AuthUser | null>(user);
  const [editName, setEditName] = useState(user?.name || '');
  const [editPhone, setEditPhone] = useState(user?.phone || '');
  const [editSmsConsent, setEditSmsConsent] = useState(Boolean(user?.sms_consent));
  const [editWhatsappConsent, setEditWhatsappConsent] = useState(Boolean(user?.whatsapp_consent));
  const [orders, setOrders] = useState<OrderRecord[]>([]);
  const [selectedOrder, setSelectedOrder] = useState<OrderRecord | null>(null);
  const [loadingOrders, setLoadingOrders] = useState(false);

  const hasValidCustomerSession = Boolean(
    token && isTokenUsable(token) && user && user.role === 'CUSTOMER'
  );

  useEffect(() => {
    if (!hasValidCustomerSession || !token) {
      setProfile(null);
      setOrders([]);
      return;
    }
    setLoadingOrders(true);
    setError('');
    Promise.all([fetchCustomerProfile(token), fetchCustomerOrders(token)])
      .then(([prof, ordList]) => {
        setProfile(prof);
        setEditName(prof.name);
        setEditPhone(prof.phone || '');
        setEditSmsConsent(Boolean(prof.sms_consent));
        setEditWhatsappConsent(Boolean(prof.whatsapp_consent));
        setOrders(ordList);
      })
      .catch((err: unknown) => {
        if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
          onSessionExpired('Your session expired or is invalid. Please sign in again.');
          return;
        }
        setError(err instanceof Error ? err.message : 'Failed to load account.');
      })
      .finally(() => setLoadingOrders(false));
  }, [hasValidCustomerSession, token]);

  async function handleAuthSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError('');
    setNotice('');
    setBusy(true);
    try {
      const res =
        mode === 'register'
          ? await registerCustomer({
              name,
              email,
              password,
              phone: phone || undefined,
              sms_consent: smsConsent,
              whatsapp_consent: whatsappConsent,
            })
          : await loginUser(email, password);
      if (res.user.role === 'ADMIN') {
        throw new Error(
          'Administrator accounts cannot be used as customer accounts. Use the Admin Console tab, or register a separate customer account.'
        );
      }
      onAuthSuccess(res.access_token, res.user);
      setPassword('');
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Authentication failed.');
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveProfile(e: React.FormEvent) {
    e.preventDefault();
    if (!token || !isTokenUsable(token)) {
      onSessionExpired('Your session expired. Please sign in again.');
      return;
    }
    setError('');
    setNotice('');
    setBusy(true);
    try {
      const updated = await updateCustomerProfile(token, {
        name: editName,
        phone: editPhone || undefined,
        sms_consent: editSmsConsent,
        whatsapp_consent: editWhatsappConsent,
      });
      setProfile((prev) => (prev ? { ...prev, ...updated } : updated));
      onAuthSuccess(token, updated);
      setNotice('Profile updated successfully.');
    } catch (err: unknown) {
      if (err instanceof ApiError && err.status === 401) {
        onSessionExpired('Your session expired. Please sign in again.');
        return;
      }
      setError(err instanceof Error ? err.message : 'Could not update profile.');
    } finally {
      setBusy(false);
    }
  }

  async function openOrderDetail(orderId: string) {
    if (!token || !isTokenUsable(token)) {
      onSessionExpired('Your session expired. Please sign in again.');
      return;
    }
    try {
      const detail = await fetchCustomerOrderDetail(token, orderId);
      setSelectedOrder(detail);
    } catch (err: unknown) {
      if (err instanceof ApiError && err.status === 401) {
        onSessionExpired('Your session expired. Please sign in again.');
        return;
      }
      setError(err instanceof Error ? err.message : 'Could not load order details.');
    }
  }

  if (!hasValidCustomerSession) {
    return (
      <div className="auth-shell">
        <section className="panel auth-card">
          <div className="auth-tabs">
            <button
              type="button"
              className={`auth-tab ${mode === 'login' ? 'active' : ''}`}
              onClick={() => {
                setMode('login');
                setError('');
              }}
            >
              <UserCheck size={15} /> Sign In
            </button>
            <button
              type="button"
              className={`auth-tab ${mode === 'register' ? 'active' : ''}`}
              onClick={() => {
                setMode('register');
                setError('');
              }}
            >
              <UserPlus size={15} /> Create Account
            </button>
          </div>

          <h3>
            {mode === 'login'
              ? 'Sign in to your OrderFlow account'
              : 'Create a customer account'}
          </h3>
          <p className="muted">
            {mode === 'login'
              ? 'Access your order history, live tracking timelines, and saved profile.'
              : 'Register with your email to link past guest orders and track future deliveries.'}
          </p>

          {(error || sessionNotice) && (
            <div className="alert error-alert">{error || sessionNotice}</div>
          )}

          <form onSubmit={handleAuthSubmit} className="stacked-form">
            {mode === 'register' && (
              <label>
                Full Name
                <input
                  type="text"
                  required
                  minLength={2}
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="e.g. Aksan Kumar"
                />
              </label>
            )}
            <label>
              Email Address
              <input
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="you@example.com"
              />
            </label>
            <label>
              Password
              <input
                type="password"
                required
                minLength={mode === 'register' ? 8 : 1}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder={
                  mode === 'register'
                    ? 'Min 8 chars, include letter & number'
                    : 'Enter your password'
                }
              />
            </label>
            {mode === 'register' && (
              <>
                <label>
                  Phone <span className="optional">Optional (+91 / 10-digit Indian mobile)</span>
                  <input
                    type="tel"
                    value={phone}
                    onChange={(e) => setPhone(e.target.value)}
                    placeholder="+91 98765 43210"
                  />
                </label>
                <div className="consent-group">
                  <label className="checkbox-row">
                    <input
                      type="checkbox"
                      checked={smsConsent}
                      onChange={(e) => setSmsConsent(e.target.checked)}
                    />
                    <span>I consent to SMS order alerts (MSG91 DLT)</span>
                  </label>
                  <label className="checkbox-row">
                    <input
                      type="checkbox"
                      checked={whatsappConsent}
                      onChange={(e) => setWhatsappConsent(e.target.checked)}
                    />
                    <span>I consent to WhatsApp utility order alerts</span>
                  </label>
                </div>
              </>
            )}
            <button type="submit" className="btn primary submit" disabled={busy}>
              {busy
                ? 'Please wait...'
                : mode === 'login'
                ? 'Sign In'
                : 'Create Account'}
            </button>
          </form>
        </section>
      </div>
    );
  }

  return (
    <div className="account-grid">
      <section className="panel">
        <div className="panel-head">
          <div>
            <h3>Customer Profile</h3>
            <p>{profile?.email}</p>
          </div>
          <button type="button" className="btn secondary" onClick={onLogout}>
            <LogOut size={15} /> Sign Out
          </button>
        </div>

        <div className="profile-kpis">
          <div className="mini-kpi">
            <span>Total Orders</span>
            <strong>{profile?.total_orders ?? orders.length}</strong>
          </div>
          <div className="mini-kpi">
            <span>Total Spending</span>
            <strong>{formatMoney(profile?.total_spent ?? 0)}</strong>
          </div>
        </div>

        {error && <div className="alert error-alert">{error}</div>}
        {notice && <div className="alert success-alert">{notice}</div>}

        <form onSubmit={handleSaveProfile} className="stacked-form">
          <label>
            Full Name
            <input
              type="text"
              required
              minLength={2}
              value={editName}
              onChange={(e) => setEditName(e.target.value)}
            />
          </label>
          <label>
            Phone <span className="optional">Normalized to +91</span>
            <input
              type="tel"
              value={editPhone}
              onChange={(e) => setEditPhone(e.target.value)}
              placeholder="+91 98765 43210"
            />
          </label>
          <div className="consent-group">
            <label className="checkbox-row">
              <input
                type="checkbox"
                checked={editSmsConsent}
                onChange={(e) => setEditSmsConsent(e.target.checked)}
              />
              <span>Opt in to SMS order notifications</span>
            </label>
            <label className="checkbox-row">
              <input
                type="checkbox"
                checked={editWhatsappConsent}
                onChange={(e) => setEditWhatsappConsent(e.target.checked)}
              />
              <span>Opt in to WhatsApp order notifications</span>
            </label>
          </div>
          <button type="submit" className="btn primary" disabled={busy}>
            <Save size={15} /> Save Profile
          </button>
        </form>
      </section>

      <section className="panel">
        <div className="panel-head">
          <div>
            <h3>My Order History</h3>
            <p>Click any order to view full details and timeline</p>
          </div>
          <span className="muted">{orders.length} order(s)</span>
        </div>

        {loadingOrders ? (
          <div className="empty">Loading your orders...</div>
        ) : !orders.length ? (
          <div className="empty">
            <Package size={24} />
            <p>You have not placed any orders with this account yet.</p>
          </div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>ORDER ID</th>
                  <th>PRODUCT</th>
                  <th>QTY</th>
                  <th>AMOUNT</th>
                  <th>DATE</th>
                  <th>STATUS</th>
                  <th>ACTION</th>
                </tr>
              </thead>
              <tbody>
                {orders.map((o) => (
                  <tr key={o.order_id}>
                    <td className="order-id">{o.order_id}</td>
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
                        onClick={() => openOrderDetail(o.order_id)}
                      >
                        Track
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {selectedOrder && (
        <div className="modal-backdrop" onClick={() => setSelectedOrder(null)}>
          <div
            className="modal modal-wide"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="modal-head">
              <div>
                <span className="eyebrow">ORDER DETAILS</span>
                <h2>{selectedOrder.order_id}</h2>
                <p>Placed {formatDateTime(selectedOrder.order_time)}</p>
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
                <span>Unit Price</span>
                <strong>{formatMoney(selectedOrder.unit_price)}</strong>
              </div>
              <div className="kv-item">
                <span>Total Amount</span>
                <strong>{formatMoney(selectedOrder.amount)}</strong>
              </div>
            </div>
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
