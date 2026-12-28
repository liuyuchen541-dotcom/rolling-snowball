# -*- coding: utf-8 -*-
"""按几种情景给一家公司估值，输出 markdown。做法见 方法论/03_个股研究与估值.md。

用法（在仓库根目录运行）：
  python tools/valuation.py tools/examples/company_a.json
  python tools/valuation.py 我的/公司/公司名/估值_甲.json --prices 20 25 30     看这几个买价的长期年回报
  python tools/valuation.py 我的/公司/公司名/估值_甲.json --years               加印逐年的收入、利润和现金

输入文件怎么写，见 tools/README.md 和 tools/examples/ 里的三个例子。所有比例都写百分数：10 就是 10%。

普通公司：明确预测若干年的归股东自由现金，接一段增速慢慢降下来的过渡期，再接永续期，加上净金融资产，除以股本。
银行：按每股净资产、净资产回报率和分红率，折算未来分红，加上期末净资产的价值。
归股东的现金已经扣过利息，所以净金融资产里不要再减有息负债，见 tools/README.md。
"""
import argparse
import copy
import json
import math
import os

from common import above_zero, setup_output, split_list, stop, whole_percent

GENERAL = ("revenue_growth", "net_margin", "cash_conversion", "fade_years", "fade_return", "terminal_growth", "terminal_return")
BANK = ("roe", "payout", "terminal_growth", "terminal_roe")


# ---------------------------------------------------------------- 读输入

def load(path):
    try:
        with open(path, encoding="utf-8-sig") as fh:
            case = json.load(fh)
    except OSError as exc:
        stop(f"打不开 {path}（{exc}）。")
    except ValueError as exc:
        stop(f"{path} 不是正确的 JSON：{exc}。")
    return check(case, os.path.basename(path))


def check(case, where="输入"):
    def need(obj, keys, place):
        for k in keys:
            if k not in obj:
                stop(f"{where} 的{place}缺 {k}。")

    def limit(obj, key, place, low, high=math.inf, can_be_low=False):
        """每个数都要是正常的数字，而且在说得通的范围里。逐年的列表一个一个查。"""
        for v in obj[key] if isinstance(obj[key], list) else [obj[key]]:
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                stop(f"{where} 的{place}：{key} 里的 {v!r} 不是数字。")
            if v > high or v < low or (v == low and not can_be_low):
                stop(f"{where} 的{place}：{key} 写的是 {v:g}，要" + (f"在 {low:g} 到 {high:g} 之间。" if high < math.inf else
                     f"不小于 {low:g}。" if can_be_low else f"大于 {low:g}。"))
    case.setdefault("model", "general")
    case.setdefault("first_cash_in_years", 1.0)
    need(case, ("company", "price", "required_return", "scenarios"), "最外层")
    if case["model"] == "general":
        need(case, ("shares", "net_financial_assets", "last_year"), "最外层")
        need(case["last_year"], ("revenue",), " last_year ")
        case.setdefault("first_year_share", 100.0)
        limit(case, "shares", "最外层", 0)
        limit(case, "net_financial_assets", "最外层", -math.inf)
        limit(case, "first_year_share", "最外层", 0, 100, True)
        limit(case["last_year"], "revenue", " last_year ", 0)
        keys, path_keys = GENERAL, ("revenue_growth", "net_margin", "cash_conversion")
    elif case["model"] == "bank":
        need(case, ("bvps",), "最外层")
        limit(case, "bvps", "最外层", 0)
        keys, path_keys = BANK, ("roe", "payout")
    else:
        stop(f"{where} 的 model 只能写 general（普通公司）或 bank（银行）。")
    for key in ("price", "required_return"):
        limit(case, key, "最外层", 0)
    whole_percent(case["required_return"], f"{where} 的 required_return ")
    limit(case, "first_cash_in_years", "最外层", 0, can_be_low=True)
    if not case["scenarios"]:
        stop(f"{where} 一个情景都没有。")
    years = None
    for sc in case["scenarios"]:
        place = f"情景“{sc.get('name', '没写名字')}”"
        need(sc, ("name", "probability") + keys, place)
        limit(sc, "probability", place, 0, 100, True)
        for k in keys:   # 利润率、回报率可以是负的；增速最多减到零；新增投入的回报率是除数，要大于 0
            limit(sc, k, place, *{"revenue_growth": (-100,), "payout": (0, 100, True), "fade_years": (0, 60, True),
                                  "fade_return": (0,), "terminal_return": (0,), "terminal_growth": (-100, 20)}.get(k, (-math.inf,)))
        if case["model"] == "general" and int(sc["fade_years"]) != sc["fade_years"]:
            stop(f"{where} 的{place}：fade_years 要写整数。")
        for k in path_keys:
            if isinstance(sc[k], list):
                if years is None:
                    years = len(sc[k])
                elif len(sc[k]) != years:
                    stop(f"{where} 的{place}：{k} 有 {len(sc[k])} 年，别处是 {years} 年，要一样长。")
    if not years:
        stop(f"{where}：{path_keys[0]} 至少在一个情景里要写成逐年的列表，不然不知道预测几年。")
    case["years"] = years
    total = sum(sc["probability"] for sc in case["scenarios"])
    if abs(total - 100) > 0.01:
        stop(f"{where} 的概率合计是 {total:g}%，要正好 100%。")
    return case


