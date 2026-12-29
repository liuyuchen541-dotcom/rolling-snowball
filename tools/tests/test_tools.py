# -*- coding: utf-8 -*-
"""不联网的测试：分档、便宜度、估值、价值桥，以及仓库里的内部链接。

在仓库根目录运行：  python -m unittest discover -s tools/tests
查出新的错误时，先把那个场景写成测试、确认旧代码会错，再改代码。
"""
import contextlib
import datetime as dt
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.error

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import bridge  # noqa: E402
import common  # noqa: E402
import hurdle  # noqa: E402
import index_reading  # noqa: E402
import spx_reading  # noqa: E402
import valuation  # noqa: E402


def example(name):
    return valuation.load(os.path.join(ROOT, "tools", "examples", name))


def printed(job, *args, **kw):
    """运行一个会打印的函数，把打印出来的字收回来。"""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        job(*args, **kw)
    return out.getvalue()


def flat_then(*moves):
    """先平 260 天的 100 点，再按给出的点位一天一天走。"""
    series = [100.0] * 260 + list(moves)
    return [f"{i:08d}" for i in range(len(series))], series


class Tiers(unittest.TestCase):
    def test_exact_drop_counts(self):
        """刚好跌 10% 也算到档，不能因为小数差一点点漏掉。"""
        days, s = flat_then(90.0)
        self.assertIsNotNone(common.tier_view(days, s, [10])["tiers"][10]["trig"])

    def test_one_buy_per_round(self):
        """跌到 10% 档，反弹到只跌 6%，再跌回来，还是同一轮；反弹到跌 4%（不到一半）以后，再跌才是新的一轮。"""
        days, s = flat_then(89.0, 94.0, 89.0)
        v = common.tier_view(days, s, [10])["tiers"][10]
        self.assertEqual((v["trig"], v["rearm"]), (days[260], None))
        days, s = flat_then(89.0, 96.0, 89.0)
        v = common.tier_view(days, s, [10])["tiers"][10]
        self.assertEqual((v["trig"], v["rearm"]), (days[262], days[261]))

    def test_back_above_line_waits(self):
        days, s = flat_then(89.0, 92.0)
        v = common.tier_view(days, s, [10])["tiers"][10]
        self.assertTrue(v["trig"] and not v["below"])

    def test_exactly_half_is_not_a_reset(self):
        """10% 档要回到跌不到 5% 才重新生效；刚好跌 5% 不算。"""
        days, s = flat_then(89.0, 95.0, 89.0)
        v = common.tier_view(days, s, [10])["tiers"][10]
        self.assertEqual((v["trig"], v["rearm"]), (days[260], None))

    def test_counts_from_the_first_full_year(self):
        """前 242 个收盘是 100，第 243 个是 90：已经满一年，要算触发，不能等到第 244 个。"""
        s = [100.0] * (common.WINDOW - 1) + [90.0]
        days = [f"{i:08d}" for i in range(len(s))]
        v = common.tier_view(days, s, [10])["tiers"][10]
        self.assertEqual((v["trig"], v["below"]), (days[-1], True))
        with self.assertRaises(SystemExit):
            common.tier_view(days[1:], s[1:], [10])

    def test_multiplier(self):
        table = [[75, 3], [50, 1]]
        self.assertEqual([common.multiplier(x, table) for x in (80, 75, 74.9, 50, 49.9)], [3, 3, 1, 1, 0])

    def test_spx_by_cents(self):
        rows = [[f"{i:08d}", 100.0] for i in range(260)] + [["99990101", 90.0]]
        view, high, _ = spx_reading.tiers_by_cents(rows, [10, 20])
        self.assertEqual((high, view[10]["trig"], view[20]["trig"]), (100.0, "99990101", None))


class Orders(unittest.TestCase):
    """从“一共该有几份”到“今天买几份”。"""
    due = {5: 5, 10: 10, 20: 20}

    def lines(self, bought, used=0, cap=None, due=None, active=True, stale=None):
        return "\n".join(common.order_lines(due or self.due, bought, used, cap, "{:g} 份".format, active, stale))

    def test_each_tier_on_its_own(self):
        """5% 档买多了 10 份，不能拿去抵 20% 档：还差的是 10 + 15，不是 35 − 20。"""
        short, today = common.still_to_buy(self.due, {5: 15, 20: 5})
        self.assertEqual((short, today), ({5: 0, 10: 10, 20: 15},) * 2)

    def test_two_buys_last_week(self):
        """空账本该买 35 份；上周买过 5 份和 10 份，今天买 20 份；买完再问，今天不动。"""
        self.assertIn("今天买 35 份", self.lines({}))
        self.assertIn("今天买 20 份", self.lines({5: 5, 10: 10}))
        self.assertIn("今天不动", self.lines({5: 5, 10: 10, 20: 20}, used=20, cap=20))

    def test_todays_order_is_taken_off_once(self):
        """今天下了 5 份，已经记在 20% 档里：还差 15 份，不能再减一次变成 10 份；每天上限 12 份时，还能买 7 份。"""
        self.assertIn("今天买 15 份", self.lines({5: 5, 10: 10, 20: 5}, used=5))
        text = self.lines({5: 5, 10: 10, 20: 5}, used=5, cap=12)
        self.assertIn("今天买 7 份", text)
        self.assertIn("剩下的 8 份", text)
        self.assertIn("今天不再买", self.lines({5: 5, 10: 10, 20: 5}, used=12, cap=12))

    def test_no_ledger_no_order(self):
        """没对过账本，只说一共该有几份，不说今天买几份。"""
        text = self.lines(None)
        self.assertIn("要先对账本", text)
        self.assertNotIn("今天买 ", text)

    def test_old_data_no_order(self):
        text = self.lines({}, stale="行情只到 2026-12-01。")
        self.assertIn("待核验", text)
        self.assertNotIn("份（", text)

    def test_monthly_extra_is_in_the_same_conclusion(self):
        """每月另买的条件满足时，和档位合成一句结论：不能一边说“另买 20 份”，一边说“今天不动”。"""
        month = common.MONTHLY
        due = {5: 5, 10: 10, month: 20}
        done = {5: 5, 10: 10}
        self.assertIn("今天买 20 份**（每月另买 20 份）", self.lines(done | {month: 0}, cap=20, due=due))
        self.assertIn("今天买 12 份**（每月另买 12 份）", self.lines(done | {month: 8}, cap=20, due=due))
        self.assertIn("今天不动", self.lines(done | {month: 20}, cap=20, due=due))
        text = self.lines({5: 5, month: 0}, cap=20, due=due)     # 档位先买，剩下的上限才给每月另买
        self.assertIn("今天买 20 份**（跌 10% 档 10 份、每月另买 10 份）", text)
        self.assertIn("剩下的 10 份", text)

    def test_monthly_extra_needs_the_ledger_too(self):
        """没说这个月另买过几份，就先问，不给份数，也不说“不动”。"""
        due = {5: 5, common.MONTHLY: 20}
        for bought in (None, {5: 5}):
            text = self.lines(bought, cap=20, due=due)
            self.assertIn("--monthly 0", text)
            self.assertNotIn("今天买 ", text)
            self.assertNotIn("不动", text)

    def test_reading_the_option(self):
        tiers = [5, 10, 20]
        self.assertIsNone(common.read_bought(None, tiers))
        self.assertEqual(common.read_bought(["0"], tiers), {})
        self.assertEqual(common.read_bought(["5=5,10%=2.5"], tiers), {5: 5, 10: 2.5})
        for bad in (["15=5"], ["5"], ["5=5", "5=1"], [], ["5=-1"]):
            with self.assertRaises(SystemExit, msg=str(bad)):
                common.read_bought(bad, tiers)


