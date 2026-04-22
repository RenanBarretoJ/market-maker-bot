CREATE TABLE IF NOT EXISTS trades (
    id BIGSERIAL PRIMARY KEY,
    local_id BIGINT,
    market_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    side TEXT NOT NULL,
    price DECIMAL(10,4) NOT NULL,
    size DECIMAL(10,2) NOT NULL,
    fee DECIMAL(10,4) DEFAULT 0,
    pnl DECIMAL(10,4),
    executed_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS daily_pnl (
    date DATE PRIMARY KEY,
    realized_pnl DECIMAL(10,2) DEFAULT 0,
    num_trades INTEGER DEFAULT 0,
    fill_rate DECIMAL(5,2) DEFAULT 0,
    capital_end DECIMAL(10,2),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS risk_events (
    id BIGSERIAL PRIMARY KEY,
    local_id BIGINT,
    event_type TEXT NOT NULL,
    reason TEXT,
    details JSONB,
    occurred_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS market_stats (
    market_id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    category TEXT,
    total_pnl DECIMAL(10,2) DEFAULT 0,
    num_trades INTEGER DEFAULT 0,
    last_active TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_trades_executed_at ON trades(executed_at DESC);
CREATE INDEX IF NOT EXISTS idx_trades_market_id ON trades(market_id);