def at(value, i):
    """逐年列表取第 i 年；只写一个数的，每年都用它。"""
    return value[i] if isinstance(value, list) else value


# ---------------------------------------------------------------- 算价值

def path(case, sc):
    """明确预测期逐年的收入、归母净利润、归股东的自由现金。"""
    out, revenue = [], case["last_year"]["revenue"]
    for i in range(case["years"]):
        revenue *= 1 + at(sc["revenue_growth"], i) / 100
        profit = revenue * at(sc["net_margin"], i) / 100
        out.append((revenue, profit, profit * at(sc["cash_conversion"], i) / 100))
    return out


def fade_path(case, sc, profit):
    """过渡期逐年的增速、利润和现金。增速从预测期最后一年匀速降到永续增速；增长要留下 增速 ÷ 新增回报 的利润去投入。
    利润在缩的年份不留，也不当成能收回本钱：生意变差时，厂房和存货多半卖不回原价。"""
    last_growth = at(sc["revenue_growth"], case["years"] - 1)
    out = []
    for k in range(1, int(sc["fade_years"]) + 1):
        g = last_growth + (sc["terminal_growth"] - last_growth) * k / sc["fade_years"]
        profit *= 1 + g / 100
        out.append((g, profit, profit * (1 - max(g, 0) / sc["fade_return"])))
    return out


def bank_years(case, sc):
    """折现和逐年表共用同一条净资产、盈利和分红路径。"""
    book = case["bvps"]
    for i in range(case["years"]):
        roe = at(sc["roe"], i)
        eps = book * roe / 100
        dps = eps * at(sc["payout"], i) / 100
        yield i + 1, book, roe, eps, dps
        book += eps - dps


def parts(case, sc, rate):
    """每股价值拆成四块：预测期、过渡期、永续期、净金融资产。rate 是百分数。"""
    r = rate / 100
    g = sc["terminal_growth"] / 100
    if r <= g:
        return None
    t = case["first_cash_in_years"]
    if case["model"] == "bank":
        pv = 0.0
        for year, book, _, eps, dps in bank_years(case, sc):
            pv += dps / (1 + r) ** (t + (year - 1))
        book += eps - dps
        end = book * (sc["terminal_roe"] / 100 - g) / (r - g) / (1 + r) ** (t + case["years"] - 1)
        return dict(explicit=pv, fade=0.0, terminal=end, assets=0.0)
    years = path(case, sc)
    pv1 = sum(cash * (case["first_year_share"] / 100 if i == 0 else 1) / (1 + r) ** (t + i)
              for i, (_, _, cash) in enumerate(years))
    t += case["years"] - 1
    profit, pv2 = years[-1][1], 0.0
    for _, profit, cash in fade_path(case, sc, profit):
        t += 1
        pv2 += cash / (1 + r) ** t
    pv3 = profit * (1 + g) * (1 - max(sc["terminal_growth"], 0) / sc["terminal_return"]) / (r - g) / (1 + r) ** t
    n = case["shares"]
    return dict(explicit=pv1 / n, fade=pv2 / n, terminal=pv3 / n, assets=case["net_financial_assets"] / n)


def value(case, sc, rate):
    p = parts(case, sc, rate)
    return None if p is None else sum(p.values())


def expected(case, rate):
    """各情景按概率加权的每股价值。"""
    total = 0.0
    for sc in case["scenarios"]:
        v = value(case, sc, rate)
        if v is None:
            return None
        total += v * sc["probability"] / 100
    return total


