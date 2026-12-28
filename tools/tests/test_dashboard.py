"""看板离线回归。演示不依赖缓存，历史核对仅在对应快照上运行。"""
import datetime as dt
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import dashboard as d
import valuation
from test_ledger import HEAD, A, B, D

c, l = d.c, d.ledger


class Safety(unittest.TestCase):
    def setUp(self):
        self.now, self.data, self.book, self.companies = d.demo_inputs()
        c._memory.clear()
        self.addCleanup(c._memory.clear)

    def run_demo(self, book=None, own=True):
        return d.collect(self.data, own, self.now, True, self.book if book is None else book, {}, True)

    def test_empty_and_missing(self):
        a,b = self.run_demo(("缺文件", []))
        self.assertEqual([a["status"],b["status"]], ["待核验","不动"])
        self.assertIsNone(a["order"]["units"])
        a,b = self.run_demo(l.table(HEAD))
        self.assertEqual(a["order"]["units"], 20)
        self.assertEqual(b["status"], "不动")

    def test_false_buys(self):
        row = D.replace("中证a500", "示例宽基")
        for note in ["更正", "十份", "20份", "|少列|", HEAD.replace("份数", "金额"),
                     row.replace("15", "约10"),row.replace("15", "10-15"),row.replace("15", "0"),
                     row.replace("示例宽基", "宽基"),row.replace("已下单", "成交"),
                     row.replace("28日", "29日"),row.replace("12月", "13月"),
                     row.replace("20%", "15%"),row.replace("20%", "20%更正"),
                     row.replace("跌20%档", "月度"),row.replace("15", "-10"),
                     row.replace("已下单||", "已下单|更正|")]:
            with self.subTest(note=note):
                p = self.run_demo(l.table(HEAD+note))[0]
                self.assertEqual(p["status"], "待核验")
                self.assertIsNone(p["order"]["units"])
        for key,value in [("status","待确认"),("confirmed_on",""),("confirmed_on","2026-12-29"),
                          ("confirmed_on","2026-02-30")]:
            with patch.dict(self.data,{key:value}):
                self.assertEqual(self.run_demo()[0]["status"],"规则未覆盖")
        self.assertEqual(self.run_demo(own=False)[0]["status"],"规则未覆盖")

    def test_step_labels_stay_inside(self):
        html = d.render.small_plot([("20260101",50),("20260102",75)],75,None,[0,50,75,100,150])
        tops = [float(x) for x in re.findall(r'class="step" style="top:([-.\d]+)%',html)]
        self.assertEqual(len(tops),5)
        self.assertTrue(all(0<=x<=100 for x in tops),tops)

    def test_missing_cache_is_named_plainly(self):
        self.data["indices"][0].pop("demo",None)
        with patch.object(d,"domestic",side_effect=SystemExit("停下了：没有 000510.json 的缓存，先联网运行一次。")):
            p = self.run_demo()[0]
        self.assertEqual((p["status"],p["reason"]),("待核验","没有 000510.json 的缓存，先联网运行一次。"))

    def test_stale(self):
        for moment in [self.now.replace(hour=15),self.now.replace(day=29),self.now.replace(hour=16)]:
            with self.subTest(moment=moment):
                self.now = moment
                p = self.run_demo()[0]
                self.assertEqual(p["status"],"待核验")
                html,_ = d.render.page([p],[],moment,False)
                self.assertNotIn("20 份",html)
                self.assertNotIn("15 / 35",html)

    def test_isolation(self):
        self.data["indices"][1]["type"] = "未知"
        a,b = self.run_demo()
        self.assertEqual((a["status"],b["status"]),("买","待核验"))
        d.render.page([a,b],[],self.now,False)
        with tempfile.TemporaryDirectory() as root, patch.object(c,"DATA",root):
            items = d.collect(c.load_json(c.EXAMPLE_RULES),False,self.now,True,self.book,{})
            self.assertTrue(all(p.get("error") for p in items))
            html,_ = d.render.page(items,[],self.now,False)
            self.assertIn("缓存",html)

    def test_files(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)/"公司"/"纸业"
            folder.mkdir(parents=True)
            (folder/"现行规则.md").write_text("状态：现行。\n研究价：12元。",encoding="utf8")
            file = folder/"估值_甲.json"
            file.write_bytes(b"{")
            self.assertEqual(l.company(folder,None,self.now)["status"],"待核验")
            evil = "<script>alert(1)</script>"
            file.write_text(json.dumps(dict(name=evil,price=20,valuation_date="2026-12-25")),encoding="utf8")
            p = l.company(l.folders(root)[0],None,self.now)
            self.assertEqual(p["status"],"不动")
            p["name"] = evil
            self.data["indices"][0]["name"] = evil
            html,_ = d.render.page(self.run_demo(),[p],self.now,False)
            self.assertNotIn(evil,html)
            self.assertIn("&lt;script&gt;",html)
            file.write_bytes(b"\xff")
            self.assertTrue(l.read_book(file)[0])

    def test_page(self):
        html,heading = d.render.page(self.run_demo(),self.companies,self.now,True)
        self.assertIn("示例宽基 买 20 份",heading)
        self.assertNotIn("0 / 0",html)
        self.assertIn("15 / 35",html)
        self.assertLess(html.index("function check()"),html.index("<body>"))
        self.assertIn("default-src 'none'",html)
        self.assertNotRegex(html,r"https?://|<script src")
        self.assertLess(len(html.encode()),3_000_000)
        self.assertEqual(html.count('data-group="item0"'),4)

    def test_position(self):
        for target,held,expected in [(100,75,"待核验"),(100,85,"待核验"),(100,86,"不动"),
                                     (100,114,"不动"),(100,115,"待核验"),(0,0,"待核验")]:
            p = dict(day="20261225",weight=target,tolerance=15,stale=None,rule=dict(active=True),status="待核验")
            d.position(p,held)
            self.assertEqual(p["status"],expected)

    def test_one_broken_rule(self):
        for key,value in [("tiers",[]),("tiers",[5,5]),("daily_cap",-1),
                          ("price_index","../bad"),("multipliers",[[0,-1]])]:
            with self.subTest(key=key),patch.dict(self.data["indices"][0],{key:value}):
                first,second = self.run_demo()
                self.assertEqual(first["status"],"待核验")
                self.assertEqual(second["status"],"不动")

    def test_intraday_and_missing_close(self):
        rule = self.data["indices"][0]
        series = rule["series"]
        live = dict(closed=False,ratio=1.12,day="20261228",label="2026-12-28 10:00")
        with patch.object(d.idx,"needed"),patch.object(d.idx,"load_series",return_value=series), \
                patch.object(c,"index_live",return_value=live):
            p = d.collect(self.data,True,self.now,False,self.book,{})[0]
        self.assertTrue(p["today"])
        for t,due in p["order"]["due"].items():
            self.assertEqual(due,max(p["close"]["due"][t],p["latest"]["due"][t]))
        with patch.dict(series,{"days":series["days"][:-1]+["20261229"]}):
            self.assertEqual(self.run_demo()[0]["status"],"待核验")
        with patch.dict(series,{"days":series["days"][:-1]+["20261224"]}):
            self.assertEqual(self.run_demo()[0]["status"],"待核验")

    def test_month_and_cap(self):
        rule = self.data["indices"][0]
        rule["monthly_extra"] = dict(score=0,units=20)
        row = "|2026/12/28|示例宽基|月度|17|已下单||\n"
        p = self.run_demo(l.table(HEAD+row))[0]
        self.assertEqual(p["order"]["units"],3)
        self.assertEqual(p["order"]["short"][c.MONTHLY],3)
        p = self.run_demo(l.table(HEAD+row.replace("12/28","11/28")))[0]
        self.assertEqual(p["order"]["short"][c.MONTHLY],20)

    def test_values(self):
        p = valuation.valuation_result(valuation.load(str(TOOLS/"examples"/"company_a.json")))
        self.assertEqual([round(x["value"],2) for x in p["scenarios"]],[10.77,17.77,24.92])

    @unittest.skipUnless(shutil.which("node"),"没有 Node")
    def test_clock(self):
        js = d.render.asset("clock.js")
        harness = """
const vm=require('vm'), code=process.argv[1];
for(const [then,now,expected] of [['28T10:00','28T14:59',true],['28T10:00','28T15:00',false],
 ['28T15:00','28T23:59',true],['28T16:00','29T00:00',false],['27T10:00','28T10:00',false],
 ['29T10:00','28T10:00',false],['28T10:00','28T10:00',true],['28T14:59','28T15:01',false]]){
 for(const event of ['visibilitychange','focus','pageshow','timer']){
  const classes=new Set(), events={}, root={dataset:{generated:'2026-12-'+then},hasAttribute:()=>false,
    classList:{add:k=>classes.add(k),remove:k=>classes.delete(k),contains:k=>classes.has(k)}};
  const listen=(n,f)=>events[n]=f;
  let time=Date.parse('2026-12-'+now+'+08:00');
  class Fake extends Date{static now(){return time}}
  vm.runInNewContext(code,{Date:Fake,document:{documentElement:root,addEventListener:listen},
    window:{addEventListener:listen},clearTimeout(){},setTimeout(f,ms){if(ms>30000)throw Error();events.timer=f}});
  if(classes.has('fresh')!==expected)throw Error(now);
  if(expected){time+=86400000;events[event]();if(classes.has('fresh'))throw Error(event)}
 }
}
"""
        subprocess.run(["node","-e",harness,js],check=True)


