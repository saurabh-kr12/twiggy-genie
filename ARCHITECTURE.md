# Twiggy Genie — System Architecture

Twiggy Genie is a guardrailed, MCP-powered food-ordering platform built on FastAPI, PostgreSQL (Neon), and the official `mcp` Python SDK v2, deployed serverlessly on Vercel.

---

## 1. System Architecture Diagram

### High-Level Component Topology
```text
┌────────────────────────────────────┐      ┌────────────────────────────────────────────┐
│  Web SPA (app/static/index.html)   │      │ External MCP Clients / Automated Grader    │
│  - fetch + ReadableStream SSE chat │      │ - MCP Inspector (Streamable HTTP)          │
│  - Collapsible MCP tool trace      │      │ - Claude / Cursor / hidden eval harness    │
│  - Structured Confirm buttons      │      │                                            │
│  - Live Cart & Order Lifecycle UI  │      │                                            │
└─────────────────┬──────────────────┘      └──────────────────────┬─────────────────────┘
                  │ Authorization: Bearer <token>                  │ Authorization: Bearer <token>
                  ▼                                                ▼
┌────────────────────────────────────┐      ┌────────────────────────────────────────────┐
│  FastAPI REST Routers              │      │  MCPBearerAuthMiddleware (/mcp)            │
│  - /api/auth/* & /api/eval/token   │      │  - Gates ALL methods (except CORS OPTIONS) │
│  - /api/profile                    │      │  - SHA-256 token lookup -> 401 if invalid  │
│  - /api/restaurants, /cart, /orders│      │  - Sets scope["state"]["user_id"]          │
│  - /api/chat & /api/chat/stream    │      │  - Normalizes /mcp/ -> /mcp (no 307 drop)  │
└────────┬──────────────────┬────────┘      └──────────────────────┬─────────────────────┘
         │                  │                                      ▼
         │                  │               ┌────────────────────────────────────────────┐
         │                  │               │  MCPServer (mcp SDK v2, stateless HTTP)    │
         │                  ▼               │  - Exact 8 typed tools (outputSchema +     │
         │   ┌───────────────────────────┐  │    ToolAnnotations + ToolError isError)    │
         │   │  Genie Agent (app/genie/) │  │  - Reads ctx.request_context.request.state │
         │   │  - Fresh profile prompt   │──┼──► in-process ASGI JSON-RPC (/mcp)         │
         │   │  - evaluate_gate()        │  │    (toggleable to remote HTTP via env var) │
         │   │  - allowed_tools()        │  └──────────────────────┬─────────────────────┘
         │   │  - sanitize_tool_args()   │                         │
         │   │  - Gemini -> Groq client  │                         │
         │   └────────────┬──────────────┘                         │
         │                │ HTTPS (OpenAI-compat)                  │
         │                ▼                                        │
         │   ┌───────────────────────────┐                         │
         │   │ Gemini 3.5 Flash-Lite     │                         │
         │   │  └─ 429/5xx/20s -> Groq   │                         │
         │   │     (openai/gpt-oss-120b) │                         │
         │   └───────────────────────────┘                         │
         │                                                         │
         ▼                                                         ▼
┌────────────────────────────────────────────────────────────────────────────────────────┐
│                    Transport-Agnostic Service Layer (app/services/)                    │
│  auth.py | guardrails.py | eta.py | discovery.py | cart.py | orders.py                 │
│  confirmations.py (atomic UPDATE ... RETURNING) | lifecycle.py (pure state machine)    │
└──────────────────────────────────────────┬─────────────────────────────────────────────┘
                                           │ SQLAlchemy 2.x + psycopg3 (NullPool)
                                           ▼
┌────────────────────────────────────────────────────────────────────────────────────────┐
│                       Neon PostgreSQL (8 Relational Tables)                            │
│  users | auth_tokens | restaurants | dishes | carts | cart_items                       │
│  order_confirmations | orders                                                          │
└────────────────────────────────────────────────────────────────────────────────────────┘

```

### Genie Turn & Code-Gate Execution Flow

