# -*- coding: utf-8 -*-
"""指数读数：现在比一年最高低多少、贵不贵、按规则到了哪一档。规则正文见 方法论/05_指数基金规则.md。

用法（在仓库根目录运行）：
  python tools/index_reading.py                 所有指数
  python tools/index_reading.py 中证A500        只看名字里带“中证A500”的
  python tools/index_reading.py --unit 100      一份等于 100 元，把份数换成钱
  python tools/index_reading.py --offline       不联网，用上一次的缓存
  python tools/index_reading.py 中证A500 --bought 5=5 10=10 --today 0
                                                对过账本以后，算今天该买几份：本轮 5% 档已买 5 份、10% 档已买 10 份，今天还没下过单
                                                每月另买的条件满足时，再加 --monthly 0（这个月已经另买了几份）

规则参数先读 我的/指数规则.json；没有这个文件，就用 tools/example_rules.json 里的示例，那时只是演示。
自己的规则也要写明 status“现行”和 confirmed_on（哪天确认的），才会给买卖结论。
脚本不读账本：先不带 --bought 跑一次，看每一档“从哪天以后算本轮”，再对着 我的/交易记录.md 数出每档已买几份。
"""
import argparse
import bisect

from common import (MONTHLY, RECENT, WINDOW, above_zero, beijing_now, cgb10y, clean, confirmed, csindex, due_units, unit_text, fill_pe, history,
                    index_live, last_weekday, longest_gap, may_be_open, multiplier, format_order, order_result, pct_high, pct_low, read_bought,
                    rule_file, setup_output, show_day, solve, stop, tier_view, together, walk_levels, yearly_dividend,
                    yield_lookup, read_units)

RULERS = {   # 名字 → (说明, 数越大越便宜吗, 和国债比吗)
    "pe": ("市盈率", False, False),
    "cyclical_pe": ("周期调整市盈率", False, False),
    "earnings_gap": ("盈利收益率−国债", True, True),
    "dividend": ("股息率", True, False),
    "dividend_gap": ("股息率−国债", True, True),
}
Y3 = 3 * WINDOW


def load_rules():
    """返回 (每条规则, 是不是读者自己的)。每条规则里的 active 表示：是读者确认过的现行规则。"""
    data, own = rule_file()
    if not isinstance(data.get("indices"), list):
        stop("规则文件里没有 indices 这一项，照 tools/example_rules.json 的样子写。")
    for r in data["indices"]:
        check_rule(r)
        r["active"] = own and confirmed(r, data)
    return data["indices"], own


def check_rule(r):
    name = r.get("name", "没写名字的一条")
    for key in ("name", "type", "price_index", "valuation_start", "rulers"):
        if key not in r:
            stop(f"规则“{name}”缺 {key}。")
    if r["type"] == "drawdown" and "cyclical_pe" in r["rulers"]:
        stop(f"规则“{name}”：周期调整市盈率（cyclical_pe）只能用在 position 类型里。")
    if r["type"] not in ("drawdown", "position"):
        stop(f"规则“{name}”的 type 只能写 drawdown（按跌幅分档）或 position（按便宜度定仓位）。")
    unknown = [x for x in r["rulers"] if x not in RULERS]
    if unknown:
        stop(f"规则“{name}”里有不认识的尺子：{'、'.join(unknown)}。")
    if any(x.startswith("dividend") for x in r["rulers"]) and "total_return_index" not in r:
        stop(f"规则“{name}”用了股息率，要写 total_return_index（全收益指数）。")
    if not own_history(r) and (r["type"] == "position" or any(x.startswith("dividend") for x in r["rulers"])):
        stop(f"规则“{name}”：valuation_index 只能配 drawdown 类型，尺子只能用 pe 和 earnings_gap；别的情况，便宜度要用这条指数自己的历史。")
    for key, least in (("dividend_stress", 1), ("tolerance", 1), ("earnings_check", 1), ("weights", 10)):
        biggest = max(abs(x) for x in (r[key] if isinstance(r[key], list) else [r[key]])) if r.get(key) else 0
        if 0 < biggest < least:
            stop(f"规则“{name}”的 {key} 写得太小。所有比例都写百分数：10% 写成 10，满仓写成 100。")
    if r["type"] == "drawdown":
        for key in ("tiers", "units_per_point", "multipliers"):
            if key not in r:
                stop(f"规则“{name}”缺 {key}。")
        if not r["tiers"] or any(not 0 < t < 100 for t in r["tiers"]) or r["units_per_point"] <= 0 or r.get("daily_cap", 1) <= 0:
            stop(f"规则“{name}”：档位要在 0 到 100 之间，units_per_point 和 daily_cap 要大于 0。")
        extra = r.get("monthly_extra")
        if extra and not (0 <= extra.get("score", -1) <= 100 and extra.get("units", 0) > 0):
            stop(f"规则“{name}”：monthly_extra 要写 score（便宜度，0 到 100）和 units（几份，大于 0）。")
    else:
        for key in ("bounds", "weights"):
            if key not in r:
                stop(f"规则“{name}”缺 {key}。")
        if len(r["weights"]) != len(r["bounds"]) + 1:
            stop(f"规则“{name}”的 weights 要比 bounds 多一个。")