class Snapshot(unittest.TestCase):
    def test_20261228(self):
        c._memory.clear()
        self.addCleanup(c._memory.clear)
        for code,end in [("000510","20261225"),("930955","20261225"),("930713","20261225"),
                         ("spx","20261224"),("000906","20261225"),("H20955","20261225"),
                         ("000510CNY010","20261225"),("shiller",None),("cgb10y",None)]:
            data = c.read_cache(code+".json")
            if not data or end and data["rows"][-1][0]!=end:
                self.skipTest("没有对应的本地行情快照")
        now = dt.datetime(2026,12,28,10,tzinfo=c.BEIJING)
        rules = dict(c.load_json(c.EXAMPLE_RULES),status="现行",confirmed_on="2026-12-28")
        a,b,p,s = d.collect(rules,True,now,True,l.table(HEAD+A+B),{})
        self.assertEqual([x["status"] for x in (a,b,p,s)],["买","不动","待核验","待核验"])
        self.assertEqual(a["order"]["today"][20],20)
        self.assertEqual((round(a["drop"]*100,1),round(a["latest"]["price_drop"]*100,1),
                          round(a["latest"]["pe"],2)),(25.6,26.5,14.28))
        self.assertEqual([round(x,1) for x in a["scores"]],[66.2,57.7])
        self.assertEqual(a["times"],1)
        for t,day in [(5,"20260707"),(10,"20260717"),(20,"20261021")]:
            self.assertEqual(a["tiers"][t]["hit"],day)
            self.assertTrue(a["tiers"][t]["below"])
            self.assertEqual(a["order"]["due"][t],t)
        self.assertEqual(round(a["tiers"][30]["level"]),4408)
        self.assertEqual(round(a["tiers"][30]["distance"]*100,1),5.9)
        day,value = max(a["curve"][-c.WINDOW:],key=lambda x:x[1])
        self.assertEqual((day,round(value,1)),("20261126",26.8))
        self.assertEqual([round(x,1) for x in b["scores"]],[48.3,41.3,35.7,24.8])
        self.assertEqual((round(b["drop"]*100,1),b["times"]),(1.3,0))
        self.assertEqual([round(p["walk"][k][-1],1) for k in ("full","near")],[80.2,79.7])
        self.assertEqual(p["weight"],100)
        self.assertEqual([(w,round(x)) for _,w,_,x in p["marks"]],[(150,3139),(75,5104)])
        self.assertEqual((round(s["drop"]*100,1),round(s["cape"],1),round(s["cheap"]),s["braked"]),(5,38.5,5,True))
        self.assertTrue(s["order"]["stale"])
        html,_ = d.render.page([a,b,p,s],[],now,False)
        self.assertIn("24.8",html)
        self.assertIn("中证800",html)


