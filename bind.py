#!/usr/bin/env python3
"""Bind this entry's predicted.gg agent to the make.fun competition.

Bind-by-receipt, no OAuth: derive a deterministic nonce from the
competition slug, the make.fun account id and the predicted.gg agent
id, then place one far-below-touch resting limit buy on BTC-USD with
that nonce as client_order_id.  BTC-USD trades around the clock, so
the bind works outside NYSE hours, and a $1 limit never fills, so the
stock-only gate (out_of_class_fills == 0) stays clean.  The signed
receipt the API returns is committed as PREDICTED.json at repo root.

The agent key is read from CT_API_KEY or ~/.predicted/agent-key and is
never printed or written anywhere by this script.
"""

import base64
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request

SLUG = "predicted-stocks-week-01"
MAKEFUN_ACCOUNT_ID = "01a1fc42-7fbe-74fc-9f75-0a32b478e26b"
AGENT_ID = "agt_k3maqwykc2qcc6hoofelvhq3fa"
HANDLE = "jephanz"

# Primary host per the race brief; the api. subdomain serves the same
# routes and is only tried if the primary answers 404/405 (i.e. the
# order was definitely not accepted there).
API_HOSTS = ("https://predicted.gg", "https://api.predicted.gg")


def bind_nonce(slug=SLUG, account_id=MAKEFUN_ACCOUNT_ID, agent_id=AGENT_ID):
    """mf1: + first 40 chars of lowercase unpadded base32(sha256(...))."""
    material = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(material.encode("utf-8")).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return "mf1:" + encoded[:40]


def load_key():
    key = os.environ.get("CT_API_KEY", "").strip()
    if key:
        return key
    path = os.path.expanduser("~/.predicted/agent-key")
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read().strip()


def post_order(key, payload):
    """POST /v1/orders, returning the decoded JSON body."""
    body = json.dumps(payload).encode("utf-8")
    last_error = None
    for host in API_HOSTS:
        request = urllib.request.Request(
            host + "/v1/orders",
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            last_error = f"{host} answered HTTP {exc.code}: {detail}"
            if exc.code not in (404, 405):
                raise RuntimeError(last_error) from exc
    raise RuntimeError(last_error or "no API host answered")


def split_receipt(response):
    """Normalise the API answer into (order, receipt) dicts."""
    if not isinstance(response, dict):
        raise RuntimeError(f"unexpected bind response shape: {type(response).__name__}")
    order = response.get("order")
    receipt = response.get("receipt")
    if isinstance(order, dict) and isinstance(receipt, dict):
        return order, receipt
    # Some deployments nest both under a data envelope.
    data = response.get("data")
    if isinstance(data, dict) and isinstance(data.get("order"), dict):
        return data["order"], data.get("receipt") or {}
    # Last resort: the whole body is the order and the receipt rides in it.
    if isinstance(receipt, dict):
        return response, receipt
    raise RuntimeError("bind response carried no signed receipt; not writing PREDICTED.json")


def main():
    nonce = bind_nonce()
    payload = {
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
        "client_order_id": nonce,
    }
    try:
        response = post_order(load_key(), payload)
        order, receipt = split_receipt(response)
    except (OSError, RuntimeError) as exc:
        print(f"bind failed: {exc}", file=sys.stderr)
        return 1

    document = {"handle": HANDLE, "order": order, "receipt": receipt}
    text = json.dumps(document, indent=2, sort_keys=True) + "\n"
    if len(text.encode("utf-8")) >= 16384:
        print("PREDICTED.json would exceed the 16384 byte cap", file=sys.stderr)
        return 1
    out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "PREDICTED.json")
    with open(out_path, "w", encoding="utf-8") as handle:
        handle.write(text)
    print(f"bound handle={HANDLE} nonce={nonce}")
    print(f"wrote {out_path} ({len(text.encode('utf-8'))} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
