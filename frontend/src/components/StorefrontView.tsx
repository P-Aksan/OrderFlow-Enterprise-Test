import { Package, ShoppingBag, Sparkles } from 'lucide-react';
import { FALLBACK_PRODUCT_IMAGE, formatMoney, resolveAssetUrl } from '../api';
import type { Product } from '../types';

export const PRODUCT_DETAILS: Record<
  string,
  { description: string; features: string[] }
> = {
  'OF-LAP-001': {
    description:
      'NovaBook Pro 14 is a laptop designed for everyday productivity, study, office work and multitasking.',
    features: [
      '14-inch laptop design',
      'Suitable for productivity and everyday computing',
      'Portable form factor',
    ],
  },
  'OF-MOB-001': {
    description:
      'Pulse 5G Smartphone is a modern smartphone for communication, browsing, apps and everyday mobile use.',
    features: [
      '5G smartphone',
      'Touchscreen mobile experience',
      'Designed for everyday use',
    ],
  },
  'OF-AUD-001': {
    description:
      'Sonic Wireless Headphones let you enjoy music, videos and calls without a wired connection.',
    features: [
      'Wireless listening',
      'Over-ear headphone design',
      'Suitable for music and calls',
    ],
  },
  'OF-WAT-001': {
    description:
      'FitTrack Smart Watch is a wearable device designed to complement your daily routine and activity tracking.',
    features: [
      'Smartwatch design',
      'Wearable everyday accessory',
      'Activity-focused use',
    ],
  },
};

export function StorefrontView({
  products,
  loading,
  onSelectProduct,
  onBuyProduct,
  onGoMyOrders,
}: {
  products: Product[];
  loading: boolean;
  onSelectProduct: (p: Product) => void;
  onBuyProduct: (p: Product) => void;
  onGoMyOrders: () => void;
}) {
  return (
    <div className="storefront-stack">
      <section className="hero-banner">
        <div className="hero-copy">
          <span className="hero-badge">
            <Sparkles size={13} /> Real-Time Commerce Platform
          </span>
          <h2>Enterprise hardware, delivered with live order tracking</h2>
          <p>
            Browse our catalog, check real-time inventory, place an instant order as a
            guest or signed-in customer, and track every stage from placement to
            delivery.
          </p>
          <div className="hero-actions">
            {products[0] && (
              <button
                className="btn primary"
                onClick={() => onBuyProduct(products[0])}
              >
                <ShoppingBag size={16} /> Shop Featured Hardware
              </button>
            )}
            <button className="btn secondary" onClick={onGoMyOrders}>
              <Package size={16} /> Track My Order
            </button>
          </div>
        </div>
      </section>

      <div className="section-title">
        <div>
          <h2>Product Catalogue</h2>
          <p>Click any product card to view specifications or place an order</p>
        </div>
        <span className="muted">{products.length} products available</span>
      </div>

      {loading && !products.length ? (
        <div className="panel empty">Loading products...</div>
      ) : (
        <section className="product-grid">
          {products.map((p) => (
            <article
              className="product-card clickable-product"
              key={p.sku}
              onClick={() => onSelectProduct(p)}
            >
              <div className="product-art">
                <img
                  src={resolveAssetUrl(p.image_url)}
                  alt={p.name}
                  loading="lazy"
                  onError={(e) => {
                    if (e.currentTarget.src !== FALLBACK_PRODUCT_IMAGE) {
                      e.currentTarget.src = FALLBACK_PRODUCT_IMAGE;
                    }
                  }}
                />
              </div>
              <div className="product-meta-row">
                <span className="tag">{p.category}</span>
                {p.low_stock && p.stock > 0 && (
                  <span className="low-stock-pill">Low stock</span>
                )}
              </div>
              <h3>{p.name}</h3>
              <p>{p.sku}</p>
              <div className="product-foot">
                <b>{formatMoney(p.price)}</b>
                <span className={p.stock > 0 ? 'in-stock' : 'out-stock'}>
                  {p.stock > 0 ? `${p.stock} in stock` : 'Out of stock'}
                </span>
              </div>
              <div className="product-card-actions">
                <button
                  type="button"
                  className="view-product-btn"
                  onClick={(e) => {
                    e.stopPropagation();
                    onSelectProduct(p);
                  }}
                >
                  View details
                </button>
                <button
                  type="button"
                  className="btn primary buy-inline-btn"
                  disabled={p.stock < 1}
                  onClick={(e) => {
                    e.stopPropagation();
                    onBuyProduct(p);
                  }}
                >
                  Buy Now
                </button>
              </div>
            </article>
          ))}
        </section>
      )}
    </div>
  );
}
