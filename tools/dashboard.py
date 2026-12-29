"""生成一份可离线打开的看板。每只指数独立取数，账本用同一份快照。"""
import argparse
from collections import Counter
import datetime as dt
import math
from pathlib import Path
import random
import re

import common as c
import index_reading as idx
import spx_reading as sp
import ledger
from page import render, company


def demo_inputs():
    # 不读读者目录、行情缓存或机器时钟。两只虚构指数仍交给正式脚本分档。
    now = dt.datetime(2026, 12, 28, 10, tzinfo=c.BEIJING)
    rng = random.Random(628)
    rules = []
    days = [(now.date()-dt.timedelta(days=i)) for i in range(1800, 0, -1)]
    days = [d.strftime("%Y%m%d") for d in days if d.weekday() < 5]
    for k, name in enumerate(("示例宽基", "示例红利")):
        prices = [6270*(1-.045*abs(math.sin((j-len(days)+210)/39)) + rng.uniform(-.008, .008))
                  for j in range(len(days))]
        for j in range(210):
            prices[j-210] = 6300*(1-(.26 if not k else .014)*j/209
                                   - .019*abs(math.sin(j/12)) + rng.uniform(-.005, .005))
        pe = [15+2.4*math.sin(j/76)+.65*math.sin(j/13)+rng.uniform(-.19,.19)
              for j in range(len(days))]
        pe[-1] = 14.5 if not k else 17.1
        series = dict(days=days, total=prices, price=prices, pe=pe, div=None,
                      bond=lambda d: 2, bond_day=days[-1], fetched=False)
        rules.append(dict(name=name, price_index=f"demo{k}", type="drawdown",
                          valuation_start=days[0], rulers=["pe", "earnings_gap"],
                          tiers=[5, 10, 20, 30, 40], units_per_point=1, daily_cap=20,
                          multipliers=[[75, 3], [50, 1]], series=series))
    book = ledger.table("""## 指数基金
|下单日期|指数|档位|份数|状态|
|---|---|---|---|---|
|2026-09-10|示例宽基|跌5%|5份|已成交|
|2026-10-08|示例宽基|跌10%|10份|已成交|""")
    companies = company.examples()
    return now, dict(indices=rules, status="现行", confirmed_on="2026-12-28"), book, companies


def domestic(rule, now, offline, notes, demo):
    if demo:
        s = rule["series"]
    else:
        idx.needed([rule], offline)
        s = idx.load_series(rule, offline, notes)
    last = s["days"][-1]
    if last > now.strftime("%Y%m%d"):
        raise ValueError("行情日期晚于今天")
    wait = c.may_be_open(last, now)
    live = c.index_live(rule["price_index"], last, s["price"][-1], now) if wait and not offline else None
    stale = None if live else idx.why_stale(s, now)
    if wait and not live and not stale:
        notes.append("只有上次收盘，今天如果开市，15:00 前先核对盘中点位。")
    notes.append(f"{c.show_day(last)} 收盘 · 国债到 {c.show_day(s['bond_day'])}")
    if live:
        notes.append(live["label"] + (" 收盘，按涨跌推算" if live["closed"] else " 盘中，各档取收盘和盘中较大的份数"))
    if rule["type"] == "position":
        return idx.position_result(rule, s, live, stale)
    val = s
    if not idx.own_history(rule):
        vr = dict(rule, price_index=rule["valuation_index"], price_from=rule["valuation_start"], history_only=True)
        vr.pop("total_return_index", None)
        val = idx.load_series(vr, offline, notes)
    p = idx.drawdown_result(rule, s, live, val, stale=stale)
    days, totals = s["days"], s["total"]
    if live:
        days = days+[live["day"]]
        totals = totals+[totals[-1]*live["ratio"]]
    last = p["latest"]
    p.update(date=last["day"], drop=last["view"]["drop"], scores=last["scores"], times=last["times"],
             live=live["label"] if p["today"] else "", curve=curve(days, totals, c.WINDOW), window=c.WINDOW)
    return p


def curve(days, values, window):
    if any(not math.isfinite(x) or x <= 0 for x in values):
        raise ValueError("指数点位异常")
    if any(not isinstance(d,str) or len(d) != 8 or not d.isdigit() for d in days):
        raise ValueError("行情日期格式异常")
    return [(days[i], -100*dd) for i, dd in c.daily_drops(values, window)]


