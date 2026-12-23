"""Load simulator: many customers, restaurants and moving riders against a running server.

Usage:
    python scripts/simulate.py                       # 100 riders, 200 orders over 120 s, local server
    python scripts/simulate.py --base-url https://your-app.example.com --orders 300 --duration 120

The server must run with ENABLE_EVAL=true (it creates the test users through /api/eval/actors).
The script checks the rules that must never break:
  * an order is accepted by exactly one rider (no double assignment)
  * a rider never holds more orders than their capacity
and prints how quickly orders were assigned. The exit code is 1 if a rule was broken.
"""
import argparse
import asyncio
import hashlib
import hmac
import json
import os
import random
import statistics
import sys
import time
import uuid
from collections import Counter, defaultdict

import httpx

parser = argparse.ArgumentParser()
parser.add_argument("--base-url", default="http://127.0.0.1:8000")
parser.add_argument("--orders", type=int, default=200)
parser.add_argument("--riders", type=int, default=100)
parser.add_argument("--restaurants", type=int, default=10)
parser.add_argument("--customers", type=int, default=50)
parser.add_argument("--duration", type=float, default=120, help="seconds over which the orders arrive")
parser.add_argument("--ping-interval", type=float, default=5, help="seconds between rider location pings")
parser.add_argument("--capacity", type=int, default=2)
parser.add_argument("--webhook-secret", default=os.environ.get("WEBHOOK_SECRET", "whsec_aiopen_r2_test"))
args = parser.parse_args()

CENTER = {"lat": 28.4595, "lng": 77.0266}  # Gurugram

# Results collected while the simulation runs
accepted_by = defaultdict(list)    # order_id -> riders whose accept succeeded
held = defaultdict(set)            # rider_id -> orders the rider holds right now
max_held = Counter()               # rider_id -> most orders held at the same time
ready_at, assigned_at, delivered = {}, {}, {}
http_errors = Counter()


def bearer(actor):
    return {"Authorization": f"Bearer {actor['token']}"}


async def call(client, method, url, **kwargs):
    r = await client.request(method, url, **kwargs)
    if r.status_code >= 400:
        http_errors[f"{method} {url.split('/')[2] if url.startswith('/api/') else url} -> {r.status_code}"] += 1
    return r


async def deliver(client, rider, order_id):
    """The rider picks the order up and delivers it."""
    await asyncio.sleep(random.uniform(2, 4))
    await call(client, "POST", f"/api/orders/{order_id}/status", json={"status": "PICKED_UP"}, headers=bearer(rider))
    await asyncio.sleep(random.uniform(3, 6))
    r = await call(client, "POST", f"/api/orders/{order_id}/status", json={"status": "DELIVERED"}, headers=bearer(rider))
    if r.status_code == 200:
        held[rider["id"]].discard(order_id)
        delivered[order_id].set()


async def rider_loop(client, rider, stop):
    lat = CENTER["lat"] + random.uniform(-0.01, 0.01)
    lng = CENTER["lng"] + random.uniform(-0.01, 0.01)
    next_ping = 0.0
    while not stop.is_set():
        if time.time() >= next_ping:
            lat, lng = lat + random.uniform(-0.0005, 0.0005), lng + random.uniform(-0.0005, 0.0005)
            await call(client, "POST", f"/api/riders/{rider['id']}/location", json={"lat": lat, "lng": lng},
                       headers=bearer(rider))
            next_ping = time.time() + args.ping_interval
        r = await call(client, "GET", f"/api/riders/{rider['id']}/offers", headers=bearer(rider))
        for offer in (r.json().get("offers", []) if r.status_code == 200 else []):
            a = await call(client, "POST", f"/api/riders/{rider['id']}/offers/{offer['offer_id']}/accept",
                           headers=bearer(rider))
            if a.status_code == 200:
                oid = offer["order_id"]
                accepted_by[oid].append(rider["id"])
                held[rider["id"]].add(oid)
                max_held[rider["id"]] = max(max_held[rider["id"]], len(held[rider["id"]]))
                assigned_at[oid] = time.time()
                asyncio.create_task(deliver(client, rider, oid))
        await asyncio.sleep(1.0)