class Confirmed(unittest.TestCase):
    """只有读者自己的、写明哪天确认的规则，才给买卖结论。"""
    today = dt.date(2026, 12, 28)

    def test_needs_status_and_date(self):
        yes = {"status": "现行", "confirmed_on": "2026-12-28"}
        self.assertTrue(common.confirmed({}, yes, self.today))
        self.assertFalse(common.confirmed({"status": "待确认"}, yes, self.today))
        for no in ({}, {"status": "现行"}, dict(yes, confirmed_on=""), dict(yes, confirmed_on="2026-12-29"), dict(yes, status="草案")):
            self.assertFalse(common.confirmed({}, no, self.today), no)

    def test_copied_example_is_still_a_demo(self):
        """把示例原样复制成自己的规则，还不算确认。"""
        with open(common.EXAMPLE_RULES, encoding="utf-8") as fh:
            data = json.load(fh)
        real = index_reading.rule_file, spx_reading.rule_file
        index_reading.rule_file = spx_reading.rule_file = lambda: (data, True)
        try:
            self.assertEqual({r["active"] for r in index_reading.load_rules()[0]}, {False})
            self.assertFalse(spx_reading.load_rule()[1])
            data.update(status="现行", confirmed_on="2026-01-01")
            self.assertEqual({r["active"] for r in index_reading.load_rules()[0]}, {True})
            self.assertTrue(spx_reading.load_rule()[1])
        finally:
            index_reading.rule_file, spx_reading.rule_file = real

    def test_null_means_not_written_but_never_confirms(self):
        """每天上限写成 null 就是没有上限；某一条的确认日期写成 null，是还没确认，不能改用最外层的。"""
        with open(common.EXAMPLE_RULES, encoding="utf-8") as fh:
            data = json.load(fh)
        data.update(status="现行", confirmed_on="2026-01-01")
        optional = ["daily_cap", "monthly_extra", "valuation_index", "total_return_index"]
        data["indices"][0].update(dict.fromkeys(optional))
        data["indices"][1]["confirmed_on"] = data["indices"][2]["status"] = data["sp500"]["confirmed_on"] = None
        with tempfile.TemporaryDirectory() as folder, unittest.mock.patch.object(common, "MINE", folder):
            with open(os.path.join(folder, "指数规则.json"), "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            rules, _ = index_reading.load_rules()
            self.assertFalse(spx_reading.load_rule()[1])
        self.assertEqual([r["active"] for r in rules], [True, False, False])
        self.assertEqual([k for k in optional if k in rules[0]], [])


class TwoMoments(unittest.TestCase):
    """最近收盘和今天盘中各算一遍，每一档取该有的较大的那个。"""
    rule = dict(name="测试", type="drawdown", price_index="000000", valuation_start="00000000", rulers=["pe"], tiers=[5, 10, 20],
                units_per_point=1, multipliers=[[0, 1]], active=True)

    def report(self, last, now, closed=False, **more):
        """300 天都是 100 点，最后收盘在 last；今天的点位是 now（None 是没有）。"""
        price = [100.0] * 299 + [last]
        s = dict(days=[f"{i:08d}" for i in range(300)], price=price, total=price, pe=[p / 5 for p in price], div=None,
                 bond=lambda day: 2.0)
        live = dict(day="99999999", ratio=now / last, closed=closed) if now else None
        stale = more.pop("_stale", None)
        return printed(index_reading.report_drawdown, dict(self.rule, **more), s, live, None, s, {}, 0, stale)

    def test_close_confirmed_then_bounces(self):
        """昨天收盘跌到 20% 档，今天盘中涨 8% 回到上方：收盘已经确认，照买。"""
        text = self.report(80.0, 86.4)
        self.assertIn("今天买 35 份", text)
        self.assertIn("今天盘中涨回上方也照买", text)

    def test_falls_during_the_day(self):
        text = self.report(100.0, 89.0)
        self.assertIn("今天买 15 份", text)
        self.assertIn("今天盘中到档", text)

    def test_after_the_close_only_the_new_close_counts(self):
        """今天收盘已经回到 20% 档上方，昨天的收盘就不再算数。"""
        text = self.report(80.0, 86.4, closed=True)
        self.assertIn("今天买 15 份", text)
        self.assertIn("已回到档位上方，先不补", text)

    def test_old_data_gives_no_amounts(self):
        """行情没更新：表里和结论里都不给份数。"""
        text = self.report(80.0, None, _stale="行情只到 2026-12-01。")
        self.assertIn("**待核验**", text)
        self.assertNotIn("20 份", text)

    def test_monthly_extra(self):
        """便宜度到了，档位却一档没到：结论里要有每月另买，不能只说“没有要买的”。数据旧了，就写待核验。"""
        more = dict(monthly_extra=dict(score=0, units=20))
        text = self.report(100.0, None, **more)
        self.assertIn("**现在满足**", text)
        self.assertIn("--monthly 0", text)
        self.assertNotIn("今天没有要手动买的档位", text)
        text = self.report(100.0, None, _stale="行情只到 2026-12-01。", **more)
        self.assertNotIn("现在满足", text)
        self.assertNotIn("20 份", text)

    def test_unconfirmed_rule_is_a_demo(self):
        text = self.report(80.0, None, active=False)
        self.assertIn("不当作买卖结论", text)
        self.assertNotIn("- 结论", text)

    def test_position_never_sells_just_because_it_rose(self):
        """按便宜度定仓位的，没降过档、也没超过满仓金额，同一档里涨多了不卖。"""
        n = 900
        price = [100.0 + 10 * ((i * 7) % 13) / 13 for i in range(n)]
        s = dict(days=[f"{i:08d}" for i in range(n)], price=price, total=price, pe=[p / 5 for p in price], div=None, bond=lambda day: 2.0)
        rule = dict(name="测试", type="position", valuation_start="00000000", rulers=["pe"], bounds=[25, 40, 55, 70, 90],
                    weights=[0, 25, 50, 75, 100, 150], active=True)
        text = printed(index_reading.report_position, rule, s, None)
        self.assertIn("除了这两种，同一档里涨多了不卖", text)
        self.assertIn("没超过满仓金额，就留着", text)
        self.assertNotIn("高出的照卖", text)
        self.assertIn("待核验", printed(index_reading.report_position, rule, s, None, "行情只到 2026-12-01。"))


class SP500(unittest.TestCase):
    def report(self, today="20261228", month_gap=0, cape=20.0, **kw):
        """一年都是 100 点，最后一天 89 点；席勒过去 20 年在 20—40 之间来回，现在是 cape。"""
        first = dt.date(2025, 11, 1)
        rows = [[(first + dt.timedelta(days=i)).strftime("%Y%m%d"), 100.0] for i in range(420)] + [["20261226", 89.0]]
        months, year, month = [], 2005, 1
        while (year, month) <= (2026, 12 - month_gap):
            months.append([f"{year}{month:02d}01", 100.0, 20.0 + len(months) % 21])
            year, month = (year, month + 1) if month < 12 else (year + 1, 1)
        rule = common.load_json(common.EXAMPLE_RULES)["sp500"]
        return printed(spx_reading.report, rows, months, rule, True, own_cape=cape, bought={}, today=today, **kw)

    def test_buys_when_cheap(self):
        self.assertIn("今天买 10 份", self.report())

    def test_brake(self):
        text = self.report(cape=40.0)
        self.assertIn("刹车中", text)
        self.assertIn("今天没有要手动买的档位", text)

    def test_cache_misses_the_last_close(self):
        """这次没取到、缓存里又缺了最近一个收盘：哪怕只旧一天，也不给份数。取到了，就是节假日没开市，照常。"""
        self.assertIn("今天买 10 份", self.report(today="20261230", fetched=True))
        self.assertIn("今天买 10 份", self.report(today="20261230", fetched=False, last_close="20261226"))
        text = self.report(today="20261230", fetched=False, last_close="20261229")
        self.assertIn("待核验", text)
        self.assertNotIn("今天买 ", text)

    def test_old_prices_or_old_table(self):
        """收盘旧了，或者月表旧了又没自己填席勒：不给份数，也不给定投倍数。"""
        for text in (self.report(today="20270115"), self.report(month_gap=6, cape=None)):
            self.assertIn("待核验", text)
            self.assertNotIn("今天买 ", text)
            self.assertNotIn("倍**。倍数在每季", text)


class Levels(unittest.TestCase):
    bounds = [25, 40, 55, 70, 90]

    def walk(self, *scores):
        return common.walk_levels(scores, self.bounds)

    def test_hysteresis(self):
        self.assertEqual(self.walk(60, 72, 74.9, 75, 70, 65.1, 64.9), [3, 3, 3, 4, 4, 4, 3])

    def test_jump_over_several(self):
        """一次跨过好几档，也要逐条检查回差。"""
        self.assertEqual(self.walk(60, 96), [3, 5])
        self.assertEqual(self.walk(60, 92), [3, 4])

    def test_reentry(self):
        """清仓以后，便宜度回到 50 才重新买。"""
        self.assertEqual(self.walk(60, 15, 45, 49.9, 50), [3, 0, 0, 0, 2])


class Cheapness(unittest.TestCase):
    def test_direction(self):
        self.assertEqual(common.pct_low([10, 11, 12, 13], 10), 75)
        self.assertEqual(common.pct_high([1, 2, 3, 4], 4), 75)

    def test_missing_pe_is_projected(self):
        """末尾缺的市盈率按指数涨跌推算，不能拿昨天的市盈率配今天的点位。"""
        pe, n = common.fill_pe([100, 110, 121], [10, 11, None])
        self.assertEqual(n, 1)
        self.assertAlmostEqual(pe[-1], 12.1)

    def test_dividend_points(self):
        """价格不动、全收益每天多一点，一年的分红等于多出来的那部分。"""
        n = common.WINDOW + 1
        price = [100.0] * n
        total = [100.0 * 1.0001 ** i for i in range(n)]
        self.assertAlmostEqual(common.yearly_dividend(price, total)[-1], 100 * 0.0001 * common.WINDOW, places=6)

    def test_merge_refuses_revised_history(self):
        old = [["20260101", 100.0], ["20260102", 101.0]]
        self.assertIsNone(common.merge(old, [["20260102", 90.0], ["20260103", 91.0]]))
        self.assertEqual(len(common.merge(old, [["20260102", 101.0], ["20260103", 102.0]])), 3)

    def test_example_rules(self):
        with open(os.path.join(ROOT, "tools", "example_rules.json"), encoding="utf-8") as fh:
            for rule in json.load(fh)["indices"]:
                index_reading.check_rule(rule)


class Valuation(unittest.TestCase):
    def test_constant_growth(self):
        """每一段假设都一样时，三段加起来要等于一条公式：下一年现金 ÷（要求回报 − 增速）。"""
        g, back, r = 4.0, 16.0, 10.0
        case = valuation.check(dict(
            company="测试", price=10, required_return=r, shares=1, net_financial_assets=0, last_year=dict(revenue=100),
            scenarios=[dict(name="一", probability=100, revenue_growth=[g] * 10, net_margin=10, cash_conversion=100 * (1 - g / back),
                            fade_years=7, fade_return=back, terminal_growth=g, terminal_return=back)]))
        self.assertAlmostEqual(valuation.expected(case, r), 10.4 * (1 - g / back) / 0.06, places=6)

    def test_bank_formula(self):
        """银行：回报率和分红率不变时，要等于 每股净资产 ×（回报率 − 增速）÷（要求回报 − 增速）。"""
        roe, g, r = 12.0, 4.0, 10.0
        case = valuation.check(dict(
            company="测试", model="bank", price=10, required_return=r, bvps=20.0,
            scenarios=[dict(name="一", probability=100, roe=[roe] * 10, payout=100 * (1 - g / roe), terminal_growth=g, terminal_roe=roe)]))
        self.assertAlmostEqual(valuation.expected(case, r), 20 * (roe - g) / (r - g), places=6)

    def test_implied_return(self):
        for name in ("company_a.json", "company_b.json", "bank.json"):
            case = example(name)
            r = case["required_return"]
            self.assertAlmostEqual(valuation.implied_return(case, valuation.expected(case, r)), r, places=6)

    def test_bad_input_stops(self):
        with open(os.path.join(ROOT, "tools", "examples", "company_a.json"), encoding="utf-8") as fh:
            raw = json.load(fh)
        raw["scenarios"][0]["probability"] = 35
        with self.assertRaises(SystemExit):
            valuation.check(raw)

    def test_nonsense_numbers_stop(self):
        """概率合计 100% 但有负数、股本是零、数字写成文字，都要停下。"""
        path = os.path.join(ROOT, "tools", "examples", "company_a.json")

        def broken(change):
            with open(path, encoding="utf-8") as fh:
                raw = json.load(fh)
            change(raw)
            with self.assertRaises(SystemExit):
                valuation.check(raw)

        def odds(raw):
            for sc, p in zip(raw["scenarios"], (-10, 90, 20)):
                sc["probability"] = p
        broken(odds)
        broken(lambda raw: raw.update(shares=0))
        broken(lambda raw: raw.update(price="20"))
        broken(lambda raw: raw.update(first_year_share=150))
        broken(lambda raw: raw["scenarios"][1].update(terminal_return=0))
        broken(lambda raw: raw["scenarios"][1]["revenue_growth"].__setitem__(3, None))

    def test_percent_written_as_decimal(self):
        """要求回报 10% 写成了 0.1：直接说该写 10。文件里和命令行里都一样。"""
        path = os.path.join(ROOT, "tools", "examples", "company_a.json")
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
        with self.assertRaisesRegex(SystemExit, "10% 写成 10"):
            valuation.check(dict(raw, required_return=0.1))
        real = sys.argv
        try:
            for job, words in ((valuation.main, [path, "--rate", "0.1"]), (bridge.main, [path, path, "--rate", "0.1"]),
                               (hurdle.main, ["--rf", "1.5", "--erp", "0.05", "--beta", "1.4"])):
                sys.argv = ["测试", *words]
                with self.assertRaisesRegex(SystemExit, "10% 写成 10"):
                    printed(job)
        finally:
            sys.argv = real

    def test_wrong_units_are_noticed(self):
        """金额按亿、股本按股填，每股价值只剩零头：提醒查单位。照样子写的例子不提醒。"""
        case = example("company_a.json")
        self.assertNotIn("单位", "\n".join(valuation.warnings_for(case, 10)))
        for shares in (case["shares"] * 1e8, case["shares"] / 1e4):
            self.assertIn("查单位", "\n".join(valuation.warnings_for(dict(case, shares=shares), 10)))

    def test_shrinking_frees_no_cash(self):
        """生意在缩的时候，过渡期和永续期的现金最多等于利润，不自动多出一笔。"""
        case = example("company_a.json")
        sc = dict(case["scenarios"][0], revenue_growth=[-3] * 10, terminal_growth=-1)
        self.assertTrue(all(cash <= profit for _, profit, cash in valuation.fade_path(case, sc, 10.0)))
        frozen = valuation.parts(case, dict(sc, terminal_return=1000), 10)["terminal"]
        self.assertAlmostEqual(valuation.parts(case, sc, 10)["terminal"], frozen)

    def test_warnings(self):
        """增长不花钱、开头接不上、最差情景也比现价高，都要提醒。"""
        case = example("company_a.json")
        for sc in case["scenarios"]:
            sc["cash_conversion"] = 100
            sc["net_margin"] = 20
        case["price"] = 1.0
        text = "\n".join(valuation.warnings_for(case, 10))
        for word in ("增长不要钱吗", "开头接不上", "也比现价高"):
            self.assertIn(word, text)

    def test_moved_probability_keeps_total(self):
        case = valuation.moved_probability(example("company_a.json"), 10, 50, True)
        self.assertAlmostEqual(sum(s["probability"] for s in case["scenarios"]), 100)
        self.assertTrue(all(s["probability"] >= 0 for s in case["scenarios"]))


class Bridge(unittest.TestCase):
    def test_walks_from_a_to_b(self):
        a = example("company_a.json")
        b = bridge.line_up(a, example("company_b.json"))
        r = bridge.bridge(a, b, 10)
        self.assertAlmostEqual(r["steps"][-1][1], r["end"], places=9)
        self.assertAlmostEqual(sum(s[2] for s in r["steps"]), r["end"] - r["start"], places=9)
        self.assertTrue(r["low"] <= min(r["start"], r["end"]) and r["high"] >= max(r["start"], r["end"]))

    def test_matches_by_name(self):
        a, b = example("company_a.json"), example("company_b.json")
        b["scenarios"].reverse()
        self.assertEqual([s["name"] for s in bridge.line_up(a, b)["scenarios"]], [s["name"] for s in a["scenarios"]])

    def test_same_file_no_gap(self):
        a = example("bank.json")
        r = bridge.bridge(a, bridge.line_up(a, example("bank.json")), 11)
        self.assertEqual((r["high"], r["low"]), (r["start"], r["start"]))


class Hurdle(unittest.TestCase):
    def test_dividend_and_bonus(self):
        """10 送 10 加每股分 1 元：价格从 21 变成 10，其实没跌。"""
        d0, d1 = dt.date(2026, 6, 5), dt.date(2026, 6, 12)
        r = hurdle.week_returns([(d0, 21.0), (d1, 10.0)], [(dt.date(2026, 6, 10), 1.0, 1.0)])
        self.assertAlmostEqual(list(r.values())[0], 0.0)

    def test_total_beta(self):
        market = {(2026, w): (0.02 if w % 2 else -0.02) for w in range(1, 53)}
        stock = {k: 1.5 * v for k, v in market.items()}
        n, _, _, beta, total = hurdle.stats(stock, market, (2025, 52))
        self.assertEqual(n, 52)
        self.assertAlmostEqual(beta, 1.5)
        self.assertAlmostEqual(total, 1.5)


class Live(unittest.TestCase):
    """今天的点位：三个来源依次试，对不上的不用。"""
    NAMES = ("live_csindex", "live_tencent", "live_eastmoney")

    def ask(self, *answers, now="202612281431", last="20261225"):
        """answers 依次是三个来源的回答：(现在, 昨收, "20261228143000")，None 表示连不上。返回 (结果, 问了几个来源)。
        now 是问的那一刻，last 是手上最后一个收盘的日期。"""
        asked = []

        def source(answer):
            def reply(code):
                asked.append(code)
                if answer is None:
                    raise OSError("连不上")
                return answer[0], answer[1], dt.datetime.strptime(answer[2], "%Y%m%d%H%M%S").replace(tzinfo=common.BEIJING)
            return reply
        real = [getattr(common, n) for n in self.NAMES]
        for n, answer in zip(self.NAMES, answers):
            setattr(common, n, source(answer))
        try:
            moment = dt.datetime.strptime(now, "%Y%m%d%H%M").replace(tzinfo=common.BEIJING)
            return common.index_live("000510", last, 1000.0, moment), len(asked)
        finally:
            for n, f in zip(self.NAMES, real):
                setattr(common, n, f)

    def test_first_good_answer_wins(self):
        r, asked = self.ask((970, 1000, "20261228143000"), None, None)
        self.assertEqual((r["day"], round(r["ratio"], 4), r["closed"], asked), ("20261228", 0.97, False, 1))

    def test_falls_back(self):
        """第一个连不上、第二个给的是旧日期，就用第三个。"""
        r, asked = self.ask(None, (970, 1000, "20261225150000"), (980, 1000, "20261228150003"), now="202612281530")
        self.assertEqual((round(r["ratio"], 4), r["closed"], asked), (0.98, True, 3))

    def test_must_be_from_today(self):
        """手上只有 12 月 24 日的收盘，来源停在 25 日盘中：到了 28 日，哪怕钟点一样，也不能把它当成今天。"""
        for clock in ("100000", "143000"):
            old = (970, 1000, "20261225" + clock)
            self.assertEqual(self.ask(old, old, old, last="20261224"), (None, 3))

    def test_must_be_recent(self):
        """下午两点半了，来源还停在上午 10 点：不用。午休时停在 11:30 是正常的。收盘以后，要等到 15:00 以后的那条。"""
        self.assertIsNone(self.ask((970, 1000, "20261228100000"), None, None)[0])
        self.assertIsNotNone(self.ask((970, 1000, "20261228113000"), None, None, now="202612281255")[0])
        self.assertIsNone(self.ask((970, 1000, "20261228145800"), None, None, now="202612281502")[0])

    def test_wrong_numbers_are_not_used(self):
        for bad in ((970, 1000, "20261225150000"), (970, 1010, "20261228143000"),
                    (600, 1000, "20261228143000"), (0, 1000, "20261228143000"), None):
            self.assertEqual(self.ask(bad, bad, bad), (None, 3))

    def test_reading_each_source(self):
        """照三家真实返回的样子写的例子，2026-12-25 收盘。"""
        real = common.get_json, common.tencent
        urls = []

        def fake(url, *_, **__):
            urls.append(url)
            if "csindex" in url:
                return {"data": {"intraDayHeader": {"tradeDate": "2026-12-25", "tradeTime": "16:29:57", "closePre": 4726.73, "current": 4686.13}}}
            return {"data": {"f43": 468613, "f59": 2, "f60": 472673, "f86": 1798186221}}
        common.get_json = fake
        common.tencent = lambda codes: {codes[0]: ["", "中证A500", "000510", "4686.13", "4726.73"] + [""] * 25 + ["20261225161021"]}
        try:
            for name in self.NAMES:
                now, prev, when = getattr(common, name)("000510")
                self.assertEqual((now, prev, when.strftime("%Y%m%d")), (4686.13, 4726.73, "20261225"), name)
            common.live_eastmoney("930955")
        finally:
            common.get_json, common.tencent = real
        self.assertIn("secid=1.000510", urls[1])
        self.assertIn("secid=2.930955", urls[2])

    def test_last_weekday(self):
        """周一早上，最近的收盘应该是上周五的；周一傍晚，应该有周一的了。"""
        at = lambda h: dt.datetime(2026, 12, 28, h, 0, tzinfo=common.BEIJING)
        self.assertEqual([common.last_weekday(at(h)) for h in (8, 18)], ["20261225", "20261228"])

    def test_no_close_after_three(self):
        """过了 15:00 只认今天的收盘。没取到，就不能拿昨天的收盘说今天买几份；联没联网都一样。"""
        at = lambda *when: dt.datetime(2026, 12, *when, tzinfo=common.BEIJING)
        for fetched in (True, False):
            s = dict(days=["20261225"], fetched=fetched)
            self.assertIsNone(index_reading.why_stale(s, at(28, 14, 30)))        # 周一收盘以前：上周五的收盘还算数
            self.assertIn("15:00", index_reading.why_stale(s, at(28, 15, 30)))   # 周一收盘以后：要等周一的
            self.assertIsNone(index_reading.why_stale(s, at(27, 15, 30)))        # 周日没有新的收盘
            self.assertIsNone(index_reading.why_stale(dict(s, days=["20261228"]), at(28, 15, 30)))

    def test_whole_run_after_three(self):
        """从头跑一遍：15:30、今天的点位取不到，结论是待核验，不是“今天买”。14:30 照最近收盘算，同时提醒没取到今天的。"""
        self.assertIn("**待核验**", self.whole_run(15, 30))
        self.assertNotIn("今天买 ", self.whole_run(15, 30))
        text = self.whole_run(14, 30)
        self.assertIn("今天买 20 份", text)
        self.assertIn("没取到今天的点位", text)

    def whole_run(self, hour, minute, *options):
        """测试用的一条规则：上周五收盘跌到 20% 档，今天的点位三个来源都连不上。返回打印出来的字。"""
        rule = dict(name="测试", type="drawdown", price_index="000000", valuation_start="00000000", rulers=["pe"], tiers=[20],
                    units_per_point=1, multipliers=[[0, 1]], daily_cap=20, active=True)
        price = [100.0] * 299 + [80.0]
        s = dict(days=[f"{i:08d}" for i in range(299)] + ["20261225"], price=price, total=price, pe=[p / 5 for p in price], div=None,
                 bond=lambda day: 2.0, bond_day="20261225", fetched=True)
        fakes = [(index_reading, "load_rules", lambda: ([rule], True)), (index_reading, "needed", lambda *_: None),
                 (index_reading, "load_series", lambda *_: s), (index_reading, "index_live", lambda *_: None),
                 (sys, "argv", ["index_reading.py", "测试", "--bought", "0", *options])]
        fakes += [(where, "beijing_now", lambda: dt.datetime(2026, 12, 28, hour, minute, tzinfo=common.BEIJING))
                  for where in (common, index_reading)]
        real = [getattr(where, name) for where, name, _ in fakes]
        for where, name, fake in fakes:
            setattr(where, name, fake)
        try:
            return printed(index_reading.main)
        finally:
            for (where, name, _), old in zip(fakes, real):
                setattr(where, name, old)

    def test_negative_numbers_are_refused(self):
        """--today -5 不能把每天 20 份的上限变成 25 份。"""
        self.assertIn("今天不再买", self.whole_run(14, 30, "--today", "20"))
        for bad in (["--today", "-5"], ["--today", "nan"], ["--today", "inf"], ["--monthly", "-1"], ["--unit", "0"], ["--unit", "-100"]):
            with self.assertRaises(SystemExit, msg=str(bad)), contextlib.redirect_stderr(io.StringIO()):
                self.whole_run(14, 30, *bad)

    def test_us_day_not_closed_yet(self):
        rows = [["20261224", 1.0], ["20261228", 2.0]]
        at = lambda h: dt.datetime(2026, 12, 28, h, 30, tzinfo=dt.timezone.utc)
        self.assertEqual(spx_reading.closed_only(rows, at(16)), rows[:1])
        self.assertEqual(spx_reading.closed_only(rows, at(21)), rows)


class FirstFetch(unittest.TestCase):
    """第一次取十几年历史：网站卡住很常见，不能一卡就从头来。"""

    def setUp(self):
        self.real = common.DATA, common.get_json, common.beijing_now
        self.folder = tempfile.TemporaryDirectory()
        common.DATA = self.folder.name
        common.beijing_now = lambda: dt.datetime(2026, 12, 28, 12, 0, tzinfo=common.BEIJING)
        self.asked = []

    def tearDown(self):
        common.DATA, common.get_json, common.beijing_now = self.real
        self.folder.cleanup()

    def site(self, broken=()):
        """假装的中证官网，每段给一天的数；broken 里的年份读超时。"""
        def reply(url, *_, **__):
            begin = re.search(r"startDate=(\d{8})", url).group(1)
            self.asked.append(begin[:4])
            if begin[:4] in broken:
                raise OSError("The read operation timed out")
            return {"data": [{"tradeDate": begin, "close": 100.0, "peg": 12.0}]}
        return reply

    def test_picks_up_where_it_stopped(self):
        """第三段超时：前两段已经存下，再跑一次只取剩下的。取完以后，临时存的几段都清掉。"""
        common.get_json = self.site(broken=("2021",))
        with self.assertRaises(OSError):
            common.csindex("000906", "20110101")
        self.assertEqual(self.asked, ["2011", "2016", "2021"])
        self.asked, common.get_json = [], self.site()
        rows = common.csindex("000906", "20110101")
        self.assertEqual(self.asked, ["2021", "2026"])
        self.assertEqual([r[0] for r in rows], ["20110101", "20160101", "20210101", "20260101"])
        self.assertEqual(os.listdir(common.DATA), [])

    def test_old_pieces_are_not_used(self):
        """隔了几天才再跑，之前存的那几段重新取。"""
        common.get_json = self.site(broken=("2021",))
        with self.assertRaises(OSError):
            common.csindex("000906", "20110101")
        for name in os.listdir(common.DATA):
            os.utime(os.path.join(common.DATA, name), (time.time() - 3 * 86400,) * 2)
        self.asked, common.get_json = [], self.site()
        common.csindex("000906", "20110101")
        self.assertEqual(self.asked, ["2011", "2016", "2021", "2026"])

    def test_each_index_once_from_the_earliest_year(self):
        """两条规则用到同一只指数，一条从 2016 年起、一条从 2011 年起：只取一次，取早的那个。先后换一下也一样。"""
        real, seen = index_reading.index_rows, []
        index_reading.index_rows = lambda code, year, offline: seen.append((code, year))
        bonds, index_reading.bond_rows = index_reading.bond_rows, lambda offline: None
        try:
            rules = [dict(price_index="000906", valuation_start="20160104"),
                     dict(price_index="000510", price_from="2024", valuation_index="000906", valuation_start="20110628")]
            index_reading.needed(rules, False)
            index_reading.needed(rules[::-1], False)
        finally:
            index_reading.index_rows, index_reading.bond_rows = real, bonds
        self.assertEqual(sorted(seen), [("000510", "2024")] * 2 + [("000906", "2011")] * 2)

    def test_history_long_enough_for_cheapness(self):
        """照抄宽基的例子换成别的指数、忘了改 price_from：便宜度用的就是这条指数，要从 valuation_start 那年取起。"""
        rule = dict(price_index="000300", price_from="2024", valuation_start="20050408")
        self.assertEqual(index_reading.first_year(rule), "2005")
        self.assertEqual(index_reading.first_year(dict(rule, valuation_index="000300")), "2005")
        self.assertEqual(index_reading.first_year(dict(rule, valuation_index="000906")), "2024")
        self.assertEqual(index_reading.first_year(dict(rule, price_from="2002")), "2002")

    def test_says_when_history_is_shorter_than_written(self):
        """规则里写从 2005 年比起，实际 2016 年才有数：要说出来。写对了就不说。"""
        rows = [[(dt.date(2016, 1, 4) + dt.timedelta(days=i)).strftime("%Y%m%d"), 100.0, 12.0] for i in range(400)]
        real = index_reading.index_rows, index_reading.bond_rows
        index_reading.index_rows = lambda *_: (rows, None)
        index_reading.bond_rows = lambda *_: ([["20160104", 3.0]], None)
        try:
            for start, told in (("20050408", True), ("20160104", False), ("20160601", False)):
                notes = []
                index_reading.load_series(dict(name="测试", type="position", price_index="000300", valuation_start=start), True, notes)
                self.assertEqual(any("才有" in x for x in notes), told, (start, notes))
        finally:
            index_reading.index_rows, index_reading.bond_rows = real

    def test_rules_that_cannot_work_stop(self):
        """股息率只能用自己的历史；按便宜度定仓位的，也不能另用别的指数算便宜度。"""
        base = dict(name="测试", price_index="000922", total_return_index="H00922", valuation_index="000906", valuation_start="20110628")
        tiers = dict(type="drawdown", tiers=[5], units_per_point=1, multipliers=[[25, 1]])
        index_reading.check_rule(dict(base, rulers=["pe"], **tiers))
        for bad in (dict(base, rulers=["pe", "dividend"], **tiers),
                    dict(base, rulers=["pe"], type="position", bounds=[50], weights=[0, 100])):
            with self.assertRaises(SystemExit):
                index_reading.check_rule(bad)

    def test_rule_percents_written_as_decimals(self):
        """规则里的百分数写成了小数：分红压力测试降 0.1%，等于没测。停下来说清楚。照样子写的示例都能过。"""
        with open(common.EXAMPLE_RULES, encoding="utf-8") as fh:
            red, tech = [r for r in json.load(fh)["indices"] if "dividend_stress" in r or r["type"] == "position"]
        for good in (red, tech, dict(tech, tolerance=0), dict(red, dividend_stress=0)):
            index_reading.check_rule(good)
        for bad in (dict(red, dividend_stress=0.1), dict(tech, tolerance=0.15), dict(tech, earnings_check=[-0.1, 0.5]),
                    dict(tech, weights=[x / 100 for x in tech["weights"]])):
            with self.assertRaisesRegex(SystemExit, "10% 写成 10"):
                index_reading.check_rule(bad)

    def test_example_rules_say_when_history_really_starts(self):
        """人工智能那条指数 2015 年 7 月才有市盈率，示例要照实写，不然第一次跑就提醒“历史短了”。"""
        with open(common.EXAMPLE_RULES, encoding="utf-8") as fh:
            rule = next(r for r in json.load(fh)["indices"] if r["price_index"] == "930713")
        self.assertEqual((rule["valuation_start"], index_reading.first_year(rule)), ("20150716", "2015"))

    def test_missing_index_points_to_the_table(self):
        """问一只规则里没有的指数：说清楚去哪看怎么填，而且那一节真的在。"""
        real, sys.argv = sys.argv, ["测试", "没有这只指数", "--offline"]
        try:
            with self.assertRaisesRegex(SystemExit, "tools/README.md 的“(.+?)”") as caught:
                printed(index_reading.main)
        finally:
            sys.argv = real
        title = re.search("tools/README.md 的“(.+?)”", str(caught.exception)).group(1)
        with open(os.path.join(ROOT, "tools", "README.md"), encoding="utf-8") as fh:
            part = re.split(f"(?m)^#+ {title}$", fh.read())[1].split("\n#")[0]
        with open(common.EXAMPLE_RULES, encoding="utf-8") as fh:
            examples = json.load(fh)["indices"]
        rows = [[x.strip() for x in line.strip("| \n").split("|")] for line in part.split("\n") if re.search(r"\d{6}`", line)]
        self.assertGreaterEqual(len(rows), 3)
        for name, base, price, total, start in rows:   # 照表改出来的规则，要能过检查，历史也够得着
            rule = dict(next(r for r in examples if r["name"].startswith(base.split("，")[0])), name=name,
                        price_index=price.strip("`"), total_return_index=total.strip("`"), valuation_start=start.strip("`"))
            for key in re.findall("`(valuation_index|valuation_note)`", rows[0][1]) if "两行" in base else ():
                del rule[key]
            index_reading.check_rule(rule)
            self.assertRegex(rule["price_index"] + " " + rule["total_return_index"] + " " + rule["valuation_start"], r"^(\d{6}|H\d{5}) H\d{5} 20\d{6}$")
            self.assertLessEqual(index_reading.first_year(rule), rule["valuation_start"][:4])

    def test_refused_means_stop(self):
        """网站拒绝访问（多半是短时间取得太多）：马上停，不接着敲，也不换 curl 再敲。别的错照旧重试，最后换 curl。"""
        for code, asked, curl in ((403, 1, 0), (429, 1, 0), (502, 3, 1)):
            error = urllib.error.HTTPError("http://example.invalid", code, "不行", None, None)
            with unittest.mock.patch("urllib.request.urlopen", side_effect=error) as opened, \
                    unittest.mock.patch("subprocess.run", side_effect=OSError("curl 也不行")) as ran, unittest.mock.patch("time.sleep"):
                with self.assertRaises(urllib.error.HTTPError):
                    common.http_get("http://example.invalid")
            self.assertEqual((opened.call_count, ran.call_count), (asked, curl), code)

    def test_two_at_a_time(self):
        """几只指数一起取，同时问中证官网的不超过两路。"""
        lock, now, most = threading.Lock(), [0], [0]
        quick = self.site()

        def reply(url, *_, **__):
            with lock:
                now[0] += 1
                most[0] = max(most[0], now[0])
            time.sleep(0.01)
            with lock:
                now[0] -= 1
            return quick(url)
        common.get_json = reply
        common.together([lambda c=c: common.csindex(c, "20110101") for c in ("000001", "000002", "000003", "000004")])
        self.assertEqual((most[0], len(self.asked)), (2, 16))


class Documents(unittest.TestCase):
    """文章里写给人照着跑的数字，要和脚本算出来的一样。改了脚本或例子，记得一起改文章。"""

    def read(self, *names):
        with open(os.path.join(ROOT, *names), encoding="utf-8") as fh:
            return fh.read()

    def test_walkthrough(self):
        """案例 07：封存时 17.10 和 16.57；改正两处事实以后 16.10 和 15.20。"""
        a, b = example("company_a.json"), example("company_b.json")
        before = [valuation.expected(a, 10), valuation.expected(b, 10)]
        a["net_financial_assets"] = 10.0
        for sc, cash in zip(b["scenarios"], (85, 80, 75)):
            sc["cash_conversion"] = cash
        text = self.read("案例", "07_虚构公司全流程.md")
        for got in before + [valuation.expected(a, 10), valuation.expected(b, 10)]:
            self.assertIn(f"{got:.2f}", text)
        for price in (14, 15, 16):
            for case in (a, b):
                self.assertIn(f"{valuation.implied_return(case, price):.1f}%", text)

    def test_single_file_example(self):
        """单文件版第 5 节给 AI 试算的例子。"""
        case = example("company_a.json")
        sc = case["scenarios"][1]
        p = valuation.parts(case, sc, 10)
        years = valuation.path(case, sc)
        fade = valuation.fade_path(case, sc, years[-1][1])
        text = self.read("单文件版.md")
        for got in list(p.values()) + [sum(p.values()), years[0][2], years[-1][1], fade[-1][1]]:
            self.assertIn(f"{got:.2f}", text)


class CommandLine(unittest.TestCase):
    def test_bad_rates_and_prices_stop(self):
        """要求回报写 0、负数，或者比永续增速还低：停下说明白，不能悄悄换成别的数，也不能崩掉。"""
        a, b = (os.path.join(ROOT, "tools", "examples", x) for x in ("company_a.json", "company_b.json"))
        real = sys.argv
        try:
            for job, more in [(valuation.main, [a, "--rate", "0"]), (valuation.main, [a, "--rate", "-5"]), (valuation.main, [a, "--rate", "1"]),
                              (valuation.main, [a, "--prices", "14", "-5"]), (valuation.main, [a, "--prices", "十四"]),
                              (bridge.main, [a, b, "--rate", "0"]), (bridge.main, [a, b, "--rate", "1"])]:
                sys.argv = ["测试"] + more
                with self.assertRaises(SystemExit, msg=str(more[1:])), contextlib.redirect_stderr(io.StringIO()):
                    printed(job)
        finally:
            sys.argv = real

    def test_lists_split_either_way(self):
        self.assertEqual(common.split_list(["14,15", "16，17", "18、19"]), ["14", "15", "16", "17", "18", "19"])
        self.assertEqual(common.split_list(None), [])


class Links(unittest.TestCase):
    def test_internal_links(self):
        """每个 markdown 文件里的相对链接都要指到真实存在的文件；页内锚点要有对应的标题。"""
        broken = []
        for folder, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in (".git", "data", "__pycache__", "我的")]
            for name in files:
                if not name.endswith(".md"):
                    continue
                here = os.path.join(folder, name)
                with open(here, encoding="utf-8") as fh:
                    text = fh.read()
                text = re.sub(r"```.*?```", "", text, flags=re.S)
                for target in re.findall(r"\]\(([^)\s]+)\)", text):
                    if re.match(r"[a-z]+:", target):
                        continue
                    file, _, anchor = target.partition("#")
                    goal = os.path.normpath(os.path.join(folder, file)) if file else here
                    if not os.path.exists(goal):
                        broken.append(f"{os.path.relpath(here, ROOT)} → {target}")
                    elif anchor and goal.endswith(".md"):
                        with open(goal, encoding="utf-8") as fh:
                            heads = [slug(h) for h in re.findall(r"^#+\s+(.+?)\s*$", fh.read(), re.M)]
                        if anchor not in heads:
                            broken.append(f"{os.path.relpath(here, ROOT)} → {target}（没有这个标题）")
        self.assertEqual(broken, [])


def slug(title):
    """GitHub 给标题生成锚点的办法：小写，去掉标点，空格变横线。"""
    title = re.sub(r"[`*]", "", title).strip().lower()
    return re.sub(r"[^\w\- ]", "", title).replace(" ", "-")


if __name__ == "__main__":
    unittest.main()