def implied_return(case, price, scenarios=None):
    """按 price 买，长期年回报是多少：找让加权价值等于 price 的折现率。找不到返回 None。
    中间有几年现金是负的，可能不止一个解，这里只给其中一个，要自己看逐年的数。"""
    one = dict(case, scenarios=scenarios) if scenarios else case
    if scenarios:
        one["scenarios"] = [dict(s, probability=100 / len(scenarios)) for s in scenarios]
    lo = max(s["terminal_growth"] for s in one["scenarios"]) + 0.05
    hi = 60.0
    if expected(one, lo) < price or expected(one, hi) > price:
        return None
    for _ in range(80):
        mid = (lo + hi) / 2
        if expected(one, mid) > price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


# ---------------------------------------------------------------- 每个假设值多少钱

def shifted(case, key, delta, scale=False):
    """所有情景的某个假设一起挪动；逐年的列表每年都挪。"""
    new = copy.deepcopy(case)
    for sc in new["scenarios"]:
        move = (lambda v: v * (1 + delta / 100)) if scale else (lambda v: v + delta)
        sc[key] = [move(v) for v in sc[key]] if isinstance(sc[key], list) else move(sc[key])
    return new


def moved_probability(case, rate, points, to_best):
    """把几个百分点的概率从最差的情景挪到最好的（或者反过来）。不够挪就有多少挪多少。"""
    new = copy.deepcopy(case)
    order = sorted(new["scenarios"], key=lambda s: value(new, s, rate))
    src, dst = (order[0], order[-1]) if to_best else (order[-1], order[0])
    step = min(points, src["probability"])
    src["probability"] -= step
    dst["probability"] += step
    return new


def sensitivity(case, rate):
    """[(名字, 往差挪的说明, 价值, 往好挪的说明, 价值)]。每行只动一项。"""
    if case["model"] == "bank":
        moves = [("净资产回报率", "roe", 1, "个百分点"), ("分红率", "payout", 5, "个百分点"),
                 ("永续增速", "terminal_growth", 0.5, "个百分点"), ("永续净资产回报率", "terminal_roe", 1, "个百分点")]
    else:
        moves = [("每年收入增速", "revenue_growth", 1, "个百分点"), ("净利率", "net_margin", 1, "个百分点"),
                 ("现金转化率", "cash_conversion", 10, "个百分点"), ("过渡期长度", "fade_years", 5, "年"),
                 ("过渡期新增回报", "fade_return", 3, "个百分点"), ("永续增速", "terminal_growth", 0.5, "个百分点"),
                 ("永续新增回报", "terminal_return", 3, "个百分点")]
    rows = []
    for label, key, d, unit in moves:
        low, high = shifted(case, key, -d), shifted(case, key, d)
        if key == "fade_years":
            for sc in low["scenarios"]:
                sc[key] = max(1, sc[key])
        rows.append((label, f"−{d:g} {unit}", expected(low, rate), f"+{d:g} {unit}", expected(high, rate)))
    if case["model"] == "general" and case["net_financial_assets"]:
        rows.append(("净金融资产", "−10%", expected(dict(case, net_financial_assets=case["net_financial_assets"] * 0.9), rate),
                     "+10%", expected(dict(case, net_financial_assets=case["net_financial_assets"] * 1.1), rate)))
    rows.append(("情景概率", "10 个点挪到最差", expected(moved_probability(case, rate, 10, False), rate),
                 "10 个点挪到最好", expected(moved_probability(case, rate, 10, True), rate)))
    rows.append(("要求回报", "+1 个百分点", expected(case, rate + 1), "−1 个百分点", expected(case, rate - 1)))
    return rows


# ---------------------------------------------------------------- 自查

