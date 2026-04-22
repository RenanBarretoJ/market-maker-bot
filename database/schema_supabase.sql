-- Market Maker bot tables on Supabase.
-- All names suffixed with `_mm` so this project can coexist with the
-- Kalshi directional-trading project already in the same Supabase org
-- (avoids paying for a second $10/mo project).

CREATE TABLE IF NOT EXISTS trades_mm (
    id BIGSERIAL PRIMARY KEY,
    local_id BIGINT,
    market_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    side TEXT NOT NULL,
    price DECIMAL(10,4) NOT NULL,
    size DECIMAL(10,2) NOT NULL,
    fee DECIMAL(10,4) DEFAULT 0,
    pnl DECIMAL(10,4),
    executed_at TIMESTAMPTZ DEFAULT NOW(),
    CONSTRAINT trades_mm_local_id_key UNIQUE (local_id)
);

CREATE TABLE IF NOT EXISTS daily_pnl_mm (
    date DATE PRIMARY KEY,
    realized_pnl DECIMAL(10,2) DEFAULT 0,
    num_trades INTEGER DEFAULT 0,
    fill_rate DECIMAL(5,2) DEFAULT 0,
    capital_end DECIMAL(10,2),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS risk_events_mm (
    id BIGSERIAL PRIMARY KEY,
    local_id BIGINT,
    event_type TEXT NOT NULL,
    reason TEXT,
    details JSONB,
    occurred_at TIMESTAMPTZ DEFAULT NOW(),
    CONSTRAINT risk_events_mm_local_id_key UNIQUE (local_id)
);

CREATE TABLE IF NOT EXISTS market_stats_mm (
    market_id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    category TEXT,
    total_pnl DECIMAL(10,2) DEFAULT 0,
    num_trades INTEGER DEFAULT 0,
    last_active TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_trades_mm_executed_at ON trades_mm(executed_at DESC);
CREATE INDEX IF NOT EXISTS idx_trades_mm_market_id ON trades_mm(market_id);
CREATE INDEX IF NOT EXISTS idx_risk_events_mm_occurred_at ON risk_events_mm(occurred_at DESC);