def overseas(rule, now, offline, notes):
    start = (now.date()-dt.timedelta(days=1700)).replace(month=1, day=1).strftime("%Y%m%d")
    rows, why = c.history("spx.json", sp.spx_daily, start, offline, sp.closed_only)
    months, info = c.history("shiller.json", sp.cape_table, "18710101", offline)
    notes.extend(x for x in (why, info) if x)
    if len(rows) < sp.WINDOW:
        raise ValueError("标普日线不到一年")
    utc = now.replace(tzinfo=c.BEIJING).astimezone(dt.timezone.utc)
    if rows[-1][0] > utc.strftime("%Y%m%d"):
        raise ValueError("行情日期晚于今天")
    p = sp.spx_result(rows, months, rule, rule["active"], today=now.strftime("%Y%m%d"),
                      fetched=not (offline or why), last_close=c.last_weekday(utc, "2115"))
    for v in p["tiers"].values():
        v["hit"] = v["trig"]
    p.update(date=p["day"], scores=[p["cheap"]], times=int(not p["braked"]), window=sp.WINDOW,
             curve=curve([d for d, _ in rows], [round(x*100) for _, x in rows], sp.WINDOW))
    return p


def position(p, held):
    p["date"] = p["day"]
    if not p["rule"]["active"] or p["stale"]:
        return
    target = p["weight"]
    if held is None:
        p["reason"] = f"按规则该持有满仓金额的 {target:g}%，对一下你现在拿着几成"
    else:
        delta = c.quantity(held) - c.quantity(target)
        if target and abs(delta) < c.quantity(p["tolerance"]):
            p["status"] = "不动"
        diff = ("多了" if delta > 0 else "少了")+f" {c.unit_text(abs(delta))} 个百分点" if delta else "和目标相同"
        p["reason"] = f"现有 {held:g}%，{diff}，核对上次换档"


def settle(p, book):
    o = p["order"]
    bad = bool(book["missing"] or book["errors"])
    bought, used = (None, 0) if bad else (book["bought"], book["used"])
    order = c.order_result(o["due"], bought, used, o["cap"], o["active"], o["stale"])
    p.update(order=order, book=book, bad=bad, status=order["status"], reason=order["reason"])


def safe_message(exc):
    text = str(exc).removeprefix("停下了：")
    if re.search(r"[A-Za-z]:[\\/]|[/\\]{2}|/\w+/", text):
        return "请检查本地文件和数据来源。"
    return text


def number(value):
    # JSON 的 true 在 Python 里也能参加算术，不能把它当作 1 份。
    return type(value) in (int, float) and math.isfinite(value)


def validate(rule, us):
    # 在读取缓存以前逐项检查，避免把规则文件里的路径当作指数代码。
    if not us:
        idx.check_rule(rule)
        for key in ("price_index", "valuation_index", "total_return_index"):
            if key in rule and not re.fullmatch(r"[a-zA-Z0-9_-]+", rule[key]):
                raise ValueError(f"{key} 不是指数代码")
        if not isinstance(rule["name"], str) or not ledger.short_name(rule["name"]):
            raise ValueError("缺指数名")
        if not isinstance(rule["rulers"], list) or not rule["rulers"]:
            raise ValueError("请填写估值尺子列表")
        if rule.get("type") == "position":
            for key in ("bounds", "weights"):
                if not isinstance(rule[key], list) or not all(map(number, rule[key])):
                    raise ValueError("请核对仓位分界和各档仓位")
            return
        extra = rule.get("monthly_extra")        # 留空和不写一样
        if extra and (not isinstance(extra, dict) or not all(number(extra.get(k)) for k in ("score", "units"))):
            raise ValueError("请核对每月另买的分界和份数")
    tiers = rule["tiers"]
    if (not isinstance(tiers, list) or not tiers or not all(number(t) and 0 < t < 100 for t in tiers)
            or len(set(tiers)) != len(tiers)):
        raise ValueError("请核对档位")
    for key in ("units_per_point", "daily_cap"):
        value = rule.get(key, 1 if key == "daily_cap" else None)
        if not number(value) or value <= 0:
            raise ValueError("请核对每档份数和每天上限")
    if us and not (number(rule["brake"]) and 0 <= rule["brake"] <= 100 and number(rule["review_cape"])):
        raise ValueError("请核对刹车线")
    levels = rule["quarterly" if us else "multipliers"]
    if (not isinstance(levels, list) or not levels
            or not all(number(score) and 0 <= score <= 100 and number(multiple) and multiple >= 0
                       for score, multiple in levels)
            or len({score for score, _ in levels}) != len(levels)):
        raise ValueError("请核对分界和倍数")
    rule["tiers"] = sorted(tiers)


