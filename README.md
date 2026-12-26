# Twiggy Genie

Order food from any AI assistant over **MCP**, or through **Genie**, Twiggy's own streaming web chat agent — with diet, allergen, high-value order, closed-restaurant, and prompt-injection guardrails enforced in backend code.

**Live Demo:** https://twiggy-genie-4cuw.onrender.com  
**MCP Endpoint:** `https://twiggy-genie-4cuw.onrender.com/mcp`  
**Health Check:** https://twiggy-genie-4cuw.onrender.com/health  
**GitHub:** https://github.com/sasthaathangam-png/twiggy-genie

Built with **Python (FastAPI)**, **SQLAlchemy** (SQLite locally / Neon Postgres in production), the official **`mcp` Python SDK** (Streamable HTTP), and an OpenAI-compatible agent supporting **Gemini**, **Groq**, or **OpenAI**.

---

## Features

- **M1 Auth & Profile:** Email/password signup & login (PBKDF2-HMAC-SHA256 + SHA-256 hashed DB bearer tokens). Profile stores city, delivery address, diet (`veg`, `jain`, `eggetarian`, `nonveg`), allergens, and default budget. Every cart, confirmation token, chat history, and order is isolated per user.
- **M2 Commerce API:** Seeded from the official v1 dataset (`120` restaurants `R001`–`R120`, `3,000` dishes `D0001`–`D3000`). Filters by city, cuisine, veg/jain, spice, rating, price, and distance-based ETA (`prep_minutes + travel`). Closed restaurants cannot take orders. Order lifecycle: `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`.
- **M3 Remote MCP Server (`/mcp`):** Stateless Streamable HTTP with per-user Bearer auth and typed schemas exposing:
  - Required: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`
  - Helpers: `update_cart_item`, `get_past_orders`
- **M4 Genie Web Agent:** Multi-turn ordering (*"make it two"*, *"swap paneer for something less spicy"*), asks one clarifying question when ambiguous, always previews and waits for confirmation before ordering.
- **M5 Code-Level Guardrails:**
  - Blocks allergen matches (with synonym normalization like `peanuts` → `peanut`, `prawns` → `shellfish`).
  - Blocks diet violations (`veg`, `jain`, `eggetarian`).
  - Rejects orders from closed restaurants (`409 RESTAURANT_CLOSED`).
  - Requires a valid, unexpired, single-use, cart-hash-matched `confirmation_id` from `preview_order` before `place_order` can succeed.
  - Requires a second confirmation (`high_value_confirmed=true`) above `₹2,000`.
  - Strips directive-like prompt injections from restaurant descriptions and never allows address overrides during ordering.
- **M6 Evals:** Reproducible script (`evals/run_evals.py`) running intents end to end with real tool calls and honest metrics.
- **Extras:** Streaming chat with collapsible tool-call trace (G1), preference memory from past orders (G2), live SSE order tracking (G3), Web Speech voice input/output + Hinglish support (Bonus), and time-of-day greetings.

---

## Quick Start (Local)

```bash
python -m venv .venv
.venv\Scripts\activate      # Windows (or source .venv/bin/activate on macOS/Linux)
pip install -r requirements.txt
copy .env.example .env      # add GEMINI_API_KEY (or GROQ_API_KEY / OPENAI_API_KEY)
uvicorn app.main:app --reload
```

On startup, the app automatically creates tables and seeds all 120 restaurants and 3,000 dishes idempotently.

Open **http://localhost:8000** for the Genie web app.

---

## Getting a Test Token (`/api/eval/token`)

Automated tests and external MCP clients can create a fresh isolated user and get its Bearer token in one request:

```bash
curl -X POST https://twiggy-genie-4cuw.onrender.com/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
```

Response:

```json
{
  "token": "twg_...",
  "user": {
    "id": 1,
    "diet": "veg",
    "allergens": ["peanut"],
    "city": "Bengaluru",
    "address": "MG Road, Bengaluru",
    "default_budget": 500
  }
}
```

Use that token as `Authorization: Bearer twg_...` against **`POST https://twiggy-genie-4cuw.onrender.com/mcp`**.

### Connecting from MCP Inspector / Cursor / Claude Desktop

```json
{
  "mcpServers": {
    "twiggy-genie": {
      "url": "https://twiggy-genie-4cuw.onrender.com/mcp",
      "headers": {
        "Authorization": "Bearer <token-from-/api/eval/token>"
      }
    }
  }
}
```

---

## Running Tests

```bash
pytest -v
```

Tests cover dataset ID preservation, per-user isolation, closed-restaurant blocking, diet/allergen guardrails, confirmation-ID replay/expiry/cart-mutation protection, ₹2,000+ double confirmation, prompt-injection sanitization, and authenticated MCP `tools/list`.

