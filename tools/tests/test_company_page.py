"""离线核对公司图表，以及浏览器与 Python 的两份估值计算。"""
import copy
import json
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(TOOLS))
from page import company as page, render
import valuation as v
import bridge


def example(name):
    return v.load(str(TOOLS/"examples"/(name+".json")))


def variant(n):
    case = example("company_a")
    scenarios = [dict(copy.deepcopy(case["scenarios"][1]),name=f"情景{i}",probability=100/n,
                      net_margin=12+i,terminal_growth=i*.5) for i in range(n)]
    return v.check(dict(case,scenarios=scenarios,currency="港元",net_financial_assets=-12,required_return=9))


def samples():
    for name in ("company_a","company_b","bank"):
        yield example(name)
    yield variant(1)
    yield variant(5)


class CompanyPage(unittest.TestCase):
    def test_charts(self):
        for case in samples():
            with self.subTest(case=case["company"],count=len(case["scenarios"])):
                r = v.valuation_result(case)
                doc = dict(result=r,supplied=False)
                with patch.object(page,"curve",wraps=page.curve) as traced:
                    html = page.draft_html(doc,12,"12 月 28 日")
                traced.assert_called_once()
                self.assertIn(f'门槛 {case["required_return"]:g}%',html)
                self.assertIn(page.money(r["center"]),html)
                self.assertIn(page.pct(r["annual"]),html)
                self.assertIn(case["currency"],html)
                self.assertEqual(html.count('class="stack"'),len(case["scenarios"]))
                for warning in r["warnings"]:
                    self.assertIn(render.e(warning),html)
                if case["model"]=="bank":
                    self.assertIn("期末净资产价值的现值",html)
                    self.assertNotIn("净金融资产",html)
                elif case["net_financial_assets"]<0:
                    self.assertIn('class="part3" title="净金融资产 -1.20" style="--n:3;left:0.0%',html)
                for row in r["scenarios"]:
                    sc = row["scenario"]
                    self.assertIn(sc["name"]+f'（概率 {sc["probability"]:g}%）',html)
                    self.assertIn(page.money(row["value"]),html)
                    self.assertIn(sc["story"],html)
                    for amount in row["parts"].values():
                        if amount:
                            self.assertIn(page.money(amount),html)
                changes = page.sensitivity(r,case["currency"])
                for label,lo,a,da,hi,b,db in r["sensitivity"]:
                    cells = [label,lo,page.money(a),page.signed(da),hi,page.money(b),page.signed(db)]
                    self.assertIn("".join(f"<td>{x}</td>" for x in cells),changes)
                lo,hi,bottom,top,prices,lines = page.curve(r,12)
                for anchor in (case["price"],r["center"],12):
                    self.assertTrue(lo<anchor<hi)
                for line,sc in zip(lines,case["scenarios"]+[None]):
                    for x,y in zip(prices,line):
                        self.assertEqual(y,v.implied_return(case,x,[sc] if sc else None))
                        if y is not None:
                            self.assertIn(f"{1000*(x-lo)/(hi-lo):.3f},{400*(top-y)/(top-bottom):.3f}",html)
                self.assertGreaterEqual(len(page.checks(case)),20)
                self.assertEqual((top-bottom)%4,0)
                grids = re.findall(r'type="range" min="(\S+)" max="(\S+)" step="(\S+)" value="0"',html)
                ctrls = list(page.controls(case))
                self.assertEqual(len(grids),len(ctrls))
                for ctrl,grid in zip(ctrls,grids):
                    low,high,step = map(float,grid)
                    self.assertAlmostEqual(low/step,round(low/step),6)
                    self.assertTrue(ctrl["lo"]<=low+1e-9<=1e-9 and -1e-9<=high-1e-9<=ctrl["hi"])

    def test_worth_less_than_nothing(self):
        case = v.check(dict(example("company_a"),net_financial_assets=-2600))
        r = v.valuation_result(case)
        self.assertLess(r["center"],0)
        html = page.draft_html(dict(result=r,supplied=False),None,"")
        self.assertIn("什么价都到不了 10%",html)
        self.assertNotIn("元以下",html)
        self.assertNotIn('class="anchor"',html)
        self.assertGreater(page.curve(r,None)[0],0)

    def test_drafts(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            def create(label,case):
                (p/f"估值_{label}.json").write_text(json.dumps(case),encoding="utf8")
            create("乙",example("company_b"))
            only = page.drafts(p,19.6)
            self.assertEqual(only[0]["label"],"乙")
            self.assertEqual(only[0]["result"]["case"]["price"],19.6)
            self.assertIn("你给的，12 月 28 日",page.draft_html(only[0],15,"12 月 28 日"))
            create("甲",example("company_a"))
            create("丁",variant(5))
            create("丙",variant(1))
            (p/"估值_坏.json").write_bytes(b"{")
            docs = page.drafts(p,None)
            self.assertEqual([x["label"] for x in docs],list("甲乙丙丁坏"))
            self.assertIn("error",docs[-1])
            a,b = [x["result"]["case"] for x in docs[:2]]
            result = bridge.bridge_result(a,b,a["required_return"])
            html = page.comparison(docs)
            self.assertIn("互相抵消",html)
            for name,value,delta in result["steps"]:
                self.assertIn(f"<td>{name}</td><td>{page.money(value)}</td><td>{page.signed(delta)}</td>",html)
            create("乙",example("bank"))
            self.assertIn("没法比",page.comparison(page.drafts(p,None)))

    def test_page_is_self_contained(self):
        import dashboard
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)/"公司"/"壶厂"
            folder.mkdir(parents=True)
            (folder/"估值_乙.json").write_text(json.dumps(variant(1)),encoding="utf8")
            (folder/"估值_坏.json").write_bytes(b"{")
            other = folder.parent/"只有规则"
            other.mkdir()
            (other/"现行规则.md").write_text("状态：现行。\n研究价：10元。",encoding="utf8")
            (Path(root)/"指数规则.json").write_text('{"indices":[]}',encoding="utf8")
            args = ["dashboard","--offline","--price","壶厂=19.6"]
            with patch.object(dashboard.c,"MINE",root),patch.object(sys,"argv",args), \
                    patch.object(dashboard.c,"setup_output"),patch("builtins.print"):
                dashboard.main()
            html = (Path(root)/"看板.html").read_text(encoding="utf8")
            self.assertIn("估值_坏.json 读不准",html)
            self.assertIn("现价 19.6 港元",html)
            self.assertIn("只有规则",html)
            self.assertNotIn("只有规则",html.split('<main id="company">')[1])
            self.assertEqual(html.count('class="manuscript"'),1)
            self.assertNotRegex(html,r"https?://|<script src")
            self.assertIn("default-src 'none'",html)

    def test_explain_missing_annual_return(self):
        case = variant(1)
        case["price"] = .01
        result = v.valuation_result(case)
        self.assertIsNone(result["annual"])
        html = page.price_plot(result, None, "元", "演示")
        self.assertIn("长期年回报算不出。从最高永续增速再加 0.05 个百分点算到 60%", html)
        self.assertNotIn("originalPin", html)

    def test_escape_and_gaps(self):
        case = variant(1)
        evil = "</script><script>alert(1)</script>"
        case["company"] = case["scenarios"][0]["story"] = case["scenarios"][0]["name"] = evil
        case["price"] = .01
        doc = dict(result=v.valuation_result(case),supplied=False)
        text = page.draft_html(doc,None,"")
        self.assertNotIn(evil,text)
        self.assertIn(render.e(evil),text)
        self.assertIn("算不出",text)
        self.assertIn("还没有写好估值的公司",page.company_page([],""))

    @unittest.skipUnless(shutil.which("node"),"没有 Node，跳过网页重算随机对照")
    def test_random(self):
        rng = random.Random(20261229)
        cases,answers = [],[]
        examples = list(samples())
        for j in range(2200):
            bank = j%2==1
            case = copy.deepcopy(examples[2] if bank else rng.choice([examples[i] for i in (0,1,3,4)]))
            case["first_cash_in_years"] = rng.uniform(0,1.8)
            case["required_return"] = rng.uniform(6,18)
            if bank:
                case["bvps"] = rng.uniform(8,40)
            else:
                case["first_year_share"] = rng.uniform(5,100)
                case["net_financial_assets"] = rng.uniform(-30,30)
                case["shares"] = rng.uniform(4,15)
            for s in case["scenarios"]:
                s["terminal_growth"] = rng.uniform(-2,4)
                if bank:
                    s["roe"] = [rng.uniform(6,20) for _ in range(case["years"])]
                    s["terminal_roe"] = rng.uniform(6,17)
                    s["payout"] = rng.uniform(10,80)
                else:
                    s["fade_years"] = rng.randint(0,24)
                    s["fade_return"] = rng.uniform(6,20)
                    s["terminal_return"] = rng.uniform(6,20)
                    s["revenue_growth"] = [rng.uniform(-5,14) for _ in range(case["years"])]
                    s["net_margin"] = rng.uniform(5,30)
                    s["cash_conversion"] = rng.uniform(35,110)
            moves = {x["key"]:rng.uniform(x["lo"],x["hi"]) if x["key"]!="fade_years" else
                     rng.randint(int(x["lo"]),int(x["hi"])) for x in page.controls(case)}
            new = case
            for k,delta in moves.items():
                new = dict(new,required_return=new[k]+delta) if k=="required_return" else v.shifted(new,k,delta)
            price = rng.uniform(.001,.2) if j%5<2 else rng.uniform(8,38)
            cases.append([case,moves,price])
            answers.append(page.answers(new,price))
        js = render.asset("calculate.js")+"""
const data=JSON.parse(require('fs').readFileSync(0,'utf8'));
console.log(JSON.stringify(data.map(([c,m,p])=>calculate(shifted(c,m),p))));
"""
        out = subprocess.run(["node","-e",js],input=json.dumps(cases).encode(),stdout=subprocess.PIPE,check=True)
        actual = json.loads(out.stdout)
        self.assertEqual(len(actual),len(answers))
        solved = sum(x[1] is not None for x in answers)
        self.assertGreaterEqual(solved,1000)
        worst = 0
        for i,(a,b) in enumerate(zip(actual,answers)):
            self.assertEqual(len(a),len(b))
            for x,y in zip(a,b):
                if y is None or x is None:
                    self.assertEqual(x,y,i)
                else:
                    worst = max(worst,abs(x-y)/(abs(y) or 1))
        self.assertLessEqual(worst,1e-9)
        self.stats = solved,worst