def index_rows(code, year, offline):
    return history(f"{code}.json", lambda since: csindex(code, since), f"{year}0101", offline, clean)


def bond_rows(offline):
    return history("cgb10y.json", cgb10y, "20050101", offline)


def own_history(rule):
    """便宜度的历史，用的是不是这条指数自己的。"""
    return rule.get("valuation_index", rule["price_index"]) == rule["price_index"]


def first_year(rule):
    """点位从哪年取起：要够算跌幅；便宜度也用这条指数的，还要够得着 valuation_start。"""
    year = str(rule.get("price_from", rule["valuation_start"]))[:4]
    return min(year, rule["valuation_start"][:4]) if own_history(rule) else year


def needed(rules, offline):
    """这次要用到的数据，同时去取。几条规则用到同一只指数，只取一次，从最早要用的那年取起。"""
    wanted = {}
    for r in rules:
        for code, year in ((r["price_index"], first_year(r)), (r.get("total_return_index"), first_year(r)),
                           (r.get("valuation_index"), r["valuation_start"][:4])):
            if code:
                wanted[code] = min(year, wanted.get(code, year))
    together([lambda: bond_rows(offline)] + [lambda c=code, y=year: index_rows(c, y, offline) for code, year in wanted.items()])


def load_series(rule, offline, notes):
    """返回 dict：日期、价格、含分红点位、市盈率、过去一年分红、国债函数，以及点位是不是这次刚核对过的（fetched）。"""
    late = offline

    def take(pair, matters=False):
        nonlocal late
        if pair[1] and pair[1] not in notes:
            notes.append(pair[1])
        late = late or bool(matters and pair[1])
        return pair[0]
    price = take(index_rows(rule["price_index"], first_year(rule), offline), True)
    total_code = rule.get("total_return_index")
    if total_code:
        total = {r[0]: r[1] for r in take(index_rows(total_code, first_year(rule), offline), True)}
        behind = price[-1][0] not in total
        late = late or behind
        price = [r for r in price if r[0] in total]
        if behind:
            notes.append(f"全收益指数 {total_code} 比价格指数晚更新，这次算到 {show_day(price[-1][0])}。")
        totals = [total[r[0]] for r in price]
    else:
        totals = [r[1] for r in price]
        if rule["type"] == "drawdown" and not rule.get("history_only"):
            notes.append("没有配全收益指数，跌幅按价格指数算，会把分红也当成下跌。")
    yields = {r[0]: r[1] for r in take(bond_rows(offline))}
    days, closes = [r[0] for r in price], [r[1] for r in price]
    pe, estimated = fill_pe(closes, [r[2] for r in price])
    if estimated:
        notes.append(f"{rule['price_index']} 最后 {estimated} 个交易日的市盈率还没公布，按指数涨跌推算。")
    began = next((d for d, x in zip(days, pe) if x and d >= rule["valuation_start"]), days[-1])
    if own_history(rule) and longest_gap([rule["valuation_start"], began])[0] > 31:
        notes.append(f"{rule['price_index']} 的市盈率从 {show_day(began)} 才有，比 valuation_start 写的 {show_day(rule['valuation_start'])} 晚："
                     "能比的历史短了，便宜度容易偏。")
    gap, at = longest_gap([d for d in days if d >= rule["valuation_start"]])
    if gap > 20:
        notes.append(f"{rule['price_index']} 的数据在 {at} 前断了 {gap} 天，valuation_start 应该写到断档之后。")
    return dict(days=days, price=closes, total=totals, pe=pe, bond=yield_lookup(yields), fetched=not late,
                bond_day=max(yields), div=yearly_dividend(closes, totals) if total_code else None)


