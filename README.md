# Tomato Live: order dispatch and live tracking backend

Backend for a food-delivery service: orders, payments, rider dispatch, live tracking and an AI support endpoint.
Built with FastAPI, PostgreSQL, Redis and Server-Sent Events.

- **Live API:** https://YOUR-SERVICE.onrender.com
- **API docs (OpenAPI):** https://YOUR-SERVICE.onrender.com/docs
- **Architecture:** see [ARCHITECTURE.md](ARCHITECTURE.md)

> The free hosting plan may need up to a minute to wake up after a long idle period.

## Quick start (local)

Requires Python 3.11+. No Docker needed: locally the app uses SQLite and an in-memory Redis.

```bash
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env          # macOS/Linux: cp .env.example .env
uvicorn app.main:app --reload
```
Open http://127.0.0.1:8000/docs. Run the tests with `python -m pytest -q` (45 tests).
To run them against PostgreSQL: set `TEST_DATABASE_URL=postgresql://user:pass@host/db`.

## Configuration (`.env`, see `.env.example`)

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | SQLite for local work, PostgreSQL in production (`postgres://` and `?sslmode=require` URLs are accepted) |
| `REDIS_URL` | `memory://` for local work, a real Redis URL in production |
| `JWT_SECRET` | Signs login tokens |
| `WEBHOOK_SECRET` | Payment webhook secret. Set to `whsec_aiopen_r2_test` on the deployment |
| `ENABLE_EVAL` | `true` enables `POST /api/eval/actors` (test hook) |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | An admin user is created at startup |
| `ANTHROPIC_API_KEY`, `LLM_MODEL` | Optional. Without a key, `/api/support/ask` answers from rules over the same real data |

## Test logins

| Role | How to get one |
|---|---|
| admin | `admin@tomato.local` / `YOUR-DEMO-ADMIN-PASSWORD` (a throwaway password used only on this demo deployment) |
| customer, restaurant, rider | `POST /api/auth/register` (restaurants must send `lat` and `lng`), or create many at once with `POST /api/eval/actors` |

Log in with `POST /api/auth/login` and send the token as `Authorization: Bearer <token>`.

## API overview

| Area | Endpoint |
|---|---|
| Auth | `POST /api/auth/register`, `POST /api/auth/login`, `GET /api/auth/me` |
| Orders | `POST /api/orders` (header `Idempotency-Key`), `GET /api/orders/{id}`, `POST /api/orders/{id}/status` |
| Live tracking | `GET /api/orders/{id}/track` (SSE, see below) |
| Riders | `POST /api/riders/{id}/location`, `GET /api/riders/{id}/location`, `GET /api/riders/{id}/offers`, `POST /api/riders/{id}/offers/{offerId}/accept`, `GET /api/riders/nearby` (admin) |
| Payments | `POST /api/payments/webhook` |
| AI support | `POST /api/support/ask`, `GET /api/ops/delays` (admin) |
| Test hook | `POST /api/eval/actors` |
| Meta | `GET /health`, `GET /docs` |

Every error has the same shape: `{"error": {"code": "...", "message": "...", "details": ...}}`.

### Order lifecycle

`PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED`, and `CANCELLED` from PLACED, ACCEPTED or READY (customers only before READY).
The restaurant can accept only after the payment webhook marked the order paid (otherwise `402 payment_required`).

### Live tracking (SSE)

`GET /api/orders/{id}/track` with `Authorization: Bearer <token>` (browsers can use `?token=<jwt>` because `EventSource` cannot set headers).
Allowed: the order's customer and restaurant, its assigned rider, and admins.

Events: `snapshot` (first message), `status` (order changed, rider assigned), `location` (rider moved). Each event carries the full state:

```json
{"type": "location", "order_id": "...", "status": "PICKED_UP",
 "rider": {"id": "...", "lat": 28.46, "lng": 77.03}, "eta_seconds": 540, "eta_minutes": 9, "ts": 1766500000.1}
```
The stream ends after `DELIVERED` or `CANCELLED`. ETA = straight-line distance x 1.3 at 20 km/h.

### Payment webhook

`POST /api/payments/webhook`, header `X-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>`.
Forged, tampered, missing and old (over 5 minutes) signatures are rejected with `400`. A replayed event id is acknowledged with `200 {"status": "duplicate"}` and changes nothing.
`python scripts/send_webhook.py ORDER_ID AMOUNT [BASE_URL]` plays the payment provider.

## Feature status

| Requirement | Status |
|---|---|
| M1 Auth and roles (JWT), validation, one error format | Done |
| M2 Order state machine, idempotent order creation | Done |
| M3 Rider locations in Redis GEO, offline after 60 s | Done |
| M4 Dispatch: nearest rider, 30 s offers, no double assignment, capacity respected | Done |
| M5 Live tracking (SSE) with ETA | Done |
| M6 Signed payment webhook, idempotent, gates order acceptance | Done |
| M7 AI support with tool calls, grounded answers, delay classification for ops | Done. The real model is used when `ANTHROPIC_API_KEY` is set; otherwise a rule-based answer from the same data |
| G1 Tests for dispatch races | Done (`tests/test_dispatch.py`) |
| G2 Simulator | Done (`scripts/simulate.py`) |
| Bonus: batching, surge, rate limiting | Not implemented |

## Testing and load

- `python -m pytest -q`: 45 tests, including a race test (4 parallel accepts for a rider with capacity 2), time-travel tests for the 30 s offer timeout and the 60 s offline rule, and webhook forgery/replay tests. The suite passes on SQLite and on PostgreSQL.
- `python scripts/simulate.py --base-url <url>`: creates riders, restaurants and customers through the test hook, sends orders, moves riders, and checks that no order is accepted twice and no rider exceeds capacity. A local run with 100 riders and 300 orders over 120 s on PostgreSQL delivered all 300 orders with 0 double assignments, 0 capacity violations and an average of 0.5 s from READY to assigned.

## AI usage log

I used Claude (Anthropic, claude.ai chat) as a coding assistant throughout this project:

- Proposed the architecture and the order of the build steps.
- Generated first versions of the code and tests for each step, which I ran and committed one step at a time.
- Helped diagnose test failures and environment problems that I hit on my machine (Windows file locking, Git remote setup, indentation errors from copy-paste).
- Wrote the load simulator and these documents.

The deployed AI support feature itself can call Claude through the Anthropic API when a key is configured.
I ran every step locally, ran the full test suite after each one, and wrote the final configuration and deployment myself.