def warnings_for(case, rate):
    """常见的错，逐条提醒。提醒不等于错，但每一条都要说得出理由。"""
    out = []
    values = {s["name"]: value(case, s, rate) for s in case["scenarios"]}
    worst = min(values, key=values.get)
    for sc in case["scenarios"]:
        name = f"“{sc['name']}”"
        p = parts(case, sc, rate)
        total = sum(p.values())
        if sc["terminal_growth"] > 3.5:
            out.append(f"{name}永续增速 {sc['terminal_growth']:g}%，比长期名义经济增速还高，永远长下去不合理。")
        if total > 0 and p["terminal"] / total > 0.6:
            out.append(f"{name}有 {p['terminal'] / total:.0%} 的价值来自永续期，等于在赌很远的事。")
        if case["model"] == "bank":
            last = case.get("last_year", {}).get("roe")
            if last and abs(at(sc["roe"], 0) - last) > 1.5:
                out.append(f"{name}第一年净资产回报率 {at(sc['roe'], 0):g}%，最近实际 {last:g}%，开头接不上，要说得出原因。")
            if abs(sc["terminal_roe"] - at(sc["roe"], case["years"] - 1)) > 2:
                out.append(f"{name}永续净资产回报率 {sc['terminal_roe']:g}%，和预测最后一年的 {at(sc['roe'], case['years'] - 1):g}% 差得多。")
            if "asset_growth" in sc:
                book = 1.0
                assets = 1.0
                for i in range(case["years"]):
                    book *= 1 + at(sc["roe"], i) / 100 * (1 - at(sc["payout"], i) / 100)
                    assets *= 1 + at(sc["asset_growth"], i) / 100
                if assets / book > 1.15:
                    out.append(f"{name}资产 {case['years']} 年长到 {assets:.2f} 倍，净资产只有 {book:.2f} 倍，资本会越来越薄："
                               "要么增速降下来，要么少分红。")
            continue
        years = path(case, sc)
        profits, cash = [x[1] for x in years], [x[2] for x in years]
        base = case["last_year"]
        if any(at(sc["revenue_growth"], i) < 0 and c > p > 0 for i, (_, p, c) in enumerate(years)):
            out.append(f"{name}有的年份收入在缩，现金却比利润多，等于假设能把存货和应收收回来：收得回多少、能收几年，要有依据。")
        if any(p <= 0 for p in profits):
            out.append(f"{name}有的年份在亏损：亏的钱从哪来、要不要增发或借钱，单独写清楚，这个模型不管这些。")
        if base.get("net_income"):
            margin = 100 * base["net_income"] / base["revenue"]
            if abs(at(sc["net_margin"], 0) - margin) > 2:
                out.append(f"{name}第一年净利率 {at(sc['net_margin'], 0):g}%，最近实际 {margin:.1f}%，开头接不上，要说得出原因。")
            if base.get("owner_cash") is not None:
                conv = 100 * base["owner_cash"] / base["net_income"]
                if abs(at(sc["cash_conversion"], 0) - conv) > 20:
                    out.append(f"{name}第一年现金转化率 {at(sc['cash_conversion'], 0):g}%，最近实际 {conv:.0f}%，差得多，要说得出原因。")
            kept, gained = sum(profits) - sum(cash), profits[-1] - base["net_income"]
            if gained > 0 and kept <= 0:
                out.append(f"{name}{case['years']} 年里利润在长，却一分钱都没留下来投入：增长不要钱吗？")
            elif gained > 0 and gained / kept > 0.4:
                out.append(f"{name}{case['years']} 年里每留下 1 元，利润就多 {gained / kept:.2f} 元，新增投入的回报是不是太高了？")
        fade = fade_path(case, sc, profits[-1])
        if fade:
            before, after = at(sc["cash_conversion"], case["years"] - 1), 100 * fade[0][2] / fade[0][1]
            if abs(before - after) > 15:
                out.append(f"{name}预测最后一年现金转化率 {before:g}%，过渡期第一年跳到 {after:.0f}%，接缝处要对齐。")
        if sc["terminal_return"] > 30:
            out.append(f"{name}永续期新增投入的回报 {sc['terminal_return']:g}%，没有公司能永远这么高。")
        if sc["terminal_return"] < sc["terminal_growth"]:
            out.append(f"{name}永续期新增回报比增速还低，永续期的现金会变成负数。")
    if case["model"] == "general" and len(case["scenarios"]) > 1:
        final = {s["name"]: at(s["net_margin"], case["years"] - 1) for s in case["scenarios"]}
        if final[worst] >= max(final.values()) and len(set(final.values())) > 1:
            out.append(f"最差的情景“{worst}”，净利率反而最高，检查一下。")
    center = expected(case, rate)
    if center > 0 and not 0.1 <= center / case["price"] <= 10:
        out.append(f"算出来每股 {center:,.4g}，现价 {case['price']:g}，差了十倍以上：先查单位。金额和股本要用同一个单位（金额用亿元，股本就用亿股），"
                   "现价和财报也要是同一种货币。")
    if len(case["scenarios"]) == 1:
        out.append("只有一个情景：看不出错了会亏多少，至少再写一个坏的。")
    elif values[worst] > case["price"]:
        out.append(f"最差的情景“{worst}”也比现价高：不是捡到宝，就是坏情景写得太轻。先当成后一种去查。")
    return out


