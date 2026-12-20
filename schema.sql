CREATE TABLE IF NOT EXISTS users (
    telegram_id BIGINT PRIMARY KEY,
    username TEXT,
    first_name TEXT NOT NULL DEFAULT '',
    language TEXT NOT NULL DEFAULT 'ru' CHECK (language IN ('ru','en')),
    language_selected BOOLEAN NOT NULL DEFAULT FALSE,
    started_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE users ADD COLUMN IF NOT EXISTS language_selected BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE users ADD COLUMN IF NOT EXISTS started_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS admins (
    telegram_id BIGINT PRIMARY KEY,
    is_owner BOOLEAN NOT NULL DEFAULT FALSE,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS products (
    id UUID PRIMARY KEY,
    category TEXT NOT NULL CHECK (category IN ('xml','packs','animations')),
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    price_stars INTEGER NOT NULL CHECK (price_stars > 0),
    discount_price_stars INTEGER,
    discount_reason TEXT,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','published','hidden','archived')),
    preview_file_id TEXT,
    preview_type TEXT CHECK (preview_type IS NULL OR preview_type IN ('photo','video')),
    preview_storage_key TEXT,
    delivery_file_id TEXT,
    delivery_type TEXT CHECK (delivery_type IS NULL OR delivery_type IN ('document','video','photo','audio','animation')),
    storage_key TEXT,
    storage_path TEXT,
    views_total BIGINT NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE products ADD COLUMN IF NOT EXISTS preview_storage_key TEXT;
ALTER TABLE products ADD COLUMN IF NOT EXISTS storage_key TEXT;
ALTER TABLE products ADD COLUMN IF NOT EXISTS discount_price_stars INTEGER;
ALTER TABLE products ADD COLUMN IF NOT EXISTS discount_reason TEXT;
DO $$ BEGIN
    ALTER TABLE products ADD CONSTRAINT products_discount_price_check
        CHECK (discount_price_stars IS NULL OR
               (discount_price_stars > 0 AND discount_price_stars < price_stars));
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;
DO $$ BEGIN
    ALTER TABLE products ADD CONSTRAINT products_discount_reason_check
        CHECK (discount_price_stars IS NULL OR
               (discount_reason IS NOT NULL AND length(btrim(discount_reason)) > 0));
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;
CREATE INDEX IF NOT EXISTS products_category_status_idx ON products(category,status,created_at);

CREATE TABLE IF NOT EXISTS product_views (
    product_id UUID NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    user_id BIGINT NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
    view_count INTEGER NOT NULL DEFAULT 1,
    first_view_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_view_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY(product_id,user_id)
);

CREATE TABLE IF NOT EXISTS payment_transactions (
    id UUID PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(telegram_id),
    product_id UUID NOT NULL REFERENCES products(id),
    amount_stars INTEGER NOT NULL CHECK (amount_stars > 0),
    currency TEXT NOT NULL CHECK (currency='XTR'),
    language TEXT NOT NULL CHECK (language IN ('ru','en')),
    payload TEXT NOT NULL UNIQUE,
    product_snapshot JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','paid','failed','refunded')),
    telegram_charge_id TEXT UNIQUE,
    provider_charge_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS payment_transactions_user_idx ON payment_transactions(user_id,created_at DESC);

CREATE TABLE IF NOT EXISTS purchases (
    id UUID PRIMARY KEY,
    payment_id UUID NOT NULL UNIQUE REFERENCES payment_transactions(id),
    user_id BIGINT NOT NULL REFERENCES users(telegram_id),
    product_id UUID NOT NULL REFERENCES products(id),
    amount_stars INTEGER NOT NULL,
    currency TEXT NOT NULL CHECK (currency='XTR'),
    language TEXT NOT NULL CHECK (language IN ('ru','en')),
    product_snapshot JSONB NOT NULL,
    delivery_status TEXT NOT NULL DEFAULT 'pending' CHECK (delivery_status IN ('pending','delivered','failed')),
    delivery_error TEXT,
    paid_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    delivered_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS purchases_user_paid_idx ON purchases(user_id,paid_at DESC);

CREATE TABLE IF NOT EXISTS order_requests (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(telegram_id),
    kind TEXT NOT NULL,
    language TEXT NOT NULL CHECK (language IN ('ru','en')),
    status TEXT NOT NULL DEFAULT 'intent' CHECK (status IN ('intent','submitted','closed')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