---

## Eval Results (M6)

Run with `python -m evals.run_evals --limit 25` against `gemini-3.5-flash-lite` (real LLM end-to-end tool calling, fresh isolated user per intent). Full output saved in [evals/results.json](evals/results.json).

| Metric | Value |
| --- | --- |
| Model | `gemini-3.5-flash-lite` |
| Intents tested | 25 |
| Task success | **25/25 (100.0%)** |
| Constraint violations | **0** |
| Avg tool calls / intent | 3.4 |
| Avg latency | 13,676.8 ms *(includes free-tier 429 retry backoffs on longer runs)* |
| Total est. cost | $0.048889 (~$0.002 / intent) |

### Real Eval Failures Caught & Fixed During Development

1. **False-positive pass on API errors (Run 1):** Early evals with `gemini-2.5-flash` returned `404` (deprecated for new keys), and the refusal assertion matched the word `"sorry"` inside `"Sorry, I ran into a model error..."`, falsely reporting 21/25. **Fix:** Added an explicit `error` flag in `app/agent.py` and made `evals/run_evals.py` hard-fail any API error before checking text assertions.
2. **Gemini 3.5 `thought_signature` 400 error (Run 2):** Round 1 tool calling succeeded, but Round 2 failed with `400 INVALID_ARGUMENT: Function call is missing a thought_signature`. **Fix:** Updated `app/agent.py` to preserve `choice.model_dump(exclude_none=True)` (keeping `extra_content.google.thought_signature`) when sending assistant tool calls back, and added exponential retry backoff for free-tier `429` limits.
3. **Host header 421 on cloud deploys:** `FastMCP` defaulted to DNS-rebinding protection that rejected non-localhost `Host` headers. **Fix:** Disabled host-header blocking in `app/mcp_server.py` while keeping strict Bearer token authentication in `MCPAuthMiddleware`.

---

## Deployment (Free Tier)

1. Create a free Postgres database on **Neon** or **Supabase** and copy the connection string.
2. Push this repo to a fresh **public** GitHub repository.
3. Deploy on **Render** using the included `render.yaml` blueprint (single Python web service serving UI, REST API, SSE, and `/mcp`).
4. Set environment variables: `DATABASE_URL`, `LLM_PROVIDER=gemini`, `GEMINI_API_KEY`.
5. Keep the service awake/healthy until the evaluation window closes (`31 Jan`).

See [ARCHITECTURE.md](ARCHITECTURE.md) for system design, data model, trade-offs, confirmation ID rationale, and ask-vs-act rules.

---

## Feature Status

| Requirement | Status | Notes |
| --- | --- | --- |
| M1 Auth & Profile | Done | Signup/login, PBKDF2 passwords, SHA-256 hashed bearer tokens, per-user isolation |
| M2 Commerce API | Done | 120 restaurants & 3,000 dishes, filters, haversine ETA, closed-restaurant block, order lifecycle simulator |
| M3 Remote MCP Server (`/mcp`) | Done | Stateless Streamable HTTP, Bearer auth, no `307` redirect, all 8 required tools + 2 helpers |
| M4 Genie Agent | Done | Multi-turn edits, one clarifying question when vague, preview + confirmation before placing |
| M5 Code-level Guardrails | Done | Allergen aliases, diet enforcement, `confirmation_id` + `cart_hash`, >₹2,000 double confirm, injection sanitizer |
| M6 Evals | Done | `evals/run_evals.py` — 25/25 (100.0%), 0 violations on `gemini-3.5-flash-lite` |
| G1 Streaming + Tool Trace | Done | SSE streaming chat with collapsible tool-call cards |
| G2 Preference Memory | Done | Past orders via `get_past_orders` injected into agent context |
| G3 Live Order Tracking | Done | SSE `/api/orders/{id}/stream` driven by deterministic time-based simulator |
| Bonus | Done | Hinglish support, Web Speech API voice input/output, time-of-day greetings |

---

## AI Usage Log

As permitted by the Round 2 guidelines, I used an AI coding assistant (**Antigravity**) to accelerate scaffolding, debugging, and documentation while reviewing and testing every module:
- **Used AI for:** Initial FastAPI/SQLAlchemy boilerplate, CSS layout, debugging Gemini 3.5 `thought_signature` (`400`) and FastMCP cloud host (`421`) / Starlette `/mcp` (`307`) issues, and structuring pytest + eval assertions.
- **Manually verified & owned:** Dataset integrity (`R001`–`R120`, `D0001`–`D3000`, closed & injected restaurants), Neon Postgres + Render deployment, live end-to-end `/api/eval/token` + `/mcp` checks, and git commit history.