# ---------------------------------------------------------------- 输出

def money(x):
    return "算不出" if x is None else f"{x:,.2f}" if abs(x) < 100 else f"{x:,.1f}"


def percent(x):
    return "算不出" if x is None else f"{x:.1f}%"


def year_rows(case, sc):
    """逐年表保留原始数字，过渡期没有收入一列。"""
    rows = []
    if case["model"] == "bank":
        return list(bank_years(case, sc))
    years = path(case, sc)
    for i, (rev, ni, cash) in enumerate(years):
        rows.append((i + 1, at(sc["revenue_growth"], i), rev, ni, cash, cash / ni))
    for k, (g, ni, cash) in enumerate(fade_path(case, sc, years[-1][1]), case["years"] + 1):
        rows.append((k, g, None, ni, cash, cash / ni))
    return rows


def valuation_result(case, rates=None, prices=None, show_years=False):
    rate, price = case["required_return"], case["price"]
    center = expected(case, rate)
    if center is None:
        stop("要求回报要比每个情景的永续增速高。")
    if rates is None:
        rates = [rate - 2, rate - 1, rate, rate + 1, rate + 2]
    if prices is None:
        prices = [price, round(center, 1), round(center * 0.9, 1), round(center * 0.8, 1)] if center else []
    now = implied_return(case, price)
    scenarios = []
    for sc in case["scenarios"]:
        p = parts(case, sc, rate)
        scenarios.append(dict(scenario=sc, parts=p, value=sum(p.values()), annual=implied_return(case, price, [sc]),
                              years=year_rows(case, sc) if show_years else None))
    worst = min(scenarios, key=lambda row: row["value"])
    best = max(row["value"] for row in scenarios)
    by_rate = []
    for r in rates:
        if r == rate:
            by_rate.append((r, [row["value"] for row in scenarios], center))
        else:
            by_rate.append((r, [value(case, sc, r) for sc in case["scenarios"]], expected(case, r)))
    by_price = []
    for p in sorted(set(prices), reverse=True):
        annual = now if p == price else implied_return(case, p)
        low = worst["annual"] if p == price else implied_return(case, p, [worst["scenario"]])
        by_price.append((p, p / center, annual, low))
    rows = sensitivity(case, rate)
    changes = []
    for label, low, a, high, b in sorted(rows, key=lambda x: -abs((x[4] or center) - (x[2] or center))):
        changes.append((label, low, a, None if a is None else a - center, high, b, None if b is None else b - center))
    return dict(case=case, center=center, annual=now, worst=worst["value"], best=best, scenarios=scenarios,
                rates=by_rate, prices=by_price, sensitivity=changes, warnings=warnings_for(case, rate), show_years=show_years)


def report(case, rates, prices, show_years):
    print_valuation(valuation_result(case, rates, prices, show_years))