def why_stale(s, now=None):
    """没有今天的点位时，手上最近的收盘还能不能拿来下结论：能，返回 None；不能，说明原因。"""
    now, last = now or beijing_now(), s["days"][-1]
    if now.strftime("%H%M") >= "1500" and may_be_open(last, now):
        return "已经过了 15:00，要按今天的收盘算，可是没取到（今天要是休市，等下一个开市日再看）。"
    if s["fetched"] or last >= last_weekday(now):
        return None
    return f"行情只到 {show_day(last)}，这次没有取到更新的。"


def average_earnings(price, pe, first):
    """过去三年隐含盈利（点位 ÷ 市盈率）的平均；至少要有一年。返回 (平均, 每天的隐含盈利)。"""
    earn = [p / x if x else None for p, x in zip(price, pe)]
    out = [None] * len(price)
    for i in range(first + WINDOW, len(price)):
        w = [x for x in earn[max(first, i - Y3):i + 1] if x]
        out[i] = sum(w) / len(w)
    return out, earn


def ruler_values(rule, days, price, pe, div, bond, avg_e=None):
    """逐日算每把尺子的读数；算不出的日子是 None。"""
    def one(key, i):
        if key == "pe":
            return pe[i]
        if key == "earnings_gap":
            return 100 / pe[i] - bond(days[i]) if pe[i] else None
        if key == "cyclical_pe":
            return price[i] / avg_e[i] if avg_e[i] else None
        if div[i] is None:
            return None
        return 100 * div[i] / price[i] - (bond(days[i]) if key == "dividend_gap" else 0)
    return {key: [one(key, i) for i in range(len(days))] for key in rule["rulers"]}


def score_with(hist, recent, now):
    """now: {尺子: 现在的读数}。返回 (各尺子便宜度, 全部历史的平均, 和国债比的只比最近五年的平均)。"""
    full = {k: (pct_high if RULERS[k][1] else pct_low)(hist[k], v) for k, v in now.items()}
    near = {k: pct_high(recent[k], v) if k in recent else full[k] for k, v in now.items()}
    return full, sum(full.values()) / len(full), near, sum(near.values()) / len(near)


def history_of(rule, values, days):
    start = rule["valuation_start"]
    span = rule.get("recent_days", RECENT)
    seq = {k: [v for d, v in zip(days, vals) if d >= start and v is not None] for k, vals in values.items()}
    for k, vals in seq.items():
        if len(vals) < WINDOW:
            stop(f"规则“{rule['name']}”的{RULERS[k][0]}历史不到一年，分不出贵贱。")
    recent = {k: sorted(v[-span:]) for k, v in seq.items() if RULERS[k][2]}
    return {k: sorted(v) for k, v in seq.items()}, recent, len(next(iter(seq.values())))


def now_values(rule, price, pe, div, bond_now, avg_e):
    out = {}
    for key in rule["rulers"]:
        if key == "pe":
            out[key] = pe
        elif key == "earnings_gap":
            out[key] = 100 / pe - bond_now
        elif key == "cyclical_pe":
            out[key] = price / avg_e
        elif key == "dividend":
            out[key] = 100 * div / price
        else:
            out[key] = 100 * div / price - bond_now
    return out


def print_rulers(full, near, now, avg_full, avg_near):
    print("| 尺子 | 现在的读数 | 便宜度（全部历史） | 只比最近五年 |")
    print("| --- | ---: | ---: | ---: |")
    for k, v in now.items():
        unit = "" if k in ("pe", "cyclical_pe") else ("%" if k == "dividend" else " 个百分点")
        print(f"| {RULERS[k][0]} | {v:.2f}{unit} | {full[k]:.0f} | {near[k]:.0f} |")
    print(f"| **平均** | | **{avg_full:.1f}** | **{avg_near:.1f}** |")


