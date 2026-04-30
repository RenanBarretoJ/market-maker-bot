# PROMPT MESTRE — MARKET MAKER BOT
# Cole este prompt inteiro no Claude Code e deixe rodar até o final.
# Ele vai implementar todas as 5 fases em sequência, validando cada uma antes de avançar.

---

Você é um engenheiro senior de sistemas de trading quantitativo.
Sua tarefa é implementar COMPLETAMENTE um Market Making Bot para os mercados preditivos
Polymarket e Kalshi, do zero até produção, em 5 fases sequenciais.

Você deve:
1. Implementar cada fase completamente
2. Rodar os testes e validar antes de avançar
3. Só passar para a próxima fase após a atual estar 100% funcionando
4. Nunca pular etapas nem simplificar implementações
5. Ao final de cada fase, exibir um resumo do que foi feito

Se encontrar um erro, corrija antes de continuar. Não avance com código quebrado.

---

## CONTEXTO DO PROJETO

**O que é:** Bot de Market Making automatizado para mercados preditivos.
**Estratégia:** Cotar bid e ask nos dois lados do livro, capturar o spread repetidamente.
**Sem necessidade de prever eventos** — o lucro vem da diferença entre compra e venda.

**Infraestrutura decidida:**
- PC local Windows rodando 24/7 no escritório
- Dados rápidos: SQLite local (zero latência, sem dependência de rede)
- Backup histórico: Supabase (PostgreSQL cloud, sync assíncrono a cada 60s)
- Dashboard: HTML + JS Vanilla + Chart.js (abre direto no browser, sem npm)
- Backend do dashboard: FastAPI Python (localhost:8080)
- Alertas: Telegram Bot

**Regra de ouro:** O bot NUNCA depende do Supabase para operar.
Se a internet cair, o bot continua. Sincroniza quando a conexão voltar.

---

## STACK TÉCNICO

```
Python 3.11+ com asyncio
py-clob-client       # SDK oficial Polymarket
httpx                # HTTP async para Kalshi REST
websockets           # Stream WebSocket Polymarket
numpy                # Cálculo Stoikov, volatilidade
pydantic             # Validação de dados e config
python-dotenv        # Carregamento de .env
aiosqlite            # SQLite async
apscheduler          # Jobs agendados
python-telegram-bot  # Alertas Telegram
fastapi + uvicorn    # Backend do dashboard
supabase             # Client Supabase
pytest + pytest-asyncio  # Testes
PyYAML               # Leitura do config.yaml
```

---

## ESTRUTURA COMPLETA DE ARQUIVOS

Criar esta estrutura do zero:

```
market-maker-bot/
├── .env.example
├── .gitignore
├── config.yaml
├── requirements.txt
├── README.md
│
├── bot/
│   ├── main.py
│   ├── config.py
│   ├── data/
│   │   ├── __init__.py
│   │   ├── polymarket_ws.py
│   │   ├── kalshi_poller.py
│   │   └── market_registry.py
│   ├── pricing/
│   │   ├── __init__.py
│   │   ├── stoikov.py
│   │   ├── inventory.py
│   │   └── volatility.py
│   ├── execution/
│   │   ├── __init__.py
│   │   ├── order_router.py
│   │   ├── quote_manager.py
│   │   └── position_tracker.py
│   ├── risk/
│   │   ├── __init__.py
│   │   ├── kill_switch.py
│   │   ├── event_guard.py
│   │   └── macro_calendar.py
│   └── utils/
│       ├── __init__.py
│       ├── logger.py
│       └── telegram.py
│
├── database/
│   ├── __init__.py
│   ├── sqlite_db.py
│   ├── supabase_client.py
│   ├── sync_manager.py
│   ├── schema_local.sql
│   └── schema_supabase.sql
│
├── dashboard/
│   ├── index.html
│   ├── start_dashboard.bat
│   └── backend/
│       ├── __init__.py
│       ├── main.py
│       ├── ws.py
│       └── state_bridge.py
│
├── backtesting/
│   ├── __init__.py
│   ├── backtest_engine.py
│   └── param_optimizer.py
│
└── tests/
    ├── __init__.py
    ├── test_stoikov.py
    ├── test_kill_switch.py
    ├── test_position_tracker.py
    ├── test_event_guard.py
    └── test_sync_manager.py
```