def print_valuation(result):
    case = result["case"]
    center, now = result["center"], result["annual"]
    worst, best = result["worst"], result["best"]
    rate, price, unit = case["required_return"], case["price"], case.get("currency", "元")
    print(f"# {case['company']}：估值结果")
    print()
    print(f"- 估值日 {case.get('valuation_date', '没写')}，现价 {money(price)} {unit}，要求回报 {rate:g}%。")
    print(f"- 按概率加权，每股约值 **{money(center)} {unit}**；现价买入，长期年回报约 **{percent(now)}**。")
    print(f"- 各情景在 {money(worst)}—{money(best)} {unit}之间。区间才是重点，不要只记中间那个数。")
    print()
    print("## 各情景")
    print()
    if case["model"] == "bank":
        print("| 情景 | 概率 | 每股价值 | 其中未来分红的现值 | 期末净资产价值的现值 | 按现价买的年回报 | 说明 |")
        print("| --- | ---: | ---: | ---: | ---: | ---: | --- |")
        for row in result["scenarios"]:
            sc, p = row["scenario"], row["parts"]
            print(f"| {sc['name']} | {sc['probability']:g}% | {money(row['value'])} | {money(p['explicit'])} | {money(p['terminal'])} | "
                  f"{percent(row['annual'])} | {sc.get('story', '')} |")
    else:
        print(f"| 情景 | 概率 | 每股价值 | 前 {case['years']} 年 | 过渡期 | 永续期 | 净金融资产 | 按现价买的年回报 | 说明 |")
        print("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
        for row in result["scenarios"]:
            sc, p = row["scenario"], row["parts"]
            print(f"| {sc['name']} | {sc['probability']:g}% | {money(row['value'])} | {money(p['explicit'])} | {money(p['fade'])} | "
                  f"{money(p['terminal'])} | {money(p['assets'])} | {percent(row['annual'])} | {sc.get('story', '')} |")
    print()
    print("## 换一个要求回报，值多少")
    print()
    print("| 要求回报 | " + " | ".join(s["name"] for s in case["scenarios"]) + " | 加权 |")
    print("| ---: |" + " ---: |" * (len(case["scenarios"]) + 1))
    for r, values, average in result["rates"]:
        cells = [money(v) for v in values] + [money(average)]
        print(f"| {r:g}% | " + " | ".join(cells) + " |")
    print()
    print("## 按这个价买，长期年回报")
    print()
    print("| 买价 | 相当于加权价值的 | 加权年回报 | 最差情景的年回报 |")
    print("| ---: | ---: | ---: | ---: |")
    for p, ratio, annual, low in result["prices"]:
        print(f"| {money(p)} | {ratio:.0%} | {percent(annual)} | {percent(low)} |")
    print()
    print("长期年回报按“一直拿着、假设都成真”算，不是一两年内会涨到哪里。")
    print()
    print("## 每个假设值多少钱（每行只动一项）")
    print()
    print("| 假设 | 往差里挪 | 每股价值 | 差 | 往好里挪 | 每股价值 | 差 |")
    print("| --- | --- | ---: | ---: | --- | ---: | ---: |")
    for label, low, a, da, high, b, db in result["sensitivity"]:
        gap = ["—" if v is None else f"{v:+,.2f}" for v in (da, db)]
        print(f"| {label} | {low} | {money(a)} | {gap[0]} | {high} | {money(b)} | {gap[1]} |")
    print()
    print("排在最前面的两三项，就是最该花时间核实的。")
    if result["show_years"]:
        print_years(case, result["scenarios"])
    print()
    print("## 自查")
    print()
    found = result["warnings"]
    for x in found:
        print(f"- {x}")
    if not found:
        print("- 没有触发自动提醒。这不代表没错，再对着 方法论/07_复核清单.md 查一遍。")
    print()
    print("这是按你写的假设算出来的，不是预测，也不是投资建议。")


def print_years(case, scenarios=None):
    if scenarios is None:
        scenarios = [dict(scenario=sc, years=year_rows(case, sc)) for sc in case["scenarios"]]
    for row in scenarios:
        sc = row["scenario"]
        print()
        print(f"## 逐年：{sc['name']}")
        print()
        if case["model"] == "bank":
            print("| 年 | 年初每股净资产 | 净资产回报率 | 每股盈利 | 每股分红 |")
            print("| ---: | ---: | ---: | ---: | ---: |")
            for i, book, roe, eps, dps in row["years"]:
                print(f"| {i} | {book:,.2f} | {roe:g}% | {eps:,.2f} | {dps:,.2f} |")
            continue
        print("| 年 | 增速 | 收入 | 归母净利润 | 归股东的自由现金 | 现金 ÷ 利润 |")
        print("| ---: | ---: | ---: | ---: | ---: | ---: |")
        for i, g, rev, ni, cash, ratio in row["years"]:
            if rev is None:
                print(f"| {i}（过渡） | {g:.1f}% | — | {ni:,.1f} | {cash:,.1f} | {ratio:.0%} |")
            else:
                print(f"| {i} | {g:g}% | {rev:,.1f} | {ni:,.1f} | {cash:,.1f} | {ratio:.0%} |")


def main():
    setup_output()
    ap = argparse.ArgumentParser(description="按几种情景给一家公司估值")
    ap.add_argument("file", help="输入文件（JSON）")
    ap.add_argument("--prices", nargs="*", help="想看年回报的买价，用空格或逗号分开")
    ap.add_argument("--rate", type=above_zero, help="换一个要求回报（百分数），不改输入文件")
    ap.add_argument("--years", action="store_true", help="加印逐年数字")
    args = ap.parse_args()
    case = load(args.file)
    if args.rate:
        case["required_return"] = whole_percent(args.rate, "--rate ")
    try:
        prices = [float(x) for x in split_list(args.prices)]
    except ValueError:
        prices = [0]
    if not all(0 < x < math.inf for x in prices):
        stop("--prices 后面只写比 0 大的数字，用空格或逗号分开，例如 --prices 14 15 16。")
    print_valuation(valuation_result(case, prices=prices or None, show_years=args.years))


if __name__ == "__main__":
    main()