def moment(rule, s, hist, recent, live=None):
    """一个时点的读数：最近收盘，或者（给了 live 时）今天的点位。每一档该有的份数，用这个时点自己的倍数算。"""
    days, price, total, pe = s["days"], s["price"], s["total"], s["pe"][-1]
    if live:
        days, price, total = days + [live["day"]], price + [price[-1] * live["ratio"]], total + [total[-1] * live["ratio"]]
        pe *= live["ratio"]
    div, bond_now = s["div"][-1] if s["div"] else None, s["bond"](days[-1])

    def scored(k=1.0, cut=0):
        """价格变成 k 倍、分红降 cut% 时的 (尺子读数, 打分结果)，盈利和国债不变。"""
        x = now_values(rule, price[-1] * k, pe * k, None if div is None else div * (1 - cut / 100), bond_now, None)
        return x, score_with(hist, recent, x)
    stress = rule.get("dividend_stress") or 0
    now, (full, a_full, near, a_near) = scored()
    scores = [a_full, a_near]
    if stress:
        _, (_, c_full, _, c_near) = scored(cut=stress)
        scores += [c_full, c_near]
    times = min(multiplier(x, rule["multipliers"]) for x in scores)
    view = tier_view(days, total, rule["tiers"])
    return dict(day=days[-1], price=price[-1], total=total[-1], pe=pe, bond=bond_now, now=now, full=full, near=near, scores=scores,
                times=times, view=view, due=due_units(view, rule["units_per_point"], times), scored=scored,
                price_drop=1 - price[-1] / max(price[-WINDOW:]))


def tier_state(t, close, today, distance):
    """这一档的状态，一句话。close 是最近收盘那个时点，today 是盘中那个（没有就是 None）。"""
    c = close["view"]["tiers"][t]
    l = today["view"]["tiers"][t] if today else None
    if not c["trig"]:
        if l and l["trig"]:
            return "今天盘中到档，在档位下"
        return f"没触发，还要再跌 {distance:.1%}"
    text = f"{show_day(c['trig'])} 触发，"
    if not today:
        return text + ("仍在档位下" if c["below"] else "已回到档位上方，先不补")
    if l["below"]:
        return text + ("仍在档位下" if c["below"] else "今天盘中又跌回档位下")
    return text + ("最近收盘已确认，今天盘中涨回上方也照买" if c["below"] else "已回到档位上方，先不补")


def drawdown_result(rule, s, live, val, bought=None, used=0, stale=None):
    """按跌幅分档、按便宜度定倍数。val 是估值历史那条指数的序列，可以和价格指数是同一条。
    开市时，最近收盘和盘中各算一遍，每一档取该有的较大的那个；重新生效只看收盘。收盘以后只看新的收盘。"""
    values = ruler_values(rule, val["days"], val["price"], val["pe"], val["div"], val["bond"])
    hist, recent, n_hist = history_of(rule, values, val["days"])
    close = moment(rule, s, hist, recent)
    latest = moment(rule, s, hist, recent, live) if live else close
    if live and live["closed"]:
        close = latest
    today = latest if latest is not close else None
    view, stress = latest["view"], rule.get("dividend_stress")

    scale = latest["price"] / latest["total"]
    due = {t: max(close["due"][t], latest["due"][t]) for t in rule["tiers"]}
    tiers = {}
    for t in rule["tiers"]:
        c, l = close["view"]["tiers"][t], view["tiers"][t]
        tiers[t] = dict(level=l["level"] * scale, hit=c["trig"] or l["trig"], below=l["below"],
                        since=c["rearm"] or s["days"][0], rearm=c["rearm"],
                        distance=1 - l["level"] / view["now"])
    extra = rule.get("monthly_extra")
    if extra:   # 条件满足就当成最后一档，和别的档一起算进结论
        if min(latest["scores"][:2] + [latest["full"].get("pe", 100)]) >= extra["score"]:
            due[MONTHLY] = extra["units"]
    review = rule.get("review_below", 0)

    def level_of(line, cuts):   # 便宜度正好到 line 时的点位，几种算法里取最低的
        ways = [(cut, i) for cut in cuts for i in (1, 3)]
        return latest["price"] * min(solve(lambda k, c=cut, i=i: latest["scored"](k, c)[1][i], line, 0.2, 5.0) for cut, i in ways)
    marks = [(line, level_of(line, (0, stress) if stress else (0,))) for line in sorted(x[0] for x in rule["multipliers"])]
    if review:
        marks.insert(0, (review, level_of(review, (0,))))
    order = order_result(due, bought, used, rule.get("daily_cap"), rule["active"], stale)
    # 求完分界后，结果里只留数据，不留依赖历史序列的计算函数。
    del close["scored"]
    if today:
        del today["scored"]
    return dict(rule=rule, close=close, latest=latest, today=today, tiers=tiers, marks=marks,
                values=values, days=val["days"], n_hist=n_hist, order=order,
                monthly_met=MONTHLY in due, review=min(latest["scores"][:2]) < review)


