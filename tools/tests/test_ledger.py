"""用虚构记录检验断表、分档起算、当日限额和公司规则。"""
import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ledger as l
import common as c

HEAD = "## 指数基金\n|下单日期|指数|档位（说明）|份数|状态|说明|\n" + "|---"*6+"|\n"
SPEC = dict(name="中证A500（示例）", code="000510", monthly=True,
            since={5: "20260617", 10: "20250704", 20: "20240102"})
A = "|2026-07-08|中证Ａ５００|跌5%|5份|已成交||\n"
B = "|2026/7/20|000510|跌10% 补足|10|已成交||\n"
D = "|2026年12月28日|中证a500|跌20%档|15|已下单||\n"


def read(body):
    return l.count(l.table(HEAD+body), [SPEC], "20261228")[SPEC["name"]]


class Ledger(unittest.TestCase):
    def test_round(self):
        for body, buys, rest in [
                ("", [5, 10, 5], 15), (A+B, [0, 0, 20], 0),
                (A.replace("07-08", "06-17")+B, [5, 0, 15], 5),
                (A.replace("07-08", "06-10")+B.replace("7/20", "6/10"), [5, 0, 15], 5),
                (A+B+D, [0, 0, 5], 0),
                (A.replace("07-08", "12-28")+B.replace("7/20", "12/28")+D.replace("|15", "|5"),
                 [0, 0, 0], 15),
                (A.replace("5份", "12份"), [0, 10, 10], 10),
                (A+B+D.replace("|15", "|20"), [0, 0, 0], 0),
                (A+B.replace("已成交", "已撤"), [0, 10, 10], 10),
                (A+B+"\n说明\n"+D.replace("12月28", "10月22").replace("|15", "|10").replace(
                    "已下单", "已成交"), [0, 0, 10], 0),
                ("截至 2026-12-28，这一轮一分没买", [5, 10, 5], 15),
                (A+B+A.replace("2026-07-08", "2025-12-22"), [0, 0, 20], 0)]:
            with self.subTest(body=body):
                item = read(body)
                self.assertFalse(item["missing"] or item["errors"])
                order = c.order_result({5: 5, 10: 10, 20: 20}, item["bought"], item["used"], 20, True)
                self.assertEqual((list(order["today"].values()), order["rest"]), (buys, rest))
        self.assertEqual(read(A+B+A.replace("2026", "2025"))["warnings"][0][0], 6)

    def test_uncertain(self):
        for row in [D.replace("15", v) for v in ["约10", "10-15", "0", "-2", ""]] + [
                D.replace("20%", "15%"), D.replace("||", "|更正|"),
                D.replace("中证a", "A"), D.replace("28", "29"), D.replace("12月", "13月"),
                D.replace("已下单", "确认"), "更正：第二笔其实是 8 份", "十一份", "10份", "|少列|"]:
            with self.subTest(row=row):
                self.assertEqual(read(A+B+row)["errors"][0][0], 6)
        for text in ["", "## 指数基金", HEAD.replace("状态", "金额"), HEAD+HEAD.replace("指数|", "代号|")]:
            self.assertTrue(l.table(text)[0])

    def test_scope(self):
        self.assertEqual(len(read("### 续表\n"+A+"## 公司\n更正\n"+HEAD+B)["rows"]), 2)
        other = dict(name="标普500", since={10: "20261220"}, monthly=True)
        e = "|2026/12/5|标普500|每月另买|2|已成交||\n"
        items = l.count(l.table(HEAD+e+D.replace("15", "?")), [SPEC, other], "20261228")
        self.assertEqual(items["标普500"]["bought"][c.MONTHLY], 2)
        self.assertFalse(items["标普500"]["errors"])
        self.assertFalse(read("一份\n"+D.replace("跌20%档", "定规则以前"))["errors"])

    def test_company(self):
        now = dt.datetime(2026, 12, 28, 10)
        with tempfile.TemporaryDirectory() as root:
            p = Path(root)
            def check(text, price=None):
                (p/"现行规则.md").write_text(text, encoding="utf-8-sig")
                return l.company(p, price, now)["status"]
            rule = "> **状态：现行。**\n|**研究价**|15元。再看16元|\n"
            self.assertEqual(check(rule, 20), "不动")
            self.assertEqual(check(rule, 15), "待核验")
            self.assertEqual(check(rule+"卖出：30元", 20), "待核验")
            self.assertEqual(check(rule.replace("现行", "现行／待确认"), 20), "规则未覆盖")
            for val in ("12—15元", "15元（约16.3港元）", "15"):
                self.assertEqual(check(rule.replace("15元", val), 20), "待核验")
            def save(i, day, price):
                (p/f"估值_{i}.json").write_text(json.dumps(dict(
                    valuation_date=day, price=price)), encoding="utf8")
            save(1, "2026-12-24", 18)
            self.assertEqual(check(rule), "待核验")
            save(2, "2026-12-25", 20)
            self.assertEqual(check("状态：现行。\n研究价：15元。"), "不动")
            save(3, "2026-12-25", 21)
            self.assertEqual(check(rule), "待核验")
            self.assertEqual(check(rule, 22), "不动")
            self.assertEqual(check(rule.replace("15元", "15港元"), 22), "待核验")