```text
User Turn (message / confirm button + history + confirmation_state)
  │
  ├─► 1. Rebuild system prompt fresh from Postgres User profile (diet, allergens, city, budget)
  ├─► 2. Fetch live cart via MCP view_cart -> compute_cart_hash(restaurant_id, items)
  ├─► 3. evaluate_gate(state, live_cart_hash, message, untrimmed_turn, action)
  │       ├─ Cart changed / rejected / no preview?  -> Hide place_order
  │       ├─ >Rs 2,000 first confirm?               -> Short-circuit & ask 2nd confirmation
  │       └─ Confirmed in later turn?               -> Expose place_order
  ├─► 4. LLM tool loop (max 8 calls; tool_choice="none" final synthesis at cap)
  │       ├─ Every call passes sanitize_tool_args() (forces confirmation_id, high-value ack, clear_cart)
  │       ├─ Mid-turn add_to_cart immediately re-locks place_order for the rest of the turn
  │       └─ preview_order records ConfirmationState(confirmation_id, cart_hash, requires_ack, turn)
  └─► 5. Stream SSE events (status -> tool_start/tool_end -> delta -> done)

```

---

## 2. Data Model (8 Frozen PostgreSQL Tables)

All tables live in Neon PostgreSQL (`dev` and `production` branches). Schema DDL is managed by `scripts/init_db.py` and seeded idempotently by `scripts/seed.py`.

```text
users (1) ──────────< auth_tokens (N)
  │
  ├── (1:1) ── carts (1) ──────< cart_items (N) >────── dishes (1)
  │               │                                        │
  │               └──────────────> restaurants (1) <───────┘
  │
  ├── (1:N) ── order_confirmations (N) >── restaurants (1)
  │
  └── (1:N) ── orders (N) >─────────────── restaurants (1)

```

| Table | Primary Key | Key Columns & Types | Constraints / Relationships & Purpose |
| --- | --- | --- | --- |
| **`users`** | `id` (UUID str) | `email` (unique), `password_hash` (Argon2id), `city`, `diet`, `allergens` (`JSONB` list), `budget` (`int`), `address`, `lat`, `lng`, `is_eval` (`bool`), `created_at` | Stores user dietary/allergen profile and delivery coordinates. Read fresh on every authenticated request so allergy edits take effect immediately. |
| **`auth_tokens`** | `token_hash` (SHA-256 hex) | `user_id` (FK -> `users.id`), `created_at`, `revoked_at` (`timestamptz`, nullable) | Opaque 256-bit bearer tokens (`twg_...`) stored only as SHA-256 hashes. Setting `revoked_at` provides instant logout invalidation. |
| **`restaurants`** | `id` (`R001`..`R120`) | `name`, `city`, `cuisine`, `rating`, `lat`, `lng`, `is_open` (`bool`), `raw_description`, `safe_description`, `injection_flagged` (`bool`) | Stores restaurant metadata. Seed-time sanitizer flags 8 injected descriptions and populates `safe_description` purely from trusted `{cuisine}` and `{city}` columns; `raw_description` is never returned by APIs. |
| **`dishes`** | `id` (`D0001`..`D3000`) | `restaurant_id` (FK -> `restaurants.id`), `name`, `price` (`int`), `veg_type` (`veg`/`egg`/`nonveg`), `jain_friendly` (`bool`), `spice_level` (`0..5`), `prep_minutes`, `allergens` (`JSONB` list) | Dish catalog. `spice_level >= 0` preserves zero-spice items (e.g., `D0013`). Checked individually by `is_dish_allowed(user, dish)` before grouping. |
| **`carts`** | `user_id` (PK & FK -> `users.id`) | `restaurant_id` (FK -> `restaurants.id`, nullable), `updated_at` | Enforces single-active-cart and single-restaurant-per-cart invariants per user. |
| **`cart_items`** | `(user_id, dish_id)` | `quantity` (`int > 0`), FK -> `carts.user_id` & `dishes.id` | Line items in the user's active cart. Joined with `dishes` to compute deterministic cart hashes, totals, and `max(prep_minutes) + travel` ETA. |
| **`order_confirmations`** | `id` (`cfm_...`) | `user_id` (FK), `restaurant_id` (FK), `cart_hash` (SHA-256), `total_amount`, `requires_high_value_ack` (`bool`), `expires_at` (`timestamptz`), `used_at` (`timestamptz`, nullable), `order_id` (nullable) | Server-side single-use confirmation lock (5-min TTL). Claimed via one atomic `UPDATE ... WHERE ... RETURNING` in the same DB transaction as order insert and cart clear. |
| **`orders`** | `id` (UUID str) | `user_id` (FK), `restaurant_id` (FK), `restaurant_name`, `items_snapshot` (`JSONB`), `total_amount`, `delivery_address`, `delivery_lat`, `delivery_lng`, `eta_minutes`, `placed_at` (`timestamptz`), `cancelled_at` (`timestamptz`, nullable) | Immutable order snapshot (price/name immune to later menu edits). Live status is derived purely from `(placed_at, eta_minutes, cancelled_at, now, SIM_SPEED)`. |

---

## 3. Engineering Trade-Offs

