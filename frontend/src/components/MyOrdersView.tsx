import { useEffect, useState } from 'react';
import { AlertTriangle, KeyRound, Search, ShieldCheck } from 'lucide-react';
import {
  fetchMyOrdersMode,
  formatDateTime,
  formatMoney,
  isTokenUsable,
  lookupMyOrder,
  requestOrderOtp,
  verifyOrderOtp,
} from '../api';
import type { MyOrderLookupResult } from '../types';
import { OrderTimeline, StatusBadge } from './StatusTimeline';

export function MyOrdersView({
  authToken,
  customerEmail,
}: {
  authToken?: string | null;
  customerEmail?: string | null;
}) {
  const [orderId, setOrderId] = useState('');
  const [email, setEmail] = useState('');
  const [otpCode, setOtpCode] = useState('');
  const [otpStep, setOtpStep] = useState<'idle' | 'sent'>('idle');
  const [modeInfo, setModeInfo] = useState<{
    otp_active: boolean;
    security_mode: string;
    message: string;
  } | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [result, setResult] = useState<MyOrderLookupResult | null>(null);

  useEffect(() => {
    fetchMyOrdersMode()
      .then(setModeInfo)
      .catch(() => {
        setModeInfo({
          otp_active: false,
          security_mode: 'development_only_no_smtp',
          message:
            'Could not verify OTP configuration; defaulting to standard lookup.',
        });
      });
  }, []);

  async function handleLookup(e: React.FormEvent) {
    e.preventDefault();
    setError('');
    setNotice('');
    setResult(null);

    const cleanId = orderId.trim().toUpperCase();
    const cleanEmail = email.trim().toLowerCase();
    if (!cleanId || !cleanEmail) {
      setError('Please enter both your Order ID and email address.');
      return;
    }

    const signedInMatchingCustomer = Boolean(
      authToken &&
        isTokenUsable(authToken) &&
        customerEmail &&
        customerEmail.trim().toLowerCase() === cleanEmail
    );

    setLoading(true);
    try {
      if (modeInfo?.otp_active && !signedInMatchingCustomer) {
        if (otpStep === 'idle') {
          const otpRes = await requestOrderOtp(cleanId, cleanEmail);
          setOtpStep('sent');
          setNotice(otpRes.message);
          return;
        }
        const ver = await verifyOrderOtp(cleanId, cleanEmail, otpCode.trim());
        const order = await lookupMyOrder(cleanId, cleanEmail, ver.otp_token, null);
        setResult(order);
        setOtpStep('idle');
        setOtpCode('');
        setNotice('Order verified and retrieved successfully.');
      } else {
        const order = await lookupMyOrder(
          cleanId,
          cleanEmail,
          null,
          signedInMatchingCustomer ? authToken : null
        );
        setResult(order);
        setNotice('Order details retrieved.');
      }
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Order lookup failed.');
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="my-orders-layout">
      <section className="panel lookup-panel">
        <div className="panel-head">
          <div>
            <h3>Track &amp; Look Up Your Order</h3>
            <p>
              Enter the Order ID and email address used at checkout to inspect your
              order status and delivery timeline.
            </p>
          </div>
        </div>

        {modeInfo && (
          <div
            className={`mode-banner ${
              modeInfo.otp_active ? 'mode-secure' : 'mode-dev'
            }`}
          >
            {modeInfo.otp_active ? (
              <ShieldCheck size={16} />
            ) : (
              <AlertTriangle size={16} />
            )}
            <div>
              <strong>
                {modeInfo.otp_active
                  ? 'Email OTP Security Active'
                  : 'Development-Only Lookup Mode'}
              </strong>
              <span>{modeInfo.message}</span>
            </div>
          </div>
        )}

        <form className="lookup-form" onSubmit={handleLookup}>
          <div className="form-grid-2">
            <label>
              Order ID
              <input
                type="text"
                required
                value={orderId}
                onChange={(e) => {
                  setOrderId(e.target.value);
                  setOtpStep('idle');
                }}
                placeholder="e.g. OF-51B1D8D1D211"
                autoComplete="off"
              />
            </label>
            <label>
              Checkout Email Address
              <input
                type="email"
                required
                value={email}
                onChange={(e) => {
                  setEmail(e.target.value);
                  setOtpStep('idle');
                }}
                placeholder="you@example.com"
                autoComplete="email"
              />
            </label>
          </div>

          {modeInfo?.otp_active && otpStep === 'sent' && (
            <label className="otp-input-wrap">
              <span>
                <KeyRound size={14} /> 6-Digit Email Verification Code
              </span>
              <input
                type="text"
                required
                maxLength={6}
                pattern="\d{6}"
                value={otpCode}
                onChange={(e) => setOtpCode(e.target.value)}
                placeholder="Enter 6-digit OTP"
              />
            </label>
          )}

          <div className="form-actions-row">
            <button type="submit" className="btn primary" disabled={loading}>
              <Search size={15} />
              {loading
                ? 'Checking...'
                : modeInfo?.otp_active && otpStep === 'idle'
                ? 'Send Verification Code'
                : modeInfo?.otp_active && otpStep === 'sent'
                ? 'Verify OTP & View Order'
                : 'Find My Order'}
            </button>
            {otpStep === 'sent' && (
              <button
                type="button"
                className="btn secondary"
                onClick={() => {
                  setOtpStep('idle');
                  setOtpCode('');
                }}
              >
                Reset
              </button>
            )}
          </div>
        </form>

        {error && <div className="alert error-alert">{error}</div>}
        {notice && !error && <div className="alert success-alert">{notice}</div>}
      </section>

      {result && (
        <section className="panel order-result-card">
          <div className="result-head">
            <div>
              <span className="eyebrow">ORDER RECEIPT</span>
              <h3>{result.order_id}</h3>
              <p className="muted">Placed on {formatDateTime(result.order_time)}</p>
            </div>
            <StatusBadge status={result.status} />
          </div>

          <div className="detail-kv-grid">
            <div className="kv-item">
              <span>Customer Name</span>
              <strong>{result.customer_name}</strong>
            </div>
            <div className="kv-item">
              <span>Customer Email</span>
              <strong>{result.customer_email || '—'}</strong>
            </div>
            <div className="kv-item">
              <span>Product Name</span>
              <strong>{result.product_name}</strong>
            </div>
            <div className="kv-item">
              <span>Quantity</span>
              <strong>{result.quantity}</strong>
            </div>
            <div className="kv-item">
              <span>Unit Price</span>
              <strong>{formatMoney(result.unit_price)}</strong>
            </div>
            <div className="kv-item">
              <span>Total Amount</span>
              <strong className="highlight-amount">
                {formatMoney(result.amount)}
              </strong>
            </div>
          </div>

          <OrderTimeline
            currentStatus={result.status}
            timeline={result.timeline || []}
          />
        </section>
      )}
    </div>
  );
}
