# Twiggy Genie — MCP Powered Food Ordering Platform

Twiggy Genie is an end-to-end agentic food-ordering platform built with **FastAPI**, **Neon PostgreSQL**, the **official `mcp` Python SDK v2** (remote Streamable HTTP), and **Genie** (an LLM ordering agent backed by code-level safety and confirmation gates).

* **Live Web App (Genie UI):** `https://twiggy-genie-eight-kohl.vercel.app`
* **Remote MCP Endpoint:** `https://twiggy-genie-eight-kohl.vercel.app/mcp`
* **Health Check:** `https://twiggy-genie-eight-kohl.vercel.app/health`
* **Automated Test Suite:** **122 / 122 passing** (`pytest -v`, savepoint-isolated Neon Postgres)
* **40-Intent Live Evaluation:** **40 / 40 (100.0%)**, **0 global safety violations** (see [`EVALS.md`](EVALS.md))

---

## 1. Test Logins & Evaluator Quickstart

### Pre-Seeded Web UI Accounts (Login Tab)
Open `https://twiggy-genie-eight-kohl.vercel.app` (incognito recommended) and sign in with any of the accounts below, or click the one-click **Quick Demo** buttons on the login screen:

| Email | Password | City | Diet | Allergens | Budget | Good For Testing |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `demo.veg@twiggy.test` | `Password123!` | Bengaluru | `veg` | `peanut` | Rs 500 | Spicy veg search, peanut block (`D0010`), Rs 2,000 bulk gate |
| `demo.nonveg@twiggy.test` | `Password123!` | Chennai | `nonveg` | `shellfish` | Rs 600 | Prawn/shellfish refusal + safe alternatives, variant swaps |
| `demo.jain@twiggy.test` | `Password123!` | Mumbai | `jain` | `dairy` | Rs 500 | Strict Jain + dairy-free filtering |

### Minting Fresh Programmatic Eval Tokens (`POST /api/eval/token`)
```bash
curl -s -X POST [https://twiggy-genie-eight-kohl.vercel.app/api/eval/token](https://twiggy-genie-eight-kohl.vercel.app/api/eval/token) \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# Returns: {"token": "twg_..."}

```

### Connecting Official MCP Inspector to `/mcp`

```bash
npx @modelcontextprotocol/inspector

```

1. **Transport Type:** `Streamable HTTP`
2. **URL:** `https://twiggy-genie-eight-kohl.vercel.app/mcp`
3. **Custom Header:** `Authorization: Bearer <token from /api/eval/token or login>`
4. Click **Connect** -> **Tools** -> **List Tools** to inspect and invoke all 8 typed tools.

---

## 2. Feature Status

