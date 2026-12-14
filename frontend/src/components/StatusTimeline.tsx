import { CheckCircle2, Clock3, PackageCheck, Truck, XCircle } from 'lucide-react';
import { formatDateTime } from '../api';
import type { StatusTimelineItem } from '../types';

export function StatusBadge({ status }: { status: string }) {
  const normalized = (status || 'PLACED').toUpperCase();
  const classMap: Record<string, string> = {
    PLACED: 'status-badge status-placed',
    CONFIRMED: 'status-badge status-confirmed',
    PROCESSING: 'status-badge status-processing',
    SHIPPED: 'status-badge status-shipped',
    DELIVERED: 'status-badge status-delivered',
    CANCELLED: 'status-badge status-cancelled',
  };
  return (
    <span className={classMap[normalized] || 'status-badge'}>
      <i />
      {normalized}
    </span>
  );
}

const STEP_ORDER = ['PLACED', 'CONFIRMED', 'PROCESSING', 'SHIPPED', 'DELIVERED'];

export function OrderTimeline({
  currentStatus,
  timeline = [],
}: {
  currentStatus: string;
  timeline?: StatusTimelineItem[];
}) {
  const statusUpper = (currentStatus || 'PLACED').toUpperCase();
  const isCancelled = statusUpper === 'CANCELLED';
  const currentIdx = STEP_ORDER.indexOf(statusUpper);

  return (
    <div className="timeline-box">
      {!isCancelled ? (
        <div className="progress-steps" aria-label="Order progress">
          {STEP_ORDER.map((step, idx) => {
            const done = currentIdx >= idx;
            return (
              <div
                key={step}
                className={`progress-step ${done ? 'done' : ''} ${
                  currentIdx === idx ? 'current' : ''
                }`}
              >
                <div className="step-dot">
                  {step === 'DELIVERED' ? (
                    <PackageCheck size={14} />
                  ) : step === 'SHIPPED' ? (
                    <Truck size={14} />
                  ) : done ? (
                    <CheckCircle2 size={14} />
                  ) : (
                    <Clock3 size={14} />
                  )}
                </div>
                <span>{step}</span>
              </div>
            );
          })}
        </div>
      ) : (
        <div className="cancelled-banner">
          <XCircle size={16} /> This order was cancelled.
        </div>
      )}

      {timeline.length > 0 && (
        <div className="timeline-events">
          <h4>Status History</h4>
          <ul>
            {timeline.map((item, idx) => (
              <li key={`${item.to_status}-${idx}`}>
                <div className="tl-dot" />
                <div className="tl-body">
                  <div className="tl-top">
                    <strong>{item.to_status}</strong>
                    <span>{formatDateTime(item.created_at)}</span>
                  </div>
                  <p>
                    {item.note || `Updated to ${item.to_status}`} · by {item.changed_by}
                  </p>
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