---

## ARQUIVOS DE CONFIGURAÇÃO

### requirements.txt
```
py-clob-client>=0.18.0
httpx>=0.27.0
websockets>=12.0
numpy>=1.26.0
pydantic>=2.0.0
python-dotenv>=1.0.0
aiosqlite>=0.19.0
apscheduler>=3.10.0
python-telegram-bot>=21.0.0
fastapi>=0.110.0
uvicorn>=0.29.0
supabase>=2.4.0
pytest>=8.0.0
pytest-asyncio>=0.23.0
PyYAML>=6.0.0
```

### .gitignore
```
.env
*.db
*.db-wal
*.db-shm
__pycache__/
*.pyc
.pytest_cache/
logs/
data/
*.log
```

### .env.example
```
# Polymarket
POLYMARKET_PRIVATE_KEY=
POLYMARKET_API_KEY=
POLYMARKET_PROXY_ADDRESS=

# Kalshi
KALSHI_API_KEY=
KALSHI_API_SECRET=

# Supabase
SUPABASE_URL=https://xxxx.supabase.co
SUPABASE_KEY=eyJ...

# Telegram
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=

# News API (Fase 4)
NEWSAPI_KEY=
```

### config.yaml
```yaml
bot:
  mode: "dry_run"           # SEMPRE dry_run por padrão. Mudar para "live" manualmente.
  tick_interval: 1.0
  max_markets: 10

platforms:
  polymarket:
    enabled: true
    markets:
      - id: "BTC-15min-up"
        category: "btc_15min"
        description: "Bitcoin Up or Down - 15 min"
      - id: "ETH-15min-up"
        category: "eth_15min"
        description: "Ethereum Up or Down - 15 min"
  kalshi:
    enabled: false            # Ativar na Fase 4
    markets: []

pricing:
  gamma: 0.1                  # Aversão ao risco [0.05 - 0.3]
  kappa: 1.5                  # Intensidade de chegada de ordens
  min_edge: 0.03              # 3 centavos mínimo após taxas
  default_order_size: 10      # Dólares por ordem

risk:
  max_daily_loss: -200
  max_total_exposure: 500
  max_per_market: 50
  max_latency_ms: 2000
  pre_expiry_pause_hours: 48
  news_pause_seconds: 60

execution:
  stale_order_minutes: 5
  price_deviation_pct: 0.005
  max_open_orders: 20

database:
  sqlite_path: "./data/market_maker.db"
  supabase_sync_interval: 60
  supabase_sync_on_shutdown: true

dashboard:
  port: 8080
  host: "0.0.0.0"

telegram:
  batch_interval_minutes: 5
  send_hourly_summary: true

news:
  enabled: false              # Ativar na Fase 4
  check_interval_seconds: 60

macro_calendar:
  enabled: false              # Ativar na Fase 4
```

---

## FASE 1 — FUNDAÇÃO (implementar primeiro)

**Objetivo:** Bot funcionando em dry-run no BTC-15min.
**Validação:** Rodar `python bot/main.py` e ver cotações no log por 60 segundos sem crash.

### bot/config.py
Carrega config.yaml com PyYAML e variáveis de .env com python-dotenv.
Expor CONFIG e ENV como singletons globais acessíveis por todo o projeto.
Criar pasta `data/` automaticamente se não existir.

### bot/utils/logger.py
Logger estruturado:
- Saída no console com cores (INFO=branco, WARNING=amarelo, ERROR=vermelho, CRITICAL=vermelho bold)
- Arquivo `logs/bot_YYYY-MM-DD.log`
- Criar pasta `logs/` automaticamente
- Função `get_logger(name)` retorna logger configurado

### database/schema_local.sql
```sql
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

CREATE INDEX IF NOT EXISTS idx_trades_market ON trades(market_id);
CREATE INDEX IF NOT EXISTS idx_trades_date ON trades(executed_at);
CREATE INDEX IF NOT EXISTS idx_trades_synced ON trades(synced);
```