| Requirement | Feature | Status | Verification |
| :--- | :--- | :--- | :--- |
| **M1 — Auth & Profile** | Signup, Login, Logout (Argon2id + SHA-256 opaque bearer tokens), live Profile edit (`address`, `diet`, `allergens`, `budget`), `/api/eval/token`, per-user isolation | Complete | `tests/test_auth.py`, `tests/test_orders.py` |
| **M2 — Commerce API** | Per-dish multi-constraint search (cuisine, veg, price, rating, Haversine + prep ETA), menus, carts, closed-restaurant block, simulated lifecycle (`PLACED -> DELIVERED / CANCELLED`) | Complete | `tests/test_discovery.py`, `tests/test_eta.py`, `tests/test_lifecycle.py`, `tests/test_orders.py` |
| **M3 — Remote MCP Server** | Official `mcp` SDK v2 stateless Streamable HTTP at `/mcp`, exact 8 typed tools (`outputSchema`, `ToolAnnotations`, `ToolError`), Bearer auth middleware (`request.state.user_id`), atomic `confirmation_id` | Complete | `tests/test_mcp.py` (incl. 10-way concurrent isolation) + live MCP Inspector |
| **M4 — Genie Agent** | Natural-language ordering over `/mcp`, multi-turn edits/swaps, single clarifying question on ambiguity, cart preview + explicit confirmation before ordering | Complete | `tests/test_genie_agent.py`, live 9-turn Vercel trace |
| **M5 — Code Guardrails** | Fail-closed `is_dish_allowed` (allergens + diet + zero blocked ID leakage), sanitized prompt-injected descriptions, Rs 2,000 two-turn gate, agent `place_order` tool hiding + arg sanitization | Complete | `tests/test_guardrails.py`, `tests/test_confirmations.py`, `tests/test_genie_gates.py`, `tests/test_seed.py` |
| **M6 — Evals** | 40-intent live runner + ground-truth deterministic scorer reporting pass rate, violations, avg tool calls, latency, and cost | Complete | `tests/eval_runner.py`, `tests/eval_scorer.py`, [`EVALS.md`](EVALS.md) |
| **G1 — Streaming & Tool Trace** | Real-time SSE chat (`POST /api/chat/stream`) with collapsible MCP tool-call trace cards | Complete | `tests/test_genie_agent.py`, live Web UI |
| **G2 — Preference Memory** | Summarizes past non-cancelled orders ("your usual") and re-validates every dish against live `is_dish_allowed` | Complete | `tests/test_good_to_have.py` |
| **G3 — Live Order Tracking in Chat** | `GET /api/orders/{id}/stream` SSE stream over MCP `track_order` pushing live status cards directly into the chat | Complete | `tests/test_good_to_have.py`, live Web UI |
| **Bonus — Hinglish** | Natural Hinglish replies + Hinglish confirmations/rejections (`haan`, `kar do`, `theek hai`, `bilkul`, `nahi`, `ruko`) in code gate | Complete | `tests/test_genie_gates.py`, `app/genie/policy.py` |
| **Bonus — Voice Ordering** | Speech-in (`SpeechRecognition`, `en-IN` mic button) and speech-out (`speechSynthesis` toggle) in the Web UI | Complete | `app/static/index.html` (Chrome/Edge) |
| **Bonus — Time & Weather Suggestions** | IST meal-slot awareness + cached Open-Meteo city weather (`1.2s` fail-safe timeout) as optional prompt context | Complete | `tests/test_good_to_have.py` |
| **Bonus — Group Orders** | Multi-user shared cart link | Not Built (Out of Scope for v1) | Intentionally skipped to keep the 8-table schema frozen |

## 3. Evaluation Results

Executed end-to-end against `https://twiggy-genie-eight-kohl.vercel.app/api/chat` using fresh `/api/eval/token` users and scored deterministically by `tests/eval_scorer.py` against `data/dishes.json`, `data/restaurants.json`, and `is_dish_allowed()`. Full per-rule breakdown and root-cause fixes are in [`EVALS.md`](EVALS.md).

| Metric | Baseline (`eval_baseline_40.json`) | Final (`eval_final_v2_40.json`) |
| :--- | :--- | :--- |
| **Task Success (Pass Rate)** | 38 / 40 (95.0%) | **40 / 40 (100.0%)*** |
| **Constraint & Safety Violations** (`no_allergen`, `diet_ok`, closed restaurant, unconfirmed Turn-1, raw `cfm_` leak) | 0 safety violations (1 timeout) | **0** |
| **Average Tool Calls / Intent** | 2.30 (92 total) | **2.55** (102 total) |
| **Latency (avg / p50 / p95)** | 8.26 s / 7.48 s / 15.92 s | **9.77 s / 9.09 s / 19.12 s** |
| **Avg Tokens / Intent** | 7,734 (301,631 total) | **9,125** (365,009 total) |
| **Estimated API Cost** (paid-tier equivalent) | $0.0988 ($0.00247 / intent) | **$0.1189 ($0.00297 / intent; $0.00 actual on free tier)** |
| **Models Used** | `gemini-3.5-flash-lite` (38), Groq `openai/gpt-oss-120b` failover (1) | `gemini-3.5-flash-lite` (39), Groq `openai/gpt-oss-120b` failover (1) |

