"""看板复用命令行的原表，表格格式变化不能影响结论。"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard as d
from page import render


class ReportTests(unittest.TestCase):
    def test_separate_tables_and_escape(self):
        def report(_):
            print("| 名称 | 倍数 |\n|---|---|\n| A---B | **1** |")
            print("- **解释** <测试>")
            print("| 读数 |\n| :---: |\n| 3 & 4 |")
        tables, notes = render.printed_report(report, {})
        self.assertEqual(tables.count("<table"), 2)
        self.assertIn("<td>A---B</td><td>1</td>", tables)
        self.assertIn("3 &amp; 4", tables)
        self.assertEqual(notes, "<p>解释 &lt;测试&gt;</p>")

    def test_missing_industry_table_keeps_conclusion(self):
        p = dict(rule=dict(weights=[0, 100]), weight=100, marks=[], label="行业",
                 walk=dict(days=["20261224", "20261225"], path=[0, 1], full=[60], near=[60]))
        with patch.object(d.idx, "print_position", lambda _: print("- 核对原规则")):
            html = render.industry(p)
        self.assertIn("满仓金额的 100%", html)
        self.assertIn("核对原规则", html)
        self.assertIn("没有可显示的原表", html)

    def test_duplicate_index_names_cannot_share_a_book(self):
        now, data, book, _ = d.demo_inputs()
        data["indices"][1]["name"] = "示例 宽基（重名）"
        with patch.object(d, "domestic", wraps=d.domestic) as read:
            result = d.collect(data, True, now, True, book, {}, True)
        self.assertEqual(read.call_count, 0)
        self.assertTrue(all(r["status"] == "待核验" and "指数名重复" in r["reason"] for r in result))

    def test_unreliable_ledger_is_never_used_for_a_trial_order(self):
        order = dict(due={5: 5}, cap=5, active=True, stale=None)
        item = dict(order=order)
        book = dict(missing="", errors=[(3, "读不准")], bought={5: 5}, used=5)
        with patch.object(d.c, "order_result", wraps=d.c.order_result) as run:
            d.settle(item, book)
        self.assertEqual(run.call_count, 1)
        self.assertIsNone(item["order"]["bought"])
        self.assertEqual(item["status"], "待核验")
