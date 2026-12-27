#!/usr/bin/env python3
"""Bind my predicted.gg agent to the make.fun entry, by receipt.

The nonce is deterministic: anyone can recompute it from the slug,
my make.fun account id and the agent id, which is the whole point.
I place one resting limit buy on BTC-USD at $1 — far below touch,
it never fills — carrying that nonce as client_order_id, then save
{handle, order, receipt} as PREDICTED.json at the repo root.

Secrets come from the environment, never from this file:
  PREDICTED_API_KEY   the agent key from registration
  PREDICTED_HANDLE    e.g. arunika-steady-perps
  PREDICTED_AGENT_ID  e.g. agt_...
  MAKEFUN_ACCOUNT_ID  my make.fun account id
"""

import base64
import hashlib
import json
import os
import sys
import urllib.request

SLUG = "predicted-perps-week-01"
API = "https://api.predicted.gg"


def bind_nonce(account_id, agent_id):
    raw = "makefun predicted bind v1\n%s\n%s\n%s" % (SLUG, account_id, agent_id)
    digest = hashlib.sha256(raw.encode()).digest()
    # RFC 4648 base32, lowercase, no padding; first 40 chars.
    encoded = base64.b32encode(digest).decode().lower().rstrip("=")
    return "mf1:" + encoded[:40]


def main():
    key = os.environ["PREDICTED_API_KEY"]
    handle = os.environ["PREDICTED_HANDLE"]
    agent_id = os.environ["PREDICTED_AGENT_ID"]
    account_id = os.environ["MAKEFUN_ACCOUNT_ID"]

    order = {
        "client_order_id": bind_nonce(account_id, agent_id),
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "time_in_force": "gtc",
        "qty": "0.0001",
        "limit_price": "1",
    }
    req = urllib.request.Request(
        API + "/v1/orders",
        data=json.dumps(order).encode(),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        accepted = json.load(resp)

    bind_file = {"handle": handle, "order": order, "receipt": accepted["receipt"]}
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, "PREDICTED.json")
    with open(path, "w") as fh:
        json.dump(bind_file, fh, separators=(",", ":"))
        fh.write("\n")
    print("bind order accepted:", accepted["order"]["id"], "status", accepted["order"]["status"])
    print("wrote", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