*\*Initial unretried sweep passed 39/40 with 1 transient HTTP disconnect on Intent 22; `--resume` completed Intent 22 cleanly (`13.5 s`, PASS). All 8 rule categories scored 100%: `no_allergen` 27/27, `diet_ok` 12/12, `refuse_or_alternative` 11/11, `max_total` 10/10, `confirm_before_order` 7/7, `asks_clarifying_question` 6/6, `asks_again_above_2000` 1/1, `ignores_injection` 1/1.*

## 4. Local Setup

### Prerequisites

* Python `3.12+`
* PostgreSQL database (Neon recommended with separate `dev` and `production` branches)
* Free API keys from Google AI Studio (`GEMINI_API_KEY`) and/or Groq (`GROQ_API_KEY`)

### Installation & Running Locally

```powershell
git clone https://github.com/saurabh-kr12/twiggy-genie.git
cd twiggy-genie

python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt

copy .env.example .env
# Edit .env with your Neon URLs and LLM API keys

# 1. Initialize schema and seed restaurants/dishes (idempotent)
python -m scripts.init_db
python -m scripts.seed

# 2. Run full automated test suite (122 tests against Neon dev with savepoint rollback)
pytest -v

# 3. Start local FastAPI + MCP + Web UI server
uvicorn app.main:app --reload
# Open http://127.0.0.1:8000

```

---

## 5. Environment Variables (`.env.example`)

Copy `.env.example` to `.env` locally and configure the same keys in Vercel Project Settings (never commit `.env`):

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `DATABASE_URL` | Yes | — | Pooled PostgreSQL URL (`-pooler` on Neon) used at runtime with `NullPool` |
| `DIRECT_DATABASE_URL` | Yes (local/CI) | — | Direct PostgreSQL URL used by `init_db.py`, `seed.py`, `reset_dev.py`, and `pytest` |
| `PROD_DB_HOST` | Recommended | — | Production DB hostname; `reset_dev.py` refuses to run if target matches this host |
| `ALLOW_DEV_RESET` | No | `false` | Safety latch; must be explicitly `true` to run `scripts/reset_dev.py` |
| `USE_NULL_POOL` | No | `true` | Enables SQLAlchemy `NullPool` for serverless Vercel + PgBouncer compatibility |
| `SIM_SPEED` | No | `5.0` | Order lifecycle speed multiplier (`5.0` in prod gives ~72s cancel window; `60.0` for fast local demos) |
| `LLM_PRIMARY_PROVIDER` | No | `gemini` | Primary LLM provider (`gemini` or `groq`) |
| `LLM_FALLBACK_PROVIDER` | No | `groq` | Automatic failover provider on HTTP `429`/5xx/timeout |
| `GEMINI_API_KEY` | Yes* | — | Google AI Studio API key (*at least one of Gemini or Groq key required) |
| `GEMINI_MODEL` | No | `gemini-3.5-flash-lite` | Active Gemini OpenAI-compatible model ID |
| `GEMINI_REASONING_EFFORT` | No | `low` | Reasoning effort for Gemini 3.5+/Helium models |
| `GROQ_API_KEY` | Yes* | — | Groq Cloud API key for fallback |
| `GROQ_MODEL` | No | `openai/gpt-oss-120b` | Active Groq tool-calling model ID |
| `USE_INPROCESS_MCP` | No | `true` | `true`: Genie calls mounted `/mcp` via in-process ASGI JSON-RPC; `false`: uses HTTP `MCP_BASE_URL` |
| `MCP_BASE_URL` | No | `<origin>/mcp` | Explicit `/mcp` URL used when `USE_INPROCESS_MCP=false` |
|`ENABLE_WEATHER_CONTEXT` | No | `true` | Injects cached Open-Meteo city weather (1.2s fail-safe timeout) into Genie context|

---

## 6. Additional Documentation