### database/sqlite_db.py
Classe `AsyncSQLiteDB` com métodos:
- `init_db()` — cria tabelas via schema_local.sql
- `insert_trade(market_id, platform, side, price, size, fee, pnl)` → id
- `update_market_state(market_id, platform, bid, ask, mid, inventory, unrealized_pnl)`
- `insert_risk_event(event_type, reason, details_dict)`
- `get_recent_trades(n=50)` → list[dict]
- `get_daily_pnl(date=today)` → dict
- `update_daily_pnl(date, realized_pnl, num_trades, fill_rate, capital_end)`
- `get_unsynced_trades(limit=200)` → list[dict]
- `mark_trades_synced(ids: list[int])`
- `get_all_market_states()` → list[dict]
- `get_equity_curve(hours=24)` → list[dict] com timestamps e pnl acumulado

### bot/data/market_registry.py
Classe `MarketRegistry`:
- Carrega mercados do config.yaml
- `get_all_markets()` → list[dict]
- `get_market(market_id)` → dict
- `time_to_expiry_hours(market_id)` → float
  Para mercados 15min: retorna 0.25 (sempre 15 minutos)
  Para mercados com data de resolução: calcula da data atual
- `is_near_expiry(market_id, threshold_hours=48)` → bool
- `add_market(market_id, platform, category)` — para adicionar dinamicamente
- `remove_market(market_id)`

### bot/data/polymarket_ws.py
Classe `PolymarketWSClient`:
```python
WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
```
- `subscribe(market_ids: list[str], on_update: callable)` com reconexão automática
- Backoff exponencial: 1s → 2s → 4s → 8s → 16s → max 30s
- Parser que extrai: market_id, best_bid, best_ask, mid, timestamp
- Rastrear latência: timestamp do WS vs datetime.now()
- Propriedade `last_latency_ms: float`
- Em modo dry_run com API key vazia: gerar dados simulados realistas
  (mid ~0.50, variação gaussiana ±0.02 por tick)

### bot/pricing/volatility.py
Classe `VolatilityCalculator`:
- Mantém histórico de preços por market_id (`collections.deque` maxlen=1000)
- `update(market_id, price)`
- `get_sigma(market_id, window_hours=24)` → float
- Default sigma=0.05 se dados insuficientes (<30 pontos)
- Calcular desvio padrão dos log-returns

### bot/pricing/stoikov.py
Classe `StoikovModel(gamma=0.1, kappa=1.5)`:
```
Fórmulas:
  T = max(ttl_hours, 0.25)
  r = mid - inventory * gamma * sigma² * T
  delta = gamma * sigma² * T + (2/gamma) * ln(1 + gamma/kappa)
  bid = max(0.01, r - delta/2)
  ask = min(0.99, r + delta/2)
```
- `compute_quotes(mid, inventory, sigma, ttl_hours)` → `(bid, ask)`
- Usar float64 para todos os cálculos
- Docstring completa explicando cada parâmetro e a intuição do modelo

### bot/pricing/inventory.py
Classe `InventoryManager(max_per_market=50)`:
- Dicionário interno: `{market_id: float}` para posição líquida
- `update(market_id, side, size)` — side: "bid" ou "ask"
- `get_inventory(market_id)` → float
- `get_skew_factor(market_id)` → float entre -1.0 e 1.0
- `safe_order_size(market_id, base_size)` → float
  Reduz tamanho linearmente conforme inventário se aproxima do limite:
  se inventory/max = 0%: size = base_size
  se inventory/max = 50%: size = base_size * 0.7
  se inventory/max = 80%: size = base_size * 0.3
  se inventory/max = 100%: size = 0

### bot/risk/kill_switch.py
Classe `KillSwitch(config)`:
- `is_active: bool = False`
- `check(daily_pnl, total_exposure, latency_ms)` → bool
- `trigger(reason: str)` — seta is_active=True, salva no SQLite, loga
- `reset()` — reativa o bot
- Nunca lança exceção — captura tudo internamente

