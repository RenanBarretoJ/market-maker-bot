CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    market_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    side TEXT NOT NULL,
    price REAL NOT NULL,
    size REAL NOT NULL,
    fee REAL DEFAULT 0,
    pnl REAL,
    executed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    synced INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS market_state (
    market_id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    bid REAL,
    ask REAL,
    mid REAL,
    inventory REAL DEFAULT 0,
    unrealized_pnl REAL DEFAULT 0,
    last_update TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS daily_pnl (
    date TEXT PRIMARY KEY,
    realized_pnl REAL DEFAULT 0,
    num_trades INTEGER DEFAULT 0,
    fill_rate REAL DEFAULT 0,
    capital_end REAL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS risk_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL,
    reason TEXT,
    details TEXT,
    occurred_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    synced INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS backtest_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    market_id TEXT NOT NULL,
    start_date TEXT,
    end_date TEXT,
    gamma REAL,
    kappa REAL,
    min_edge REAL,
    total_pnl REAL,
    num_trades INTEGER,
    fill_rate REAL,
    max_drawdown REAL,
    sharpe_ratio REAL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_trades_market ON trades(market_id);
CREATE INDEX IF NOT EXISTS idx_trades_date ON trades(executed_at);
CREATE INDEX IF NOT EXISTS idx_trades_synced ON trades(synced);
CREATE INDEX IF NOT EXISTS idx_risk_events_synced ON risk_events(synced);
