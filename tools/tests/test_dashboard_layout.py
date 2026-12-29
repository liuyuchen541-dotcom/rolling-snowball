"""自定义档位、份数标签，和打印时不应出现的试算结果。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from page import render, company
import valuation


def gauge(levels):
    return render.gauge(dict(label="示例", scores=[67.2, 68], times=1, rule=dict(multipliers=levels)))


class Layout(unittest.TestCase):
    def test_narrow_segments(self):
        html = gauge([[70, 3], [68, 2], [67, 1]])
        self.assertIn('width:1%', html)
        self.assertEqual(html.count("<em "), 2)
        self.assertIn("67 分起</b> 1 倍", html)
        self.assertIn("68 分起</b> 2 倍", html)
        self.assertIn("70 分起</b> 3 倍", html)
        self.assertNotIn("railKey", gauge([[75, 3], [50, 1]]))

    def test_threshold_at_full_score(self):
        html = gauge([[100, 5], [60, 1]])
        self.assertIn("100 分</b> 5 倍", html)

    def test_no_fictitious_print_point(self):
        case = valuation.load(str(Path(__file__).resolve().parents[1]/"examples/company_a.json"))
        result = valuation.valuation_result(case)
        self.assertNotIn("originalPin", company.price_plot(dict(result, annual=None), None, "元", "演示"))
        self.assertIn("originalPin", company.price_plot(result, None, "元", "演示"))