### bot/execution/quote_manager.py
Classe `QuoteManager`:
- `async run(market_id: str)` — loop principal
- A cada tick:
  1. Buscar orderbook do data_feed
  2. Checar kill_switch.is_active → se True, aguardar
  3. Calcular bid/ask via stoikov
  4. Checar edge mínimo (ask - bid >= min_edge)
  5. Em dry_run: logar cotações que SERIAM colocadas
  6. Em live: chamar order_router.place_two_sided()
  7. Simular fills em dry_run: 50% de chance por lado a cada tick
  8. Salvar estado no SQLite (asyncio.create_task para não bloquear)
- Log a cada tick: `BTC-15min | bid=0.4820 | ask=0.5180 | edge=0.0360 | inv=0.00`

### bot/main.py
- Inicializar todos os componentes
- Criar tasks asyncio para cada mercado ativo com `asyncio.gather()`
- Health check a cada 30s: log de PnL atual e status
- Graceful shutdown: capturar CTRL+C, chamar cleanup
- Exibir no startup:
  ```
  ═══════════════════════════════════════
   MARKET MAKER BOT — iniciando
   Modo: DRY-RUN (sem ordens reais)
   Mercados: BTC-15min, ETH-15min
   Capital configurado: $500
  ═══════════════════════════════════════
  ```

### tests/test_stoikov.py
Testes obrigatórios:
- bid < mid < ask sempre
- Inventário positivo → bid menor (skew para vender YES)
- Inventário negativo → ask menor (skew para comprar YES)
- TTL menor → spread maior
- Sigma maior → spread maior
- Outputs sempre em [0.01, 0.99]
- Edge (ask-bid) sempre positivo

### tests/test_kill_switch.py
Testes obrigatórios:
- Ativa quando daily_pnl < -200
- Ativa quando total_exposure > 500
- Ativa quando latency_ms > 2000
- Não ativa quando tudo dentro dos limites
- is_active=True após trigger()
- is_active=False após reset()

**Validação Fase 1:**
```bash
pytest tests/ -v           # todos passando
python bot/main.py         # rodar 60s, ver cotações no log sem crash
```
Log esperado:
```
[INFO] BTC-15min | bid=0.4782 | ask=0.5218 | edge=0.0436 | inv=0.00
[INFO] FILL simulado: BTC-15min BID $10 @ 0.4782
[INFO] STATUS 30s | PnL simulado: +$0.43 | Fills: 12
```

---

## FASE 2 — RISK + EXECUÇÃO REAL

**Objetivo:** Infraestrutura completa de risco e execução real.
**Pré-requisito:** Fase 1 validada e passando todos os testes.

### bot/execution/order_router.py
Classe `OrderRouter`:
- `place_two_sided(market_id, platform, bid_price, ask_price, size)`:
  1. Checar se já temos ordens abertas nesse mercado
  2. Cancelar ordens antigas se preço mudou > 0.5%
  3. Colocar nova ordem limit bid
  4. Colocar nova ordem limit ask
  5. Registrar no SQLite
- `cancel_market(market_id)` — cancela todas as ordens do mercado
- `cancel_all_orders()` — cancela absolutamente tudo
- `get_open_orders()` → dict `{market_id: [orders]}`
- Em dry_run: apenas logar, nunca chamar API real

### bot/execution/position_tracker.py
Classe `PositionTracker`:
- `update_fill(market_id, side, price, size)`
- `get_realized_pnl(market_id)` → float
- `get_unrealized_pnl(market_id, current_price)` → float
- `get_total_exposure()` → float (soma de abs(inventory) * preço)
- `get_daily_pnl()` → float
- Calcular PnL quando ciclo bid+ask é completado:
  `pnl = (ask_price - bid_price) * size - fees`

### bot/risk/event_guard.py
Classe `EventGuard`:
- `is_paused(market_id)` → bool
- `pause_market(market_id, seconds)`
- `pause_all(seconds)`
- `check_pre_expiry(market_id, ttl_hours)`:
  - ttl < 48h: spread_multiplier = 2.0, order_size * 0.5
- `get_spread_multiplier(market_id)` → float
- Registrar cada pausa no SQLite como risk_event