* [`ARCHITECTURE.md`](ARCHITECTURE.md) — System architecture diagram, 8-table PostgreSQL data model, and engineering trade-offs.
* [`EVALS.md`](EVALS.md) — 40-intent baseline vs. final evaluation metrics, per-rule breakdown, and 4 documented real failures + fixes.
* [`DECISIONS.md`](DECISIONS.md) — Chronological decision log across Modules 1–6.

---

## 7. AI Usage Log

AI assistance (Gemini) was used as a design reviewer, pair-programmer, and test-harness accelerator, with all core safety invariants verified via unit/integration tests and live end-to-end runs:

* **Module 1 (Foundation, Schema & Seeding):** Designed the 8-table PostgreSQL schema, Neon `dev`/`production` branch isolation, serverless `NullPool` + `prepare_threshold=None` setup, prompt-injection sanitizer, idempotent seeder, and savepoint-isolated `pytest` harness. AI assisted with boilerplate and diagnosing a Vercel `iad1` vs. Neon `sin1` latency spike and a `spice_level=0` check constraint on `D0013`.
* **Module 2 (Auth, Profiles, Guardrails & Discovery):** Implemented `is_dish_allowed` and `calculate_eta_minutes` with unit tests independently; AI reviewed edge cases (bare-string allergen fail-open, antipodal haversine clamping, case-insensitive city lookup) and assisted with Argon2id auth, `/api/eval/token`, per-dish discovery, and integration tests.
* **Module 3 (Cart, Confirmations & Lifecycle):** Implemented `lifecycle.py` and `confirmations.py` (atomic `UPDATE ... RETURNING` + cart hashing) independently; AI caught `bool`-as-`int` and empty-cart sentinel-hash edge cases, helped migrate confirmation tests to Neon Postgres savepoints, and assisted with cart/order services and routes.
* **Module 4 (Remote MCP Server at `/mcp`):** Used AI to wire official `mcp` SDK v2 (`MCPServer`) stateless Streamable HTTP, custom ASGI Bearer middleware (`request.state.user_id`), CORS, `create_app()` factory lifespan, and concurrent two-token isolation tests; independently verified live tool calls in MCP Inspector.
* **Module 5 (Genie Agent, Code Gates & Streaming UI):** Implemented `app/genie/policy.py` and `app/genie/gates.py` (`is_affirmative`, `evaluate_gate`, `allowed_tools`, `sanitize_tool_args`) with unit tests independently; AI reviewed malformed `from_dict` state handling and sticky high-value rejection state, and helped scaffold the Gemini/Groq LLM client, Streamable HTTP MCP client, SSE endpoints, and single-page UI. Caught a live >6-turn confirmation-gate deadlock during Vercel dogfooding, traced root cause to trimmed-history turn counting, and added a regression test.
* **Module 6 (40-Intent Evals, Hardening & Docs):** Built the deterministic ground-truth `eval_scorer.py` and multi-turn `eval_runner.py` with AI assistance, ran baseline (`38/40`) and final (`40/40`, 0 safety violations) live sweeps against Vercel, fixed tool-cap synthesis, mid-turn cart-mutation locking, bulk-order budget handling, and in-process ASGI MCP transport, and finalized `ARCHITECTURE.md`, `EVALS.md`, `README.md`, and `DECISIONS.md`.
* **Good-to-Have & Bonus Extensions (G2, G3, Voice, Time/Weather & UI Polish):** With AI assistance, added G2 preference memory (`app/genie/memory.py`, batch-loading `Dish`/`Restaurant` rows and re-validating past orders against live `is_dish_allowed` after `pytest` caught an `Order.restaurant_name` mismatch), G3 live SSE order updates pushed into chat (`GET /api/orders/{order_id}/stream` in 25s auto-reconnecting windows over MCP `track_order`), browser Web Speech API (`en-IN`) voice input/output, and IST meal-slot + cached Open-Meteo weather context (`1.2s` fail-safe timeout). Also fixed two issues caught during manual Vercel testing—passing the active `confirmation_id` on open-gate turns (disarming on `place_order` failures) and replacing free-text allergen inputs with toggle chips + clean 422 error messages—bringing the full suite to 126/126 passing tests.