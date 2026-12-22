"""Mock payment provider: sends a signed payment.succeeded webhook for an order.

Usage:  python scripts/send_webhook.py ORDER_ID AMOUNT [BASE_URL]
Example: python scripts/send_webhook.py 3f9a... 550 http://127.0.0.1:8000
"""
import hashlib
import hmac
import json
import os
import sys
import time
import uuid

import httpx

order_id, amount = sys.argv[1], float(sys.argv[2])
base_url = sys.argv[3] if len(sys.argv) > 3 else "http://127.0.0.1:8000"
secret = os.environ.get("WEBHOOK_SECRET", "whsec_aiopen_r2_test")

body = json.dumps(
    {"id": f"evt_{uuid.uuid4().hex}", "type": "payment.succeeded", "data": {"order_id": order_id, "amount": amount}}
).encode()
t = int(time.time())
v1 = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()

r = httpx.post(
    f"{base_url}/api/payments/webhook",
    content=body,
    headers={"X-Signature": f"t={t},v1={v1}", "Content-Type": "application/json"},
)
print(r.status_code, r.text)