def collect(data, own, now, offline, book, holdings, demo=False):
    items, specs = [], []
    entries = []
    for raw in data["indices"]:
        r = raw.copy() if isinstance(raw, dict) else {}
        entries.append((r, ledger.short_name(str(r.get("name", "未命名指数"))), False))
    if "sp500" in data:
        raw = data["sp500"]
        entries.append((raw.copy() if isinstance(raw, dict) else {}, "标普500", True))
    counts = Counter(ledger.clean(name) for _, name, _ in entries)
    for r, name, us in entries:
        r["active"] = own and c.confirmed(r, data, now.date())
        notes = []
        kind = "sp" if us else r.get("type", "drawdown")
        item = dict(name=name, kind=kind, notes=notes, rule=r, date="")
        items.append(item)
        if kind != "position":
            specs.append(dict(name=name, code="" if us else str(r.get("price_index", "")),
                              since={}, monthly=bool(r.get("monthly_extra"))))
        try:
            validate(r, us)
            if counts[ledger.clean(name)] > 1:
                raise ValueError("指数名重复，请核对规则")
        except (Exception, SystemExit) as exc:
            item.update(error=True, invalid_rule=True, status="待核验",
                        reason="指数规则格式有误，请核对字段和数值。"+safe_message(exc))
            continue
        try:
            item.update(overseas(r, now, offline, notes) if us else domestic(r, now, offline, notes, demo))
            if kind == "position":
                position(item, holdings.get(name))
            else:
                specs[-1]["since"] = {t: v["since"] for t, v in item["tiers"].items()}
        except (Exception, SystemExit) as exc:
            lead = "" if isinstance(exc, SystemExit) else "规则或缓存里有读不懂的内容。"
            item.update(error=True, status="待核验" if r["active"] else "规则未覆盖", reason=lead+safe_message(exc))
    books = ledger.count(book, specs, now.strftime("%Y%m%d"))
    for item in items:
        if "order" in item and not item.get("error"):
            settle(item, books[item["name"]])
    return items


def arguments(values, names):
    result = {}
    for pair in values:
        key, _, value = pair.rpartition("=")
        if key not in names:
            c.stop("名称对不上，可用名称："+"、".join(names))
        if key in result:
            c.stop("名称重复："+key)
        result[key] = value
    return result


def main():
    c.setup_output()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="只读本地缓存")
    parser.add_argument("--demo", action="store_true", help="固定时间的虚构演示")
    parser.add_argument("--price", action="append", default=[], help="公司名=今天的现价")
    parser.add_argument("--holding", action="append", default=[], help="行业指数名=已持有百分比")
    args = parser.parse_args()
    root = Path(c.MINE)
    c._memory.clear()
    if args.demo:
        if args.price or args.holding:
            parser.error("虚构演示不接受真实价格或仓位")
        now, data, book, companies = demo_inputs()
        own, holdings = True, {}
    else:
        now = c.beijing_now()
        try:
            data, own = c.rule_file()
            if not isinstance(data, dict) or not isinstance(data.get("indices"), list):
                raise ValueError("缺少 indices 列表")
        except (SystemExit, ValueError) as exc:
            data, own = dict(indices=[dict(name="指数规则")]), False
            data["error"] = "我的/指数规则.json 读不了，请核对 UTF-8 编码和文件格式。"
        folders = ledger.folders(root)
        prices = arguments(args.price, [p.name for p in folders])
        prices = {k: c.above_zero(v) for k, v in prices.items()}
        companies = [ledger.company(p, prices.get(p.name), now) for p in folders]
        for item, folder in zip(companies, folders):
            item["drafts"] = company.drafts(folder, prices.get(folder.name))
        names = [ledger.short_name(str(r.get("name", ""))) for r in data["indices"]
                 if isinstance(r, dict) and r.get("type") == "position"]
        holdings = {k: c.zero_or_more(v) for k, v in arguments(args.holding, names).items()}
        for name, value in holdings.items():
            if 0 < value < 1:
                c.stop(f"{name} 写的是 {value:g}，是不是想写 {100*value:g}？仓位请写百分数。")
        book = ledger.read_book(root/"交易记录.md")
        if not args.offline:
            print("正在取行情。第一次要取十几年的历史，可能要等几分钟，不是卡住了。",flush=True)
    items = collect(data, own, now, args.offline or args.demo, book, holdings, args.demo)
    if not args.demo and data.get("error") and items and items[0].get("error"):
        items[0].update(status="待核验", reason=data["error"], broken_file=True)
    html, sentence = render.page(items, companies, now, args.demo)
    root.mkdir(exist_ok=True)
    path = root/("看板_演示.html" if args.demo else "看板.html")
    path.write_bytes(html.encode("utf8"))
    print(path)
    print(sentence)


if __name__ == "__main__":
    try:
        main()
    except argparse.ArgumentTypeError as exc:
        c.stop(str(exc))