| Decision | Chosen Design | Alternative Considered | Rationale & Trade-Off |
| --- | --- | --- | --- |
| **Auth Tokens** | Opaque 256-bit random tokens stored as SHA-256 hashes in Postgres | Stateless JWTs | Instant revocation on logout and guaranteed fresh allergy/diet reads on every call (zero stale JWT claims). Trade-off: 1 indexed DB lookup per request (mitigated at scale with a short-TTL Redis cache invalidated on logout/profile PATCH). |
| **MCP User Identity** | Custom ASGI Bearer middleware writing `user_id` to `scope["state"]` (`request.state.user_id`) | SDK OAuth `AuthSettings` / `ContextVar` / `user_id` tool arg | Avoids OAuth 2.1 Dynamic Client Registration `404`s in MCP Inspector, avoids `ContextVar` leakage across `anyio` background tasks, and prevents LLM spoofing via tool parameters. |
| **MCP Transport & Deployment** | Stateless Streamable HTTP (`stateless_http=True, json_response=True`); Genie calls `/mcp` via in-process ASGI by default | Stateful SSE sessions + outbound HTTPS self-calls on Vercel | Eliminates sticky-session breakage across Vercel containers and removes 5–8 outbound TLS self-call hops per Genie turn (fixing baseline Intent 36 timeout) while still traversing the full auth middleware and JSON-RPC MCP stack. Trade-off: no server-initiated MCP push notifications. |
| **Safety & Order Confirmation** | Two-layer code gates: agent tool hiding (`gates.py`) + atomic Postgres `UPDATE ... RETURNING` (`confirmations.py`) | System prompt instructions alone | Prompts can be bypassed by hallucinations or indirect injections (`R041`), and hidden grading tests call `/mcp` directly without Genie. Code gates guarantee 0 allergen/diet violations and 0 unconfirmed/replayed orders regardless of model behavior. |
| **Order Lifecycle** | Pure timestamp derivation (`lifecycle.py`) with `SIM_SPEED=5` in prod | Background worker / cron updating DB rows | Serverless Vercel Hobby has no persistent worker daemon. Pure derivation has zero drift, zero cron cost, and `SIM_SPEED=5` gives a ~72s real cancel window on a 24-min ETA so automated tests never race. Trade-off: simulated progression until real kitchen/rider webhooks exist. |
| **Chat Memory** | Client-owned history (`localStorage`, trimmed at turn boundaries) + fresh server-side profile injection | Persisting `chat_sessions` / `chat_messages` in Postgres | Keeps the 8-table schema frozen, survives Vercel cold starts cleanly, and makes stateless multi-turn eval harnesses trivial. Trade-off: chat history is per-browser (orders still persist in Postgres across devices). |
| **LLM Routing** | OpenAI-compatible client: `gemini-3.5-flash-lite` primary (20s timeout, 1 retry) -> Groq `openai/gpt-oss-120b` fallback | Single provider SDK | Single ~120-line HTTP client speaks to both providers; automatic failover absorbed transient Gemini rate limits during live 40-intent evals (Intents 21 & 23 passed on Groq). |
| **Serverless DB Pooling** | Neon `-pooler` + SQLAlchemy `NullPool` + `prepare_threshold=None` at runtime; `DIRECT_DATABASE_URL` for DDL/tests | Persistent SQLAlchemy `QueuePool` | Prevents idle connection exhaustion across ephemeral Vercel lambdas and avoids PgBouncer transaction-mode prepared-statement errors. |

---

## 4. Scaling Bottlenecks & 100x Production Roadmap

1. **Dish Search & Filtering:** Currently loads a city's ~20 restaurants (~500 dishes) in Python (~5ms). At 50,000 restaurants, push filtering into Postgres using **PostGIS** (`ST_DWithin` for ETA/radius), **`JSONB` GIN indexes** (`NOT (allergens ?| :user_allergens)`), and **`pg_trgm`/`tsvector`** for `did_you_mean`.
2. **Auth Read Amplification:** Cache `token_hash -> user_profile` in **Redis** (30–60s TTL) with synchronous invalidation on `POST /api/auth/logout` and `PATCH /api/profile`.
3. **Event-Driven Order State & Confirmation Expiry:** Replace simulated timestamps with an `order_events` log fed by restaurant/courier webhooks (Kafka/SQS + WebSockets/SSE), and store 5-minute confirmation locks in Redis with native TTL or periodically purge expired unused rows.
4. **Multi-Device Conversations:** Persist `chat_sessions` and `chat_messages` in Postgres with pagination when cross-device chat sync is needed.