def sign_webhook(order_id, amount):
    body = json.dumps({"id": f"evt_{uuid.uuid4().hex}", "type": "payment.succeeded",
                       "data": {"order_id": order_id, "amount": amount}}).encode()
    t = int(time.time())
    v1 = hmac.new(args.webhook_secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    return body, {"X-Signature": f"t={t},v1={v1}", "Content-Type": "application/json"}


async def run_order(client, index, customer, restaurant, order_ids):
    await asyncio.sleep(index * args.duration / args.orders)
    body = {"restaurant_id": restaurant["id"],
            "items": [{"name": "Burger", "qty": random.randint(1, 3), "price": 120}],
            "dropoff_lat": CENTER["lat"] + random.uniform(-0.02, 0.02),
            "dropoff_lng": CENTER["lng"] + random.uniform(-0.02, 0.02)}
    r = await call(client, "POST", "/api/orders", json=body,
                   headers={**bearer(customer), "Idempotency-Key": uuid.uuid4().hex})
    if r.status_code != 201:
        return
    order = r.json()
    oid = order["id"]
    order_ids[oid] = customer
    delivered[oid] = asyncio.Event()
    payload, headers = sign_webhook(oid, order["total"])
    await call(client, "POST", "/api/payments/webhook", content=payload, headers=headers)
    await call(client, "POST", f"/api/orders/{oid}/status", json={"status": "ACCEPTED"}, headers=bearer(restaurant))
    await asyncio.sleep(random.uniform(1, 3))  # the kitchen prepares the food
    await call(client, "POST", f"/api/orders/{oid}/status", json={"status": "READY"}, headers=bearer(restaurant))
    ready_at[oid] = time.time()
    try:
        await asyncio.wait_for(delivered[oid].wait(), timeout=args.duration + 120)
    except asyncio.TimeoutError:
        pass


async def main():
    limits = httpx.Limits(max_connections=200, max_keepalive_connections=100)
    async with httpx.AsyncClient(base_url=args.base_url, timeout=60, limits=limits) as client:
        r = await client.post("/api/eval/actors", json={
            "riders": args.riders, "restaurants": args.restaurants, "customers": args.customers,
            "near": CENTER, "rider_capacity": args.capacity})
        if r.status_code != 200:
            sys.exit(f"Could not create actors ({r.status_code}). Is the server running with ENABLE_EVAL=true?")
        actors = r.json()
        print(f"Created {len(actors['riders'])} riders, {len(actors['restaurants'])} restaurants, "
              f"{len(actors['customers'])} customers. Sending {args.orders} orders over {args.duration:.0f} s ...")

        stop = asyncio.Event()
        riders = [asyncio.create_task(rider_loop(client, rd, stop)) for rd in actors["riders"]]
        order_ids = {}
        started = time.time()
        await asyncio.gather(*[
            run_order(client, i, random.choice(actors["customers"]), random.choice(actors["restaurants"]), order_ids)
            for i in range(args.orders)])
        stop.set()
        await asyncio.gather(*riders)

        # Compare what the riders were told with what the server stored
        mismatches = 0
        for oid, customer in order_ids.items():
            o = (await client.get(f"/api/orders/{oid}", headers=bearer(customer))).json()
            if o.get("rider_id") not in accepted_by.get(oid, [None]):
                mismatches += 1

    waits = sorted(assigned_at[o] - ready_at[o] for o in assigned_at if o in ready_at)
    double = {o: r for o, r in accepted_by.items() if len(r) > 1}
    over = {r: n for r, n in max_held.items() if n > args.capacity}
    done = sum(1 for e in delivered.values() if e.is_set())

    print(f"\nFinished in {time.time() - started:.0f} s")
    print(f"Orders created:   {len(order_ids)} / {args.orders}")
    print(f"Orders delivered: {done}")
    if waits:
        print(f"READY -> rider assigned: avg {statistics.mean(waits):.1f} s, "
              f"p95 {waits[int(len(waits) * 0.95) - 1]:.1f} s, max {waits[-1]:.1f} s")
    print(f"Orders accepted by more than one rider (must be 0): {len(double)}")
    print(f"Riders over capacity (must be 0):                   {len(over)}  (max held at once: {max(max_held.values(), default=0)})")
    print(f"Server/client mismatches (must be 0):               {mismatches}")
    if http_errors:
        print("HTTP errors:", dict(http_errors.most_common(8)))
    ok = not double and not over and mismatches == 0 and done == len(order_ids) == args.orders
    print("\nRESULT:", "PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


asyncio.run(main())