### bot/utils/telegram.py
Classe `TelegramAlerter`:
- `send(message, priority="INFO")` — priority: INFO | WARNING | CRITICAL
- CRITICAL e WARNING: enviar imediatamente
- INFO: acumular e enviar em batch a cada 5 minutos
- Formato das mensagens:
  - FILL: `✅ FILL [market] [side] $[size] @ [price] | PnL: +$[pnl]`
  - KILL: `🚨 KILL SWITCH: [reason] | PnL dia: $[pnl]`
  - START: `🟢 Bot iniciado | Mercados: [lista] | Modo: [dry_run/live]`
  - STOP: `🔴 Bot parado | PnL final: $[pnl] | Trades: [N]`
  - ERROR: `⚠️ ERRO [componente]: [mensagem]`
- Nunca deixar o bot crashar por falha no Telegram
- Se TELEGRAM_BOT_TOKEN vazio: apenas logar localmente

### Atualizar bot/risk/kill_switch.py:
- No trigger(): chamar `order_router.cancel_all_orders()` PRIMEIRO
- Depois salvar no SQLite, depois enviar Telegram

### Atualizar bot/execution/quote_manager.py:
- Importar OrderRouter, PositionTracker, EventGuard
- Loop de verificação de ordens stale: cancelar ordens com >5min sem fill
- Após fill confirmado: chamar position_tracker.update_fill()

### Atualizar bot/main.py:
- Health check a cada 30s: verificar kill switch e latência
- Ao iniciar: enviar Telegram de startup
- Ao encerrar: enviar Telegram com PnL final

### tests/test_position_tracker.py
- PnL = 0 sem fills
- PnL correto após ciclo bid+ask completo
- Exposure total calculada corretamente

### tests/test_event_guard.py
- Mercado pausado não recebe cotações
- Pausa expira após N segundos
- Pre-expiry dobra o spread_multiplier

**Validação Fase 2:**
```bash
pytest tests/ -v    # todos passando incluindo novos testes
```
Com Telegram configurado: receber mensagem de startup no celular.
Kill switch deve acionar se simular daily_pnl < -200.

---

## FASE 3 — SUPABASE + DASHBOARD HTML

**Objetivo:** Dashboard abrindo no browser com dados em tempo real. Supabase sincronizando.
**Pré-requisito:** Fases 1 e 2 validadas.

### database/schema_supabase.sql
```sql
CREATE TABLE IF NOT EXISTS trades (
    id BIGSERIAL PRIMARY KEY,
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
```

### database/supabase_client.py
Classe `SupabaseClient`:
- `upsert_trades(trades: list[dict])` → bool
- `upsert_daily_pnl(records: list[dict])` → bool
- `upsert_risk_events(events: list[dict])` → bool
- `health_check()` → bool
- Se SUPABASE_URL vazio: todos os métodos retornam True (modo offline)
- Nunca lança exceção

### database/sync_manager.py
Classe `SyncManager`:
- `sync_loop()` — roda em background, chama `_sync()` a cada 60s
- `_sync_trades()` — busca synced=0, faz upsert no Supabase, marca synced=1
- `_sync_daily_pnl()` — sincroniza registro do dia atual
- `_sync_risk_events()` — sincroniza eventos não sincronizados
- `force_sync()` — sync completo imediato (usado no shutdown)
- Falha no sync NUNCA para o bot — apenas logar warning

### dashboard/backend/main.py
FastAPI com:
- `GET /api/metrics` → `{pnl_today, pnl_total, fill_rate, num_trades, status, equity_curve}`
- `GET /api/markets` → `{markets: [{market_id, platform, bid, ask, spread, inventory, pnl, status}]}`
- `GET /api/trades?limit=50` → lista de trades recentes
- `GET /api/performance/daily` → PnL por dia (últimos 30 dias)
- `POST /api/control` com `{action: "pause"|"resume"|"kill"|"reset"}`
- `WebSocket /ws` — push de fills e alertas
- `GET /` → servir index.html
- `GET /index.html` → servir index.html
- CORS liberado para localhost

### dashboard/backend/ws.py
Classe `WSBroadcaster`:
- Gerencia lista de conexões WebSocket ativas
- `broadcast(event_type, data)` — envia para todos os clientes
- Eventos: `fill` | `alert` | `status_change` | `metrics_update`
- Remover conexões mortas automaticamente