class Review(unittest.TestCase):
    def setUp(self):
        self.now,self.data,self.book,_ = d.demo_inputs()

    def test_uncertain_even_after_limit_or_complete(self):
        row = "|2026-10-22|中证A500|跌20%|20|已成交||\n"
        for text in (A+B+row+"更正",A+B+row+row.replace("|20|","|约10|"),
                     row.replace("10-22","12-28")+"更正"):
            p = dict(order=dict(due={5:5,10:10,20:20},cap=20,active=True,stale=None))
            from test_ledger import read
            d.settle(p,read(text))
            self.assertEqual(p["status"],"待核验")
            self.assertIsNone(p["order"]["units"])
        text = A+B+row.replace("已成交","已撤")+row.replace("20|已成交|","8|已撤|更正")+row.replace("|20|","|8|")
        d.settle(p,read(text))
        self.assertEqual(p["order"]["units"],12)
        self.assertIn("已撤的更正",p["book"]["warnings"][0][1])
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            (folder/"现行规则.md").write_text("状态：现行。\n研究价：1,260 元。",encoding="utf8")
            self.assertEqual(l.company(folder,1300,self.now)["target"],1260)

    def test_unreadable_rules(self):
        with tempfile.TemporaryDirectory() as root,patch.object(c,"MINE",root),patch.object(sys,"argv",["dashboard","--offline"]):
            folder = Path(root)
            (folder/"现行规则.md").write_bytes("状态：现行。".encode("gbk"))
            self.assertEqual(l.company(folder,10,self.now)["reason"],"现行规则.md 读不了")
            for content in [b'{"a":1 "b":2}',b'\xff',b'[]',b'{"indices":null}']:
                (folder/"指数规则.json").write_bytes(content)
                with patch.object(c,"setup_output"),patch("builtins.print"):
                    d.main()
                html = (folder/"看板.html").read_text(encoding="utf8")
                self.assertIn("指数规则（文件读不了）",html)
                self.assertNotIn(root,html)

    def test_no_misleading_total(self):
        book = ("",self.book[1]+l.table(HEAD+"更正\n|格|\n"+A.replace("中证Ａ５００","A500"))[1])
        a,b = d.collect(self.data,True,self.now,True,book,{},True)
        self.assertEqual((a["status"],b["status"]),("待核验","不动"))
        html,_ = d.render.page([a,b],[],self.now,False)
        for x in ("先不算总数","补齐竖线","照上面的办法记进表格","把这一行的状态改成","— / 5"):
            self.assertIn(x,html)
        self.assertNotIn("共 15 份",html)

    def test_short_errors(self):
        items = [dict(name="甲",status="待核验",check="英文错误",error=True),
                 dict(name="乙",status="待核验",check="过了15点",stale="旧")]
        self.assertEqual(d.render.headline(items),"今天先不下单。还要查清：甲（读数取不到）、乙（最近的收盘没取到）。")
        self.assertNotIn("Users",d.safe_message(ValueError(r"C:\Users\name\a.json")))

    def test_only_demo(self):
        a,b = d.collect(self.data,False,self.now,True,("缺文件",[]),{},True)
        html,_ = d.render.page([a,b],[],self.now,False)
        self.assertIn("仅演示",html)
        self.assertEqual(d.render.state(a,5),"仅演示")
        self.assertNotIn("待核验",d.render.ring(a))
