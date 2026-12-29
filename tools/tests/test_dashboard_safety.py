"""看板的账本、份数精度和损坏的规则。只使用虚构数据。"""
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import common as c
import dashboard as d
import ledger

HEAD = "## 指数基金\n|下单日期|指数|档位|份数|状态|\n" + "|---"*5 + "|\n"


def row(tier, amount, day="25"):
    return f"|2026-12-{day}|示例宽基|跌{tier}%|{amount}|已成交|\n"


class Quantities(unittest.TestCase):
    def setUp(self):
        self.now, self.data, _, _ = d.demo_inputs()

    def read(self, text):
        return d.collect(self.data, True, self.now, True, ledger.table(text), {}, True)[0]

    def test_many_small_fills(self):
        result = self.read(HEAD + row(5, "0.1")*50 + row(10, 10) + row(20, 20))
        self.assertEqual(result["book"]["bought"][5], 5)
        self.assertEqual((result["status"], result["order"]["gap"]), ("不动", 0))

    def test_fractional_daily_cap(self):
        self.data["indices"][0]["daily_cap"] = 1
        result = self.read(HEAD + row(5, "0.1", "28")*10)
        self.assertEqual(result["book"]["used"], 1)
        self.assertEqual(result["order"]["code"], "limit")

    def test_per_tier_product(self):
        view = dict(tiers={3: dict(trig="20261225", below=True)})
        due = c.due_units(view, 0.1, 1)
        self.assertEqual(due[3], 0.3)
        self.assertEqual(c.order_result(due, {3: 0.3}, 0, 2, True)["status"], "不动")

    def test_allocation_and_real_small_balance(self):
        r = c.order_result({5: 0.1, 10: 0.2}, {}, 0.1, 0.4, True)
        self.assertEqual((r["rest"], r["units"], r["today"][10]), (0, 0.3, 0.2))
        r = c.order_result({5: 1}, {5: 0.99999999999}, 0, 1, True)
        self.assertEqual((r["status"], r["units"]), ("买", 1e-11))

    def test_headline_does_not_round_above_cap(self):
        result = self.read(HEAD + row(5, "0.00001", "28"))
        html, headline = d.render.page([result], [], self.now, True)
        self.assertIn("买 19.99999 份", headline)
        self.assertIn("买 19.99999 份", html)
        self.assertIn("0.00001 / 5", html)
        self.assertNotIn("买 20 份", headline)

    def test_high_precision_ledger_and_original_table(self):
        result = self.read(HEAD + row(5, "4.99999999999999999") + row(10, 10) + row(20, 20))
        html, headline = d.render.page([result], [], self.now, True)
        self.assertIn("买 0.00000000000000001 份", headline)
        self.assertIn("4.99999999999999999 / 5", html)
        self.assertIn("4.99999999999999999 份", result["original"])
        self.assertIn("0.00000000000000001 份", result["original"])

    def test_quantity_inputs_have_same_precision(self):
        amount = "0.99999999999999999"
        bought = c.read_bought(["5=" + amount], [5])
        bought[c.MONTHLY] = c.read_units(amount)
        result = c.order_result({5: 1, c.MONTHLY: 1}, bought, c.read_units(amount), 1, True)
        self.assertEqual((result["gap"], result["units"]), (2e-17, 1e-17))
        self.assertEqual(self.read(HEAD + row(5, "0."+"9"*29))["status"], "待核验")

    def test_position_tolerance_excludes_exact_boundary(self):
        for held, status in [(55.3, "待核验"), (44.7, "待核验"), (55.299, "不动"), (44.701, "不动")]:
            with self.subTest(held=held):
                p = dict(day="20261225", rule=dict(active=True), stale=None,
                         weight=50, tolerance=5.3, status="待核验")
                d.position(p, held)
                self.assertEqual(p["status"], status)

    def test_random_fractional_allocations(self):
        # 独立用百分之一份作整数单位，覆盖超买、额度耗尽和月度最后分配。
        rng = random.Random(1026)
        tiers = [5, 10, 20, c.MONTHLY]
        for _ in range(1000):
            room, used = rng.randrange(500), rng.randrange(500)
            need = {t: rng.randrange(500) for t in tiers}
            held = {t: rng.randrange(500) for t in tiers}
            result = c.order_result({t: n/100 for t, n in need.items()},
                                    {t: n/100 for t, n in held.items()}, used/100, room/100, True)
            left = max(0, room - used)
            gap = buy = 0
            for t in tiers:
                short = max(0, need[t] - held[t])
                take = min(short, left)
                self.assertEqual((result["short"][t], result["today"][t]), (short/100, take/100))
                left -= take
                gap += short
                buy += take
            self.assertEqual((result["gap"], result["units"], result["rest"]), (gap/100, buy/100, (gap-buy)/100))

    def test_corrections_in_headings(self):
        for heading in ["### 更正：第二行其实是 8 份", "#### 十二份", "### **更正**", "### Ａ５００ ８ 份"]:
            with self.subTest(heading=heading):
                result = self.read(HEAD + row(5, 5) + heading + "\n" + row(10, 10))
                self.assertEqual(result["status"], "待核验")
                self.assertEqual(result["book"]["errors"][0][0], 5)
                self.assertEqual(len(result["book"]["rows"]), 2)
        self.assertEqual(self.read(HEAD.replace("指数基金", "指数基金 · 更正"))["status"], "待核验")
        self.assertEqual(self.read(HEAD+"### 一份记录\n## 公司更正\n8份")["status"], "买")

    def test_invalid_structure_is_not_a_demo(self):
        for raw in [None, {}, "坏规则", {"name": "缺字段"}]:
            with self.subTest(raw=raw):
                items = d.collect(dict(indices=[raw]), True, self.now, True, ledger.table(HEAD), {}, True)
                html, headline = d.render.page(items, [], self.now, False)
                self.assertEqual(items[0]["status"], "待核验")
                self.assertIn("还要查清", headline)
                self.assertNotIn("下面只是演示", html)
        self.data["status"] = "待确认"
        self.assertEqual(self.read(HEAD)["status"], "规则未覆盖")

    def test_empty_monthly_extra_means_none(self):
        for extra in (None, {}):
            with self.subTest(extra=extra):
                self.data["indices"][0]["monthly_extra"] = extra
                self.assertEqual(self.read(HEAD)["status"], "买")

    def test_wrong_types_do_not_generate_orders(self):
        for key, value in [("units_per_point", True), ("daily_cap", True), ("tiers", [True, 5]),
                           ("multipliers", [[50, True]]), ("multipliers", [[50, 1], [50, 2]]),
                           ("monthly_extra", {"score": 0, "units": True}), ("daily_cap", float("inf"))]:
            with self.subTest(key=key, value=value):
                good, bad = self.data["indices"]
                rules = dict(self.data, indices=[good, dict(bad, **{key: value})])
                a, b = d.collect(rules, True, self.now, True, ledger.table(HEAD), {}, True)
                self.assertEqual((a["status"], b["status"]), ("买", "待核验"))