def report_drawdown(rule, s, live, unit, val, bought=None, used=0, stale=None):
    print_drawdown(drawdown_result(rule, s, live, val, bought, used, stale), unit)


def print_drawdown(result, unit=None):
    rule, order = result["rule"], result["order"]
    close, latest, today = result["close"], result["latest"], result["today"]
    view, stress, n_hist = latest["view"], rule.get("dividend_stress"), result["n_hist"]
    due, bought, stale = order["due"], order["bought"], order["stale"]
    show_bought = bought is not None and bool(rule["tiers"])
    marks = result["marks"]
    print(f"- 指数 {latest['price']:,.2f}；含分红比一年最高（{show_day(view['high_day'])}）低 **{view['drop']:.1%}**，"
          f"只看价格低 {latest['price_drop']:.1%}，差的是这段时间发掉的分红。")
    print(f"- 市盈率 {latest['pe']:.2f}，十年国债 {latest['bond']:.2f}%。便宜度 = 历史上有百分之多少的日子比现在贵（{n_hist} 个交易日）。")
    print()
    print_rulers(latest["full"], latest["near"], latest["now"], *latest["scores"][:2])
    print()
    if stress:
        print(f"- 分红压力测试（分红按降 {stress:g}% 算）：便宜度 {latest['scores'][2]:.1f} 和 {latest['scores'][3]:.1f}。")
    print(f"- {'按盘中的点位，' if today else ''}几种算法取较低的倍数：**{latest['times']:g} 倍**"
          + ("，按规则现在不手动买。" if not latest["times"] and not today else "。"))
    if today:
        print(f"- 最近收盘（{show_day(close['day'])}）那时：低 {close['view']['drop']:.1%}，便宜度 "
              + "、".join(f"{x:.1f}" for x in close["scores"]) + f"，{close['times']:g} 倍。收盘和盘中各算一遍，每一档取该有的较大的那个。")
    print()
    money = (lambda u: f"{unit_text(u)} 份" + (f"（{float(u) * unit:,.0f} 元）" if unit else ""))
    print("| 档位 | 对应指数点位 | 状态 | 按规则一共该有 | 从哪天以后算本轮 |" + (" 本轮已买 | 还差 |" if show_bought else ""))
    print("| --- | ---: | --- | ---: | --- |" + (" ---: | ---: |" if show_bought else ""))
    for t in rule["tiers"]:
        row = result["tiers"][t]
        hit = row["hit"]
        since = show_day(row["since"]) + ("" if row["rearm"] else "（数据从这天起，没有重新生效过）")
        missing = order["short"][t] if show_bought and not stale else None
        owed = "—" if not hit else "待核验" if stale else money(due[t])
        print(f"| 跌 {t:g}% | {row['level']:,.0f} | {tier_state(t, close, today, row['distance'])} | {owed} | {since if hit else '—'} |"
              + (f" {unit_text(bought.get(t, 0))} 份 | {'待核验' if stale else f'{unit_text(missing)} 份'} |" if show_bought else ""))
    print()
    extra = rule.get("monthly_extra")
    if extra:
        print(f"- 便宜时每月另买：两种平均和市盈率尺子都到 {extra['score']:g} 才买，" + (
              "**待核验**。" if stale else "现在不满足。" if not result["monthly_met"] else
              f"**现在满足**，每月 {money(extra['units'])}，已经算进下面的结论。和档位合用每天的上限，档位先买；没买完的顺延，"
              "这个月里后来有哪天不满足了，剩下的就取消。"))
    review = rule.get("review_below", 0)
    if result["review"]:
        print(f"- **有一种算法低于 {review}：很贵了，专门复核一次要不要卖出手动买进的部分。** 复核不等于卖。")

    print("- 便宜度的分界大约在这些点位（盈利、分红、国债不变，几种算法取最低的" + ("，买入的分界含压力测试" if stress else "") + "）："
          + "；".join(f"{line:g} 分约 {p:,.0f}" for line, p in marks) + "。")
    for line in format_order(order, money):
        print(line)


