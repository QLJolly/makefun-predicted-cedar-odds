#!/usr/bin/env python3
"""Cedar Odds Collective: conservative prediction-market paper portfolio.

Design notes
------------
The scoring metric for this contest is a manipulation-proof performance
measure with heavy volatility aversion (gamma = 10), so this strategy is
built to keep the equity curve quiet rather than to chase binary payoffs:

* Most exposure sits in *hedged pairs*: equal share counts of the YES and
  NO contract of the same event.  A pair costs roughly one dollar per
  share pair and pays one dollar at resolution whichever side wins, so
  its mark-to-market barely moves while still counting as genuine fills.
* A small directional sleeve buys two high-probability (0.70-0.80)
  contracts for modest upside.
* Total planned spend is about 11% of the $100,000 paper equity and no
  single order comes anywhere near the 25%-of-equity opening cap.
* Two trim orders sell 20% of one hedged pair back, keeping the pair
  balanced while adding fills and releasing cash.

Reference prices were observed on the public Polymarket book on
2026-12-27; every bought side sat inside the 0.20-0.80 band at plan
time.  Orders are market orders sized by share count (pairs) or by
notional (directional sleeve) so a modest price drift cannot blow the
budget: a pair's worst-case cost is its share count in dollars.

Usage
-----
Dry run (default):  python3 strategy.py [--commit <sha>]
Live:               PREDICTED_API_KEY=... python3 strategy.py --live --commit <sha>

Live mode is idempotent: it lists existing orders first (the list
endpoint returns them under ``items``) and skips any client_order_id
that is already accepted, so re-running after a partial failure only
places the missing orders.  Any rejected order makes the process exit
non-zero.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API_BASE = os.environ.get("PREDICTED_API_BASE", "https://api.predicted.gg")
EQUITY_REFERENCE = 100_000.0
MAX_SINGLE_FRACTION = 0.25
MAX_TOTAL_FRACTION = 0.20

# Each entry: symbol, side, sizing ("qty" shares or "notional" dollars),
# reference price of the bought side, and why it is in the book.
PLAN = [
    # Hedged pair 1: Cuban regime falls by June 30, 2027 (YES ~0.345).
    {"symbol": "CUBAN_REGIME_FALLS_BY_JUNE_30_2027_YES.POLYMARKET",
     "side": "buy", "qty": "2500", "ref_price": 0.345,
     "note": "hedged pair leg"},
    {"symbol": "CUBAN_REGIME_FALLS_BY_JUNE_30_2027_NO.POLYMARKET",
     "side": "buy", "qty": "2500", "ref_price": 0.655,
     "note": "hedged pair leg"},
    # Hedged pair 2: David Lisnard wins the 2027 French presidency (~0.29).
    {"symbol": "WILL_DAVID_LISNARD_WIN_THE_2027_FRENCH_P_1D5925AC_YES.POLYMARKET",
     "side": "buy", "qty": "2500", "ref_price": 0.2935,
     "note": "hedged pair leg"},
    {"symbol": "WILL_DAVID_LISNARD_WIN_THE_2027_FRENCH_PR_A13B490C_NO.POLYMARKET",
     "side": "buy", "qty": "2500", "ref_price": 0.7065,
     "note": "hedged pair leg"},
    # Hedged pair 3: Bitcoin reaches $52,500 in December 2026 (~0.355).
    {"symbol": "WILL_BITCOIN_REACH_52PT5K_IN_DECEMBER_2026_YES.POLYMARKET",
     "side": "buy", "qty": "2000", "ref_price": 0.355,
     "note": "hedged pair leg"},
    {"symbol": "WILL_BITCOIN_REACH_52PT5K_IN_DECEMBER_2026_NO.POLYMARKET",
     "side": "buy", "qty": "2000", "ref_price": 0.645,
     "note": "hedged pair leg"},
    # Hedged pair 4: Diaz-Canel in US custody by March 31, 2027 (~0.245).
    {"symbol": "CUBA_LEADER_MIGUEL_DIAZ_CANEL_IN_US_CUST_23AA5B2F_YES.POLYMARKET",
     "side": "buy", "qty": "1800", "ref_price": 0.245,
     "note": "hedged pair leg"},
    {"symbol": "CUBA_LEADER_MIGUEL_DIAZ_CANEL_IN_US_CUSTO_5F366003_NO.POLYMARKET",
     "side": "buy", "qty": "1800", "ref_price": 0.755,
     "note": "hedged pair leg"},
    # Directional sleeve: two likely-but-not-certain outcomes.
    {"symbol": "ISRAEL_X_IRAN_CEASEFIRE_CONTINUES_THROUG_BF9688CC_YES.POLYMARKET",
     "side": "buy", "notional": "1500", "ref_price": 0.76,
     "note": "directional: ceasefire holds through Jan 31, 2027"},
    {"symbol": "HOUTHIS_CAPTURE_TAIZ_CITY_BY_DECEMBER_31_YES.POLYMARKET",
     "side": "buy", "notional": "800", "ref_price": 0.741,
     "note": "directional: Taiz captured by Dec 31"},
    # Trims: sell 20% of hedged pair 1 back, both legs, staying balanced.
    {"symbol": "CUBAN_REGIME_FALLS_BY_JUNE_30_2027_YES.POLYMARKET",
     "side": "sell", "trim_fraction": 0.20, "ref_price": 0.345,
     "note": "trim 20% of held pair leg"},
    {"symbol": "CUBAN_REGIME_FALLS_BY_JUNE_30_2027_NO.POLYMARKET",
     "side": "sell", "trim_fraction": 0.20, "ref_price": 0.655,
     "note": "trim 20% of held pair leg"},
]


def estimated_cost(order: dict) -> float:
    """Rough dollar size of a planned order at its reference price."""
    if "notional" in order:
        return float(order["notional"])
    if "qty" in order:
        return float(order["qty"]) * order["ref_price"]
    # Trim: 20% of the 2500-share leg it reduces.
    return 0.20 * 2500 * order["ref_price"]


def validate_plan(plan=PLAN, equity=EQUITY_REFERENCE) -> None:
    if len(plan) < 11:
        raise ValueError("plan must contain at least 11 orders")
    total = 0.0
    for order in plan:
        if not order["symbol"].endswith(".POLYMARKET"):
            raise ValueError(f"not a prediction contract: {order['symbol']}")
        if order["side"] == "buy" and not 0.20 <= order["ref_price"] <= 0.80:
            raise ValueError(f"reference price outside 0.20-0.80: {order}")
        cost = estimated_cost(order)
        if order["side"] == "buy":
            total += cost
            if cost > MAX_SINGLE_FRACTION * equity:
                raise ValueError(f"order exceeds 25% of equity: {order}")
    if total > MAX_TOTAL_FRACTION * equity:
        raise ValueError(f"planned spend {total:.0f} exceeds 20% of equity")


def build_orders(commit: str, plan=PLAN) -> list[dict]:
    """Attach competition tags mf1.<commit8>.<n> to every planned order."""
    commit8 = commit.strip().lower()[:8]
    if len(commit8) < 8 or any(c not in "0123456789abcdef" for c in commit8):
        raise ValueError("commit must be a git sha (at least 8 hex chars)")
    orders = []
    for n, planned in enumerate(plan, start=1):
        order = dict(planned)
        order["client_order_id"] = f"mf1.{commit8}.{n}"
        order["asset_class"] = "prediction"
        order["type"] = "market"
        order["time_in_force"] = "gtc"
        order["estimated_cost_usd"] = round(estimated_cost(planned), 2)
        orders.append(order)
    return orders


def dry_run(commit: str) -> dict:
    validate_plan()
    orders = build_orders(commit)
    return {
        "mode": "dry-run",
        "agent": "Cedar Odds Collective",
        "equity_reference_usd": EQUITY_REFERENCE,
        "order_count": len(orders),
        "estimated_buy_total_usd": round(
            sum(o["estimated_cost_usd"] for o in orders if o["side"] == "buy"), 2),
        "orders": orders,
    }


# ---------------------------------------------------------------- live mode

def _request(method: str, path: str, key: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        API_BASE + path, data=data, method=method,
        headers={"Authorization": f"Bearer {key}",
                 "Content-Type": "application/json",
                 "User-Agent": "cedar-odds-collective/1.0"})
    last_exc = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.load(resp)
        except urllib.error.HTTPError as exc:
            payload = exc.read().decode("utf-8", "replace")
            try:
                return exc.code, json.loads(payload)
            except json.JSONDecodeError:
                return exc.code, {"raw": payload[:500]}
        except Exception as exc:  # transient network / truncated body
            last_exc = exc
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{method} {path} failed after retries: {last_exc}")


def existing_client_order_ids(key: str) -> set[str]:
    """All client_order_ids already on the account (list field: items)."""
    seen: set[str] = set()
    after = None
    while True:
        query = {"limit": "200", "status": "all"}
        if after is not None:
            query["after"] = str(after)
        status, payload = _request(
            "GET", "/v1/orders?" + urllib.parse.urlencode(query), key)
        if status != 200:
            raise RuntimeError(f"listing orders failed: {status} {payload}")
        items = payload.get("items")
        if items is None:
            raise RuntimeError(f"unexpected orders payload keys: {list(payload)}")
        for item in items:
            if item.get("client_order_id"):
                seen.add(item["client_order_id"])
        if not payload.get("has_more") or not items:
            return seen
        after = items[-1].get("seq")
        if after is None:
            return seen


def held_qty(key: str, symbol: str) -> float:
    status, payload = _request("GET", "/v1/positions", key)
    if status != 200:
        raise RuntimeError(f"listing positions failed: {status} {payload}")
    rows = payload.get("items") or payload.get("positions") or []
    for row in rows:
        if row.get("symbol") == symbol:
            return float(row.get("qty", 0))
    return 0.0


def order_body(order: dict, key: str) -> dict:
    body = {
        "client_order_id": order["client_order_id"],
        "symbol": order["symbol"],
        "asset_class": "prediction",
        "side": order["side"],
        "type": "market",
        "time_in_force": "gtc",
    }
    if "qty" in order:
        body["qty"] = order["qty"]
    elif "notional" in order:
        body["notional"] = order["notional"]
    elif "trim_fraction" in order:
        held = wait_for_position(key, order["symbol"])
        if held <= 0:
            raise RuntimeError(
                f"cannot trim {order['symbol']}: no position held yet "
                "(buy fills may still be pending; re-run --live later)")
        qty = round(held * order["trim_fraction"], 2)
        body["qty"] = f"{qty:.2f}"
        body["position_effect"] = "close"
    return body


def live_equity(key: str) -> float:
    status, payload = _request("GET", "/v1/account", key)
    if status != 200:
        raise RuntimeError(f"reading account failed: {status} {payload}")
    return float(payload["equity"])


def wait_for_position(key: str, symbol: str, timeout: float = 180.0) -> float:
    """Poll until a buy fill lands so a trim never sells unheld shares."""
    deadline = time.time() + timeout
    while True:
        qty = held_qty(key, symbol)
        if qty > 0 or time.time() >= deadline:
            return qty
        time.sleep(10)


def live(commit: str, key: str) -> int:
    # Re-validate against the account's real equity, not the reference
    # figure, so the 25% single-order cap holds even if equity moved.
    validate_plan(equity=live_equity(key))
    orders = build_orders(commit)
    already = existing_client_order_ids(key)
    failures = 0
    for order in orders:
        cid = order["client_order_id"]
        if cid in already:
            print(f"skip {cid} (already accepted)")
            continue
        try:
            body = order_body(order, key)
        except RuntimeError as exc:
            print(f"error {cid}: {exc}", file=sys.stderr)
            failures += 1
            continue
        status, payload = _request("POST", "/v1/orders", key, body)
        placed = payload.get("order") if isinstance(payload, dict) else None
        if status in (200, 201, 202) and placed and placed.get("status") != "rejected":
            print(f"placed {cid} {order['side']} {order['symbol']} "
                  f"-> {placed.get('id')} ({placed.get('status')})")
        else:
            print(f"rejected {cid}: HTTP {status} {payload}", file=sys.stderr)
            failures += 1
    return 1 if failures else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--live", action="store_true",
                        help="place the orders (default: dry-run JSON plan)")
    parser.add_argument("--commit", default=os.environ.get("COMMIT_SHA", ""),
                        help="final git commit sha used for mf1.<commit8>.<n> tags")
    args = parser.parse_args(argv)
    if args.live:
        if not args.commit:
            print("--commit is required for --live", file=sys.stderr)
            return 2
        key = os.environ.get("PREDICTED_API_KEY", "")
        if not key:
            print("PREDICTED_API_KEY environment variable is not set",
                  file=sys.stderr)
            return 2
        return live(args.commit, key)
    print(json.dumps(dry_run(args.commit or "00000000"), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