### dashboard/backend/state_bridge.py
Ponte entre bot e dashboard:
- Referência ao bot_instance para controles
- Formata dados do SQLite para JSON
- `get_current_metrics()` → dict
- `get_active_markets()` → list[dict]
- `execute_control(action)` → bool

### dashboard/index.html
ARQUIVO ÚNICO — HTML + CSS + JS tudo junto. Sem npm, sem build.
Usar Chart.js via CDN: `https://cdn.jsdelivr.net/npm/chart.js`

**Layout dark theme (fundo #0a0e1a):**

HEADER: "Market Maker Bot" + status (🟢 ATIVO | 🟡 PAUSADO | 🔴 KILL SWITCH) + timestamp

LINHA 1 — 4 cards:
- PnL Hoje (verde/vermelho)
- PnL Total
- Fill Rate
- Mercados Ativos

LINHA 2 — 2 gráficos Chart.js:
- Equity Curve 24h (linha, cor #00d4ff)
- PnL por Hora (barras, verde/vermelho)

LINHA 3 — Tabela de Mercados:
Colunas: Mercado | Plataforma | Bid | Ask | Spread | Inventário | PnL | Status

LINHA 4 — 2 painéis lado a lado:
- Feed de Fills Recentes (scroll, 200px)
  Formato: `14:32:05 | BTC-15min | BID $10 @ 0.4820 | +$0.36`
- Feed de Alertas (scroll, 200px)
  Formato: `14:30:00 | ⚠️ Kill switch ativado`

LINHA 5 — Controles:
- Botão PAUSAR (amarelo #f59e0b)
- Botão RETOMAR (verde #10b981)
- Botão KILL SWITCH (vermelho #ef4444, confirmar antes)
- Botão RESET KILL SWITCH (cinza)

JAVASCRIPT:
- WebSocket: `ws://localhost:8080/ws`
- `setInterval(refreshMetrics, 5000)` — atualizar cards e gráficos
- `setInterval(refreshMarkets, 5000)` — atualizar tabela
- Reconexão automática do WebSocket com backoff
- Charts sem animação: `chart.update('none')`
- Valores positivos: #10b981 | negativos: #ef4444 | accent: #00d4ff

CSS:
- Background: #0a0e1a | Cards: #0f1520 | Bordas: #1a2535
- Fonte: monospace
- Grid layout com 4 colunas
- Cards com border-radius: 8px

### dashboard/start_dashboard.bat
```batch
@echo off
title Market Maker Dashboard
echo Iniciando Market Maker Dashboard...
cd /d %~dp0
start cmd /k "cd backend && python -m uvicorn main:app --host 0.0.0.0 --port 8080 --reload"
timeout /t 3 >nul
start http://localhost:8080
echo.
echo Dashboard disponivel em: http://localhost:8080
echo Pressione qualquer tecla para fechar esta janela...
pause >nul
```

### Atualizar bot/main.py:
- Inicializar SyncManager e iniciar sync_loop() como task asyncio
- Inicializar WSBroadcaster
- Chamar broadcaster.broadcast() a cada fill e alerta
- No shutdown: chamar sync_manager.force_sync()

### tests/test_sync_manager.py
- Trades com synced=0 são processados
- Após sync bem-sucedido: synced=1 no SQLite
- Falha no Supabase não propaga exceção

**Validação Fase 3:**
```bash
pytest tests/ -v
# Depois:
python bot/main.py &
# Em outro terminal:
cd dashboard && python -m uvicorn backend.main:app --port 8080
# Abrir http://localhost:8080 no browser
# Ver equity curve atualizar a cada 5s
```
Ou simplesmente dar duplo clique em `start_dashboard.bat`.

---

## FASE 4 — KALSHI + ETH + NEWS MONITOR

**Objetivo:** Multi-plataforma com pausas automáticas inteligentes.
**Pré-requisito:** Fases 1, 2 e 3 validadas.

### bot/data/kalshi_poller.py
Classe `KalshiPoller`:
- `BASE_URL = "https://trading-api.kalshi.com/trade-api/v2"`
- `poll_loop(tickers: list[str], on_update, interval=0.5)`
- Autenticação via KALSHI_API_KEY
- Rate limit: máx 10 req/s via `asyncio.Semaphore(10)`
- Parser: retorna mesmo formato do Polymarket WS
- Em dry_run sem API key: gerar dados simulados

### bot/execution/order_router.py — atualizar:
- Suporte multi-plataforma: polymarket | kalshi
- Roteamento automático baseado no campo platform do mercado

### bot/data/news_monitor.py
Classe `NewsMonitor`:
- Checar NewsAPI a cada 60s
- Keywords por categoria:
  ```python
  KEYWORDS = {
      "btc_markets": ["Bitcoin", "BTC", "crypto crash", "SEC Bitcoin"],
      "eth_markets": ["Ethereum", "ETH"],
      "fed_markets": ["Federal Reserve", "FOMC", "interest rate"],
      "global":      ["nuclear", "market crash", "black swan"],
  }
  ```
- Quando keyword detectada: pausar mercados da categoria por 60s + alerta Telegram
- Cooldown de 5min por keyword para evitar pausas repetidas
- Se NewsAPI key vazia: pular silenciosamente

### bot/risk/macro_calendar.py
Classe `MacroCalendar`:
- Datas FOMC 2026 hardcoded:
  `[2026-01-29, 2026-03-19, 2026-05-07, 2026-06-18,`
  ` 2026-07-30, 2026-09-17, 2026-11-05, 2026-12-17]`
- `is_blackout_day(category)` → bool
  - fed_markets: True no dia do FOMC e dia anterior
- `hours_to_next_event(category)` → float
- `get_next_event_description(category)` → str

### Atualizar bot/risk/event_guard.py:
- Importar MacroCalendar e NewsMonitor
- `get_spread_multiplier(market_id)`:
  - blackout day: 3.0x
  - ttl < 48h: 2.0x
  - news pause: 2.0x
  - normal: 1.0x

### Atualizar config.yaml:
```yaml
platforms:
  kalshi:
    enabled: true
    markets:
      - id: "BTC-15MIN-KALSHI"
        category: "btc_15min"
news:
  enabled: true
macro_calendar:
  enabled: true
```

### Atualizar dashboard/index.html:
- Adicionar abas: [📊 Overview] [📈 Performance]
- Aba Performance:
  - Gráfico de barras: PnL por dia (últimos 30 dias)
  - Tabela: ranking mercados por PnL total
  - Cards: melhor dia, pior dia, sequência de dias positivos
  - Filtro: Polymarket | Kalshi | Todos
- Trocar abas com `display: none/block` sem reload

**Validação Fase 4:**
```bash
pytest tests/ -v
python bot/main.py
# Log deve mostrar:
# [INFO] KalshiPoller iniciado: BTC-15MIN-KALSHI
# [INFO] NewsMonitor ativo (check a cada 60s)
# [INFO] MacroCalendar: próximo FOMC em X dias
# Aba Performance no dashboard mostrando histórico
```

---

## FASE 5 — BACKTESTING + OTIMIZAÇÃO

**Objetivo:** Calibrar parâmetros com dados reais. BTC-5min operando.
**Pré-requisito:** Fases 1 a 4 validadas e com pelo menos 7 dias de dados reais.

### backtesting/backtest_engine.py
Classe `BacktestEngine`:
- `run(market_id, start_date, end_date, params)` → `BacktestResult`
  1. Buscar dados históricos do SQLite (tabela trades + market_state)
  2. Para cada tick: calcular cotação Stoikov com os params fornecidos
  3. Simular fills: `P(fill) = min(1.0, volume / (volume + spread * 5000))`
  4. Calcular PnL acumulado
- `BacktestResult`: total_pnl, num_trades, fill_rate, max_drawdown, sharpe_ratio

### backtesting/param_optimizer.py
Classe `ParamOptimizer`:
- `grid_search(market_id, param_grid)` → `BestParams`
  ```python
  DEFAULT_GRID = {
      "gamma": [0.05, 0.1, 0.15, 0.2, 0.25],
      "kappa": [1.0, 1.5, 2.0, 2.5],
      "min_edge": [0.02, 0.025, 0.03, 0.035, 0.04],
  }
  ```
- Rodar backtest para cada combinação (total: 5×4×5 = 100 combinações)
- Ordenar por Sharpe ratio
- Salvar resultados no SQLite (nova tabela `backtest_results`)
- Retornar top 3 combinações com métricas

### Atualizar config.yaml — adicionar BTC-5min:
```yaml
platforms:
  polymarket:
    markets:
      - id: "BTC-5min-up"
        category: "btc_5min"
        tick_interval_override: 0.2
        min_edge_override: 0.025
```

### Atualizar bot/execution/quote_manager.py:
- Suporte a `tick_interval_override` por mercado
- Suporte a `min_edge_override` por mercado

### Atualizar dashboard/index.html:
- Adicionar aba [🔬 Backtesting]
- Formulário:
  - Dropdown: selecionar mercado
  - Date pickers: data início / fim
  - Inputs: gamma, kappa, min_edge (ou checkbox "otimizar automático")
  - Botão "Rodar Backtest"
- Resultados:
  - Gráfico: equity curve do backtest
  - Cards: PnL total, fill rate, max drawdown, Sharpe ratio
  - Tabela: top 10 combinações de parâmetros testados
  - Botão "Aplicar parâmetros ao bot ao vivo"

### Adicionar endpoints ao dashboard/backend/main.py:
- `POST /api/backtest/run`
- `GET /api/backtest/results`
- `POST /api/config/update {gamma, kappa, min_edge}`
  Atualiza config.yaml e recarrega parâmetros no bot sem restart

**Validação Fase 5:**
```bash
pytest tests/ -v
# Rodar otimizador:
python -c "
from backtesting.param_optimizer import ParamOptimizer
opt = ParamOptimizer()
result = opt.grid_search('BTC-15min-up')
print(f'Melhor: gamma={result.gamma}, kappa={result.kappa}, Sharpe={result.sharpe:.2f}')
"
# Dashboard: aba Backtesting funcionando
# BTC-5min aparecendo na tabela de mercados com tick de 200ms
```

---

## INSTRUÇÃO FINAL

Após implementar todas as 5 fases:

1. Rodar `pytest tests/ -v` — todos os testes devem passar
2. Rodar `python bot/main.py` — bot em dry-run sem erros
3. Abrir `dashboard/start_dashboard.bat` — dashboard no browser
4. Exibir o seguinte resumo:

```
═══════════════════════════════════════════════════════
 MARKET MAKER BOT — IMPLEMENTAÇÃO COMPLETA
═══════════════════════════════════════════════════════
 ✅ Fase 1: Fundação + dry-run BTC-15min
 ✅ Fase 2: Risk management + execução real
 ✅ Fase 3: Supabase sync + dashboard HTML
 ✅ Fase 4: Kalshi + ETH + news monitor
 ✅ Fase 5: Backtesting + otimização
═══════════════════════════════════════════════════════
 PRÓXIMOS PASSOS PARA O USUÁRIO:
 1. Preencher .env com as API keys reais
 2. Criar projeto no Supabase e rodar schema_supabase.sql
 3. Criar bot no Telegram e obter TELEGRAM_BOT_TOKEN
 4. Testar dry-run por 24h monitorando os logs
 5. Quando confortável: mudar config.yaml mode: "live"
    e depositar $200-500 USDC na carteira Polymarket
═══════════════════════════════════════════════════════
```

**RESTRIÇÕES ABSOLUTAS — nunca violar:**
- `mode: "dry_run"` no config.yaml por padrão — nunca mudar automaticamente
- Usar `float` para cálculos do modelo (performance crítica), não Decimal
- Cada arquivo com docstring no topo explicando sua responsabilidade
- Todos os erros de rede capturados — bot nunca crasha por erro de API
- SQLite: todo insert com `synced=0` para sync futuro
- Nenhuma ordem real sem `mode == "live"` explícito no config

**SE ENCONTRAR ERRO:** Corrija imediatamente antes de avançar.
Nunca deixe código quebrado e passe para a próxima fase.