def walk_position(rule, days, price, pe, div, bond, live=False):
    """每天只用当天及以前的数据算便宜度，走出每天该在哪一档。至少有一年的分布以后才开始走。"""
    first = next(i for i, d in enumerate(days) if d >= rule["valuation_start"] and pe[i])
    avg_e, earn = average_earnings(price, pe, first)
    if live:   # 盘中那一天没有新的盈利信息，沿用最近收盘
        avg_e[-1], earn[-1] = avg_e[-2], earn[-2]
    values = ruler_values(rule, days, price, pe, div, bond, avg_e)
    span = rule.get("recent_days", RECENT)
    begin = first + WINDOW
    hist = {k: [] for k in rule["rulers"]}
    full, near, last = [], [], None
    for i in range(begin, len(days)):
        now = {k: values[k][i] for k in rule["rulers"]}
        for k, v in now.items():
            bisect.insort(hist[k], v)
        if i < begin + WINDOW:
            continue
        recent = {k: sorted(values[k][max(begin, i - span + 1):i + 1]) for k in rule["rulers"] if RULERS[k][2]}
        last = score_with(hist, recent, now)
        full.append(last[1])
        near.append(last[3])
    if not full:
        stop(f"规则“{rule['name']}”的历史太短，走不出档位。")
    hyst, back = rule.get("hysteresis", 5), rule.get("reentry", 50)
    return dict(days=days[begin + WINDOW:], full=full, near=near, last=last, now=now, hist=hist, recent=recent, earn=earn,
                path=walk_levels(full, rule["bounds"], hyst, back), path_near=walk_levels(near, rule["bounds"], hyst, back))


def position_result(rule, s, live, stale=None):
    """按便宜度定该持有几成。只用一个时点：有今天的点位就用今天的，没有就用最近收盘。"""
    days, price, pe = list(s["days"]), list(s["price"]), list(s["pe"])
    div = list(s["div"]) if s["div"] else None
    if live:
        days.append(live["day"])
        price.append(price[-1] * live["ratio"])
        pe.append(pe[-1] * live["ratio"])
        if div:
            div.append(div[-1])
    w = walk_position(rule, days, price, pe, div, s["bond"], bool(live))
    now, path, earn = w["now"], w["path"], w["earn"]
    hyst, back = rule.get("hysteresis", 5), rule.get("reentry", 50)
    level, level_near = path[-1], w["path_near"][-1]
    weight = rule["weights"][level]
    changes = [i for i in range(1, len(path)) if path[i] != path[i - 1]][-4:]

    change, warning = None, False
    ok = [e for e in earn if e]
    if len(ok) > WINDOW:
        change = 100 * (ok[-1] / ok[-1 - WINDOW] - 1)
        low, high = rule.get("earnings_check", [-10, 50])
        warning = change <= low or change >= high

    def score_at(k):
        x = {}
        for key in rule["rulers"]:
            v = now[key]
            if key in ("pe", "cyclical_pe"):
                v *= k
            elif key == "earnings_gap":
                v = 100 / (pe[-1] * k) - s["bond"](days[-1])
            else:
                v = 100 * div[-1] / (price[-1] * k) - (s["bond"](days[-1]) if key == "dividend_gap" else 0)
            x[key] = v
        return score_with(w["hist"], w["recent"], x)[1]
    marks = []
    if level < len(rule["bounds"]):
        score = rule["bounds"][level] + hyst if level else back
        marks.append(("升到" if level else "重新开始", rule["weights"][level + 1], score,
                      price[-1] * solve(score_at, score, 0.1, 5.0)))
    if level > 0:
        score = rule["bounds"][level - 1] - hyst
        marks.append(("降到", rule["weights"][level - 1], score, price[-1] * solve(score_at, score, 0.1, 5.0)))
    return dict(rule=rule, walk=w, price=price[-1], pe=pe[-1], bond=s["bond"](days[-1]), day=days[-1],
                weight=weight, changes=changes, wait=level_near < level, level_near=level_near,
                change=change, warning=warning, marks=marks, stale=stale, tolerance=rule.get("tolerance", 15),
                status="待核验" if rule["active"] else "规则未覆盖",
                reason=(stale or "现在拿着几成") if rule["active"] else "规则未经确认")


