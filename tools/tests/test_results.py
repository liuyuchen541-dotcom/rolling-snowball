"""计算结果能直接用，打印时不再跑一遍估值或下单计算。"""
import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import bridge
import common
import valuation


def example(name):
    return valuation.load(str(TOOLS / "examples" / (name + ".json")))


class Orders(unittest.TestCase):
    due = {5: 5, 10: 10, 20: 20}

    def test_cap(self):
        r = common.order_result(self.due, {}, 0, 20, True)
        self.assertEqual((r["status"], r["units"], r["rest"]), ("买", 20, 15))
        self.assertEqual(r["today"], {5: 5, 10: 10, 20: 5})
        self.assertEqual(r["short"], self.due)
        with patch.object(common, "still_to_buy", side_effect=AssertionError):
            self.assertIn("剩下的 15 份", common.format_order(r, "{:g} 份".format)[0])

    def test_limit_used(self):
        r = common.order_result(self.due, {5: 5, 10: 10, 20: 5}, 20, 20, True)
        self.assertEqual((r["status"], r["units"], r["rest"]), ("不动", 0, 15))

    def test_unavailable(self):
        for bought, active, stale, status in [(None, True, None, "待核验"), ({}, True, "旧收盘", "待核验"),
                                               ({}, False, None, "规则未覆盖")]:
            r = common.order_result(self.due, bought, 0, 20, active, stale)
            self.assertEqual(r["status"], status)
            self.assertIsNone(r["units"])
            self.assertTrue(r["reason"])

    def test_no_monthly_record(self):
        r = common.order_result({5: 5, common.MONTHLY: 20}, {5: 5}, 0, 20, True)
        self.assertEqual(r["status"], "待核验")
        self.assertEqual(r["short"][5], 0)
        self.assertIsNone(r["short"][common.MONTHLY])
        self.assertIsNone(r["today"])


class Values(unittest.TestCase):
    def test_valuation(self):
        for name, center, annual in [("company_a", 17.10, 8.8), ("company_b", 16.57, 8.6), ("bank", 19.66, 12.9)]:
            with contextlib.redirect_stdout(io.StringIO()) as buf:
                r = valuation.valuation_result(example(name), show_years=True)
                self.assertEqual(buf.getvalue(), "")
                self.assertEqual(round(r["center"], 2), center)
                self.assertEqual(round(r["annual"], 1), annual)
                with patch.object(valuation, "expected", side_effect=AssertionError), \
                        patch.object(valuation, "implied_return", side_effect=AssertionError):
                    valuation.print_valuation(r)
                self.assertIn("逐年", buf.getvalue())

    def test_bridge(self):
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            r = bridge.bridge_result(example("company_a"), example("company_b"), 10)
            self.assertEqual(buf.getvalue(), "")
            self.assertTrue(r["offset"])
            with patch.object(bridge, "expected", side_effect=AssertionError):
                bridge.print_bridge(r)
            self.assertIn("互相抵消", buf.getvalue())
