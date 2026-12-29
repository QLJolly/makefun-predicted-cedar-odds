#!/usr/bin/env python3
"""Tests for the Cedar Odds Collective plan and entry point."""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import strategy

HERE = Path(__file__).resolve().parent
TAG_RE = re.compile(r"^mf1\.[0-9a-f]{8}\.\d+$")


class PlanTests(unittest.TestCase):
    def test_plan_validates_and_has_enough_orders(self):
        strategy.validate_plan()
        self.assertGreaterEqual(len(strategy.PLAN), 11)

    def test_total_spend_is_conservative(self):
        report = strategy.dry_run("abcdef0123456789")
        self.assertGreaterEqual(report["estimated_buy_total_usd"], 10_000)
        self.assertLessEqual(report["estimated_buy_total_usd"], 20_000)

    def test_no_order_near_quarter_equity_cap(self):
        for order in strategy.PLAN:
            self.assertLess(strategy.estimated_cost(order), 5_000)

    def test_bought_sides_inside_price_band(self):
        for order in strategy.PLAN:
            if order["side"] == "buy":
                self.assertTrue(0.20 <= order["ref_price"] <= 0.80, order)

    def test_hedged_pairs_have_equal_share_counts(self):
        buys = [o for o in strategy.PLAN if o["side"] == "buy" and "qty" in o]
        self.assertEqual(len(buys) % 2, 0)
        for yes, no in zip(buys[::2], buys[1::2]):
            self.assertEqual(yes["qty"], no["qty"])
            self.assertAlmostEqual(yes["ref_price"] + no["ref_price"], 1.0, places=3)

    def test_tags_use_commit8_and_sequence(self):
        orders = strategy.build_orders("ABCDEF0123456789")
        for n, order in enumerate(orders, start=1):
            self.assertRegex(order["client_order_id"], TAG_RE)
            self.assertEqual(order["client_order_id"], f"mf1.abcdef01.{n}")
            self.assertEqual(order["asset_class"], "prediction")

    def test_plan_rejected_when_equity_too_small(self):
        # The live equity guard: with only $5,000 of equity the same
        # plan would breach the total-spend cap and must be refused.
        with self.assertRaises(ValueError):
            strategy.validate_plan(equity=5_000)

    def test_bad_commit_rejected(self):
        with self.assertRaises(ValueError):
            strategy.build_orders("not-a-sha")

    def test_dry_run_cli_prints_json(self):
        out = subprocess.run(
            [sys.executable, str(HERE / "strategy.py"), "--commit", "abcdef01"],
            capture_output=True, text=True, check=True)
        report = json.loads(out.stdout)
        self.assertEqual(report["mode"], "dry-run")
        self.assertEqual(report["order_count"], len(strategy.PLAN))


class MainTests(unittest.TestCase):
    def test_copy_with_env_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "in" / "PREDICTED.json"
            dst = Path(tmp) / "out" / "PREDICTED.json"
            src.parent.mkdir(parents=True)
            doc = {"handle": "cedar-odds-collective",
                   "order": {"id": "ord_test"}, "receipt": {"seq": 1}}
            src.write_text(json.dumps(doc))
            env = dict(os.environ, PREDICTED_SRC=str(src), PREDICTED_DST=str(dst))
            out = subprocess.run([sys.executable, str(HERE / "main.py")],
                                 capture_output=True, text=True, env=env)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(json.loads(dst.read_text()), doc)

    def test_missing_source_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ,
                       PREDICTED_SRC=str(Path(tmp) / "nope.json"),
                       PREDICTED_DST=str(Path(tmp) / "out.json"))
            out = subprocess.run([sys.executable, str(HERE / "main.py")],
                                 capture_output=True, text=True, env=env)
            self.assertNotEqual(out.returncode, 0)


if __name__ == "__main__":
    unittest.main()