def report_position(rule, s, live, stale=None):
    print_position(position_result(rule, s, live, stale))


def print_position(result):
    rule, w, stale = result["rule"], result["walk"], result["stale"]
    (full, a_full, near, a_near), now, path = w["last"], w["now"], w["path"]
    weight, changes, level_near = result["weight"], result["changes"], result["level_near"]
    change = result["change"]
    print(f"- 指数 {result['price']:,.2f}，市盈率 {result['pe']:.2f}，十年国债 {result['bond']:.2f}%。")
    print()
    print_rulers(full, near, now, a_full, a_near)
    print()
    print(f"- 按规则该持有：**满仓金额的 {weight:g}%**。" + ("最近几次换档：" + "；".join(
          f"{show_day(w['days'][i])} {rule['weights'][path[i - 1]]:g}% → {rule['weights'][path[i]]:g}%" for i in changes) + "。"
          if changes else ""))
    if result["wait"]:
        print(f"- 只比最近五年的算法低一些，只到 {rule['weights'][level_near]:g}%：**要新增的部分先不买，等两种都到这一档**；卖出照做。")
    if change is not None:
        print(f"- 隐含盈利（点位 ÷ 市盈率）比一年前 {change:+.0f}%" + (
              "：**变化很大，升档买之前先拆开看是谁的利润、是不是周期高点或在恶化。**" if result["warning"] else "。"))

    marks = []
    for direction, target, score, point in result["marks"]:
        label = "清仓后重新开始买" if direction == "重新开始" else f"{direction} {target:g}%"
        marks.append(f"{label} 约 {point:,.0f} 点")
    if marks:
        print("- 换档大约在（盈利和国债不变）：" + "；".join(marks) + "。")
    if stale:
        print(f"- **待核验**：{stale}上面是旧读数，不能当成今天的。")
        return
    gap, top = result["tolerance"], rule["weights"][-1]
    print("- " + ("怎么用" if rule["active"] else "演示（不是确认过的规则，不当作买卖结论）") + "：")
    print(f"  - **买：** {weight:g}% 是要买到的数，也是上限。先看基本面有没有变坏；没变坏，拿着的比它少、差出满仓金额的 {gap:g}% 以上，才分几次补。")
    print(f"  - **卖：** 只有两种情况。上次买卖以后降过档，而且拿着的比新一档多：卖到新一档；拿着的超过满仓金额"
          + (f"（在 {top:g}% 那一档时，是超过 {top:g}%）" if top > 100 else "") + f"：卖掉超出的部分。差不到满仓金额的 {gap:g}% 可以不动，清仓除外。")
    print("  - **除了这两种，同一档里涨多了不卖：** 比这一档该有的多，但没降过档、也没超过满仓金额，就留着。")


