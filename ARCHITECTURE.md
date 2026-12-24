# Architecture

## Overview

One deployable FastAPI application with clear modules. A background dispatch worker runs inside the same process
(an asyncio task), so there is a single service to deploy. PostgreSQL holds the source of truth. Redis holds fast,
disposable data: rider locations, the dispatch queue and live-tracking messages.

```mermaid
flowchart LR
    C[Customer] -->|REST + SSE| API
    RS[Restaurant] -->|REST| API
    R[Rider] -->|REST| API
    P[Payment provider] -->|signed webhook| API
    subgraph App[One FastAPI deployable]
        API[HTTP API]
        W[Dispatch worker<br/>asyncio task]
    end
    API --> PG[(PostgreSQL)]
    W --> PG
    API --> RD[(Redis)]
    W --> RD
    RD -. pub/sub .-> API
```

## Modules (`app/`)

| Module | Responsibility |
|---|---|
| `routers/` | HTTP endpoints: auth, orders, riders, payments, tracking, support, eval hooks |
| `state_machine.py` | Legal order transitions and who may perform them |
| `dispatch.py` | Offers, accepting offers, worker loop |
| `locations.py` | Rider positions in Redis GEO, offline detection |
| `tracking.py`, `eta.py` | SSE stream, Redis pub/sub fan-out, ETA estimate |
| `support/` | AI support: tools, agent loop, delay classifier |
| `activity.py` | Lets the worker sleep when the API is idle |

## Data model (PostgreSQL)

| Table | Important columns |
|---|---|
| `users` | id, email, role (customer / restaurant / rider / admin), restaurant `lat`/`lng`, rider `rider_capacity` and `active_orders` |
| `orders` | id, customer_id, restaurant_id, rider_id (null until assigned), status, items (JSON), total, pickup and dropoff coordinates, `paid`, `idempotency_key` |
| `offers` | id, order_id, rider_id, status (PENDING / ACCEPTED / EXPIRED), expires_at |
| `payment_events` | provider event id (primary key), order_id, amount |

Constraints that carry the safety guarantees:

- `UNIQUE (customer_id, idempotency_key)` on `orders`: a retried order request returns the same order.
- Partial unique index on `offers (order_id) WHERE status = 'PENDING'`: at most one open offer per order.
- `payment_events.id` primary key: a webhook event can only be processed once.

## Key flows

**Order and payment.** The customer creates an order (`PLACED`). The payment provider calls the webhook; after the
signature, timestamp and amount checks the order is marked paid. Only then may the restaurant accept it.

**Dispatch.** When the restaurant marks an order `READY`, its id is pushed to a Redis list. The worker pops it and finds the
nearest online riders with a Redis `GEOSEARCH` around the restaurant (5 km). It skips riders with no spare capacity,
counting held orders plus pending offers, and creates one pending offer for the nearest. If the rider does not accept
within 30 seconds the offer expires and the order moves to the next rider. A reconcile step every second re-offers
any READY order that has no pending offer, so a lost queue message or an empty radius never strands an order.

**Accepting an offer** is one database transaction with three conditional updates:
1. `UPDATE offers SET status = 'ACCEPTED' WHERE id = ? AND status = 'PENDING' AND expires_at > now()`
2. `UPDATE users SET active_orders = active_orders + 1 WHERE id = ? AND active_orders < rider_capacity`
3. `UPDATE orders SET rider_id = ? WHERE id = ? AND rider_id IS NULL AND status = 'READY'`

If any update matches no row, everything rolls back. Because the checks are part of the `UPDATE` statements, they are
atomic in PostgreSQL even with many workers or app instances.

**Live tracking.** A rider ping is one Redis pipeline (`GEOADD` + `ZADD`). The rider's active orders are kept in a Redis set,
so the ping is published to exactly those orders' channels without a SQL query. Each SSE connection subscribes to its
order's channel, subscribes before reading the current state (so no event is missed), and sends the full state with
every event. Status changes carry the new status in the message, so clients see every transition in order.

**AI support.** The model can only read data through three tools (`get_order_details`, `get_live_tracking`,
`get_delay_analysis`), and each tool checks that the order belongs to the caller. An answer is accepted only when the model
really called a tool and does not claim `delivered` or `cancelled` against the real status. Otherwise (no key, an error,
a rejected answer) a rule-based answer is built from the same data. Delay reasons for ops are classified by plain code
from real timings, so they are repeatable.

## Answers to the walkthrough questions

**How is double assignment prevented?** By the database, not by application checks: one pending offer per order (partial
unique index), and the compare-and-set updates above in a single transaction. This holds with parallel workers and
parallel requests (see `test_parallel_accepts_cannot_exceed_capacity` and the simulator).

**What happens when a rider accepts after the timeout?** The accept updates only offers that are still `PENDING` and not expired.
A late accept matches nothing and gets `409 offer_expired`, while the order has already moved to the next rider.

**How do location writes scale?** A ping touches only Redis, in one round trip, O(log N). SQL is never written for a ping. At
100 riders pinging every 5 seconds that is about 20 writes per second. A GEO set can be sharded by city if one Redis is
not enough.

## Trade-offs and what I would do next

- **One process runs API and worker.** Simple to deploy. Several instances would also work, because every dispatch step is
  guarded by database constraints, but the worker would then be moved to its own service.
- **Redis is treated as disposable.** If it restarts, riders reappear within 5 seconds (their next ping), lost queue messages are
  recovered by the reconcile step, and only the tracking set for active orders is not rebuilt.
- **ETA is straight-line distance x 1.3 at 20 km/h.** A routing service would be more accurate.
- **Reconcile polls the database every second while the API is busy.** It is switched off when the API is idle, to let a
  serverless database sleep. A Postgres `LISTEN/NOTIFY` or a dedicated queue would remove the polling.
- **Users are cached in memory for 30 seconds** to avoid one database read per request (riders poll every second).
- **Not built:** batching two orders on one route, surge-aware assignment, rate limiting, and database migrations (tables are
  created at startup; Alembic would be next).