def main():
    setup_output()
    ap = argparse.ArgumentParser(description="指数读数：跌了多少、贵不贵、到了哪一档")
    ap.add_argument("name", nargs="?", help="只看名字里带这几个字的指数")
    ap.add_argument("--unit", type=above_zero, help="一份等于多少元；不给就只报份数")
    ap.add_argument("--offline", action="store_true", help="不联网，用上一次的缓存")
    ap.add_argument("--bought", nargs="*", help="对过账本：本轮每档已买几份，含今天已经下、没撤的单，如 5=5 10=10；一分没买写 0")
    ap.add_argument("--monthly", type=read_units, help="每月另买的条件满足时才用：这个月已经另买了几份，含今天的；没买过写 0")
    ap.add_argument("--today", type=read_units, default=0,
                    help="今天一共下了几份，档位和每月另买都算，只用来扣每天的上限；它们也要分别算进 --bought 和 --monthly")
    args = ap.parse_args()
    rules, own = load_rules()
    picked = [r for r in rules if not args.name or args.name in r["name"]]
    if not picked:
        stop(f"没有名字里带“{args.name}”的指数。现有：{'、'.join(r['name'] for r in rules)}。"
             "想加一只，见 tools/README.md 的“常用指数怎么填”。")
    if args.bought is not None and (len(picked) != 1 or picked[0]["type"] != "drawdown"):
        stop("--bought 一次只能对一个按跌幅分档的指数用，前面写上它的名字，如：中证A500 --bought 5=5。")
    if args.bought is None and (args.today or args.monthly is not None):
        stop("--today 和 --monthly 要和 --bought 一起用；档位一分没买，写 --bought 0。")
    bought = read_bought(args.bought, picked[0]["tiers"]) if args.bought is not None else None
    if args.monthly is not None:
        if not picked[0].get("monthly_extra"):
            stop(f"“{picked[0]['name']}”没有每月另买这一条，不用写 --monthly。")
        bought[MONTHLY] = args.monthly
    print("# 指数读数")
    print()
    print("参数来自 我的/指数规则.json。" if own else
          "参数来自 tools/example_rules.json，**是示例，不是推荐，下面只是演示**。你还没有自己的 我的/指数规则.json，"
          "问“今天怎么操作”，结论就是“规则未覆盖”。")
    needed(picked, args.offline)
    notes_of = [[] for _ in picked]
    series = [load_series(rule, args.offline, notes) for rule, notes in zip(picked, notes_of)]
    waiting = [may_be_open(s["days"][-1]) for s in series]   # 今天可能开市，手上还没有今天的收盘
    lives = together([(lambda r=rule, s=s: index_live(r["price_index"], s["days"][-1], s["price"][-1]))
                      if wait and not args.offline else (lambda: None) for rule, s, wait in zip(picked, series, waiting)])
    for rule, notes, s, live, wait in zip(picked, notes_of, series, lives, waiting):
        stale = None if live else why_stale(s)
        print()
        print(f"## {rule['name']}（{rule['price_index']}）")
        print()
        when = f"{show_day(s['days'][-1])} 收盘"
        if live:
            when = f"{live['label']} {'收盘后，指数公司还没更新' if live['closed'] else '盘中'}，由 {when}按涨跌推算"
        elif wait and not stale:
            notes.append("没取到今天的点位，上面是上一个收盘的读数。今天如果开市，15:00 前要下单的，先自己看一眼现在涨跌多少。")
        print(f"- 数据：{when}；国债到 {show_day(s['bond_day'])}。")
        if own and not rule["active"]:
            print("- **这条规则还没确认，下面只是演示。** 读者明确说“就这样定”以后，写上 status“现行”和 confirmed_on（确认那天的日期）。")
        if rule["type"] == "position":
            report_position(rule, s, live, stale)
        else:
            other = rule.get("valuation_index")
            val = s
            if other and other != rule["price_index"]:
                vr = dict(rule, price_index=other, price_from=rule["valuation_start"], history_only=True)
                vr.pop("total_return_index", None)
                val = load_series(vr, args.offline, notes)
                print(f"- 便宜度的历史用 {other}（{rule.get('valuation_note', '历史更长')}）。")
            report_drawdown(rule, s, live, args.unit, val, bought, args.today, stale)
        for x in notes:
            print(f"- 注意：{x}")
    print()
    print("以上是规则读数，不是投资建议。数据取自公开接口，下单前请核对。")


if __name__ == "__main__":
    main()
