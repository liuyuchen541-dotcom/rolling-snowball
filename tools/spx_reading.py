# -*- coding: utf-8 -*-
"""标普500 读数：比一年最高收盘低多少、席勒市盈率贵不贵、能不能按档位加仓。规则正文见 方法论/05_指数基金规则.md。

用法（在仓库根目录运行）：
  python tools/spx_reading.py                      只看读数
  python tools/spx_reading.py --x 100              一份等于 100 元，算出各档金额
  python tools/spx_reading.py --cape 38.3          自己填席勒市盈率（自动来源取不到时用）
  python tools/spx_reading.py --etf sh513500       顺便看国内场内标普 ETF 的溢价，可以写多个
  python tools/spx_reading.py --bought 10=10       对过账本以后，算今天该买几份：本轮 10% 档已买 10 份；一分没买写 0
  python tools/spx_reading.py --offline            不联网，用上一次的缓存

参数先读 我的/指数规则.json 里的 sp500，没有就用 tools/example_rules.json 里的示例，那时只是演示。
数据：标普收盘来自腾讯，取不到改用雅虎；席勒市盈率来自 GitHub 上整理好的席勒月表（datasets/s-and-p-500）。
席勒月表最近一两个月是估计值，脚本用“最近一个月的席勒 × 最新收盘 ÷ 那个月的均价”推算今天的数。
"""
import argparse
import bisect
import csv
import datetime as dt
import io
import os

from common import (EXAMPLE_RULES, above_zero, beijing_now, confirmed, get_json, history, http_get, last_weekday, load_json,
                    multiplier, due_units, unit_text, format_order, order_result, pct_low, read_bought, rule_file, setup_output, split_list, stop, tencent,
                    together, read_units)

WINDOW = 252                 # 一年的交易日数
MONTHS = 240                 # 席勒便宜度和近 20 年每个月比
OLD_PRICE_DAYS = 6           # 最后一个收盘离今天超过几天，就算旧了（长周末最多隔五天）
OLD_CAPE_DAYS = 100          # 席勒月表比最后一个收盘旧了几天，就算旧了
CAPE_URLS = ("https://raw.githubusercontent.com/datasets/s-and-p-500/main/data/data.csv",
             "https://cdn.jsdelivr.net/gh/datasets/s-and-p-500@main/data/data.csv")


def tencent_daily(since):
    """腾讯美股日线，一次最多约 640 根；要更早的就往前再取一段。"""
    def part(param):
        url = "https://web.ifzq.gtimg.cn/appstock/app/usfqkline/get?param=" + param
        d = (get_json(url, "https://gu.qq.com/").get("data") or {}).get("us.INX") or {}
        return [[r[0].replace("-", ""), float(r[2])] for r in d.get("day") or d.get("qfqday") or []]
    rows = part("us.INX,day,,,640,qfq")
    if not rows:
        raise ValueError("腾讯没有返回标普日线")
    while rows[0][0] > since:
        first = dt.datetime.strptime(rows[0][0], "%Y%m%d").date()
        older = part(f"us.INX,day,{first - dt.timedelta(days=900)},{first - dt.timedelta(days=1)},640,qfq")
        if not older:
            break
        rows = older + rows
    return [r for r in rows if r[0] >= since]


def yahoo_daily(since):
    begin = int(dt.datetime.strptime(since, "%Y%m%d").replace(tzinfo=dt.timezone.utc).timestamp())
    end = int(dt.datetime.now(dt.timezone.utc).timestamp())
    d = get_json(f"https://query1.finance.yahoo.com/v8/finance/chart/%5EGSPC?period1={begin}&period2={end}&interval=1d")
    r = d["chart"]["result"][0]
    out = []
    for t, c in zip(r["timestamp"], r["indicators"]["quote"][0]["close"]):
        if c:
            day = (dt.datetime.fromtimestamp(t, dt.timezone.utc) - dt.timedelta(hours=4)).strftime("%Y%m%d")
            out.append([day, round(c, 2)])
    return out


def closed_only(rows, now=None):
    """美股还没收盘时，数据源会把当天的临时价格也放进日线，去掉。纽约 16:00 收盘是世界时 20:00 或 21:00，按 21:15 算。"""
    now = now or dt.datetime.now(dt.timezone.utc)
    return [r for r in rows
            if dt.datetime.strptime(r[0] + "2115", "%Y%m%d%H%M").replace(tzinfo=dt.timezone.utc) <= now]


def spx_daily(since):
    try:
        return tencent_daily(since)
    except Exception:
        return yahoo_daily(since)


def cape_table(_since):
    """[[YYYYMM01, 月均价, 席勒市盈率]]。"""
    last = None
    for url in CAPE_URLS:
        try:
            text = http_get(url, timeout=25, tries=2).decode("utf-8")
            rows = []
            for r in csv.DictReader(io.StringIO(text)):
                try:
                    price, cape = float(r["SP500"]), float(r["PE10"])
                except (KeyError, ValueError):
                    continue
                if price > 0 and cape > 0:
                    rows.append([r["Date"][:7].replace("-", "") + "01", price, cape])
            if len(rows) > MONTHS:
                return sorted(rows)
        except Exception as exc:
            last = exc
    raise ValueError(f"席勒月表没取到（{last}）")


def load_rule():
    """标普的参数，和它是不是读者确认过的现行规则。"""
    data, own = rule_file()
    rule = data.get("sp500")
    active = bool(own and rule and confirmed(rule, data))
    rule = rule or load_json(EXAMPLE_RULES)["sp500"]
    for key in ("tiers", "units_per_point", "brake", "review_cape", "quarterly"):
        if key not in rule:
            stop(f"规则文件的 sp500 里缺 {key}，照 tools/example_rules.json 的样子写。")
    return rule, active


def tiers_by_cents(rows, tiers):
    """按“分”比较，刚好跌 10% 也算到档。返回 {档位: dict(level, trig, rearm, below)} 和最高收盘。"""
    days = [r[0] for r in rows]
    cents = [round(r[1] * 100) for r in rows]
    trig = {t: None for t in tiers}
    rearm = {t: None for t in tiers}
    for i in range(WINDOW - 1, len(cents)):
        high = max(cents[i - WINDOW + 1:i + 1])
        for t in tiers:
            if trig[t] is None and cents[i] * 100 <= high * (100 - t):
                trig[t] = days[i]
            elif trig[t] is not None and cents[i] * 200 > high * (200 - t):
                trig[t], rearm[t] = None, days[i]
    high = max(cents[-WINDOW:])
    view = {t: dict(level=high * (100 - t) / 10000, trig=trig[t], rearm=rearm[t],
                    below=cents[-1] * 100 <= high * (100 - t)) for t in tiers}
    at = days[-WINDOW:][cents[-WINDOW:].index(high)]
    return view, high / 100, at


def show(day):
    return f"{day[:4]}-{day[4:6]}-{day[6:]}"


def days_between(early, late):
    return (dt.datetime.strptime(late, "%Y%m%d") - dt.datetime.strptime(early, "%Y%m%d")).days


def premium_rows(codes, quotes):
    for code in codes:
        f = quotes.get(code) or []
        try:
            price, nav, premium = float(f[3]), float(f[78]), float(f[77])
            if nav <= 0 or abs(price / nav - 1 - premium / 100) > 0.002:
                raise ValueError
            yield code, (f[1], price, nav, premium)
        except (IndexError, ValueError):
            yield code, None


def etf_premium(codes):
    print()
    print("| 场内 ETF | 现价 | 参考净值 | 溢价 |")
    print("| --- | ---: | ---: | ---: |")
    try:
        quotes = tencent(codes)
    except Exception as exc:
        print(f"| 没取到（{exc}） | | | 待核验 |")
        return
    for code, quote in premium_rows(codes, quotes):
        if quote is None:
            print(f"| {code} | | | 待核验 |")
        else:
            name, price, nav, premium = quote
            print(f"| {name}（{code}） | {price:.3f} | {nav:.3f} | {premium:+.1f}% |")
    print()
    print("溢价 1% 以内才考虑，超过就等：溢价等于一上来先亏掉那一截，还可能很快消失。")


def spx_result(rows, months, rule, active, own_cape=None, bought=None, used=0, today=None, fetched=True, last_close=None):
    """rows 是标普每天的收盘，months 是席勒月表；fetched 是这次有没有取到收盘，没取到的，缓存要有 last_close（最近一个工作日）那天的。
    收盘或月表旧了，只报读数，不给份数和定投倍数。"""
    today = today or beijing_now().strftime("%Y%m%d")
    day, price = rows[-1]
    tiers, brake = rule["tiers"], rule["brake"]
    view, high, high_day = tiers_by_cents(rows, tiers)
    past = [m for m in months if m[0][:6] < day[:6]]
    if len(past) < MONTHS:
        stop("席勒月表不到 20 年。")
    stale = None
    missed = not fetched and day < (last_close or last_weekday(dt.datetime.now(dt.timezone.utc), "2115"))
    if missed or days_between(day, today) > OLD_PRICE_DAYS:
        stale = f"标普的收盘只到 {show(day)}{'，这次没有取到更新的' if missed else ''}。"
    if own_cape:
        cape = own_cape
    else:
        month, avg, value = months[-1]
        cape = value * price / avg
        if days_between(month, day) > OLD_CAPE_DAYS:
            stale = (stale or "") + f"席勒月表只到 {month[:4]}-{month[4:6]}，盈利没更新，贵不贵说不准；查到今天的席勒市盈率，用 --cape 填进来再跑。"
    hist = sorted(m[2] for m in past[-MONTHS:])
    cheap = pct_low(hist, cape)
    braked = cheap < brake

    line = hist[len(hist) - int(len(hist) * brake // 100)] if braked else None
    levels = {t: dict(v, since=v["rearm"] or rows[0][0], distance=1 - v["level"] / price)
              for t, v in view.items()}
    due = due_units(dict(tiers=view), rule["units_per_point"], 0 if braked else 1)
    order = order_result(due, bought, used, rule.get("daily_cap"), active, stale)
    return dict(rule=rule, day=day, price=price, high=high, high_day=high_day, drop=1 - price / high,
                cape=cape, source=None if own_cape else months[-1], cheap=cheap, braked=braked, line=line, history=past[-MONTHS:],
                release=price * line / cape if braked else None, review=cape > rule["review_cape"],
                quarterly=None if stale else multiplier(cheap, rule["quarterly"]), tiers=levels, order=order)


def report(rows, months, rule, active, x=None, own_cape=None, bought=None, used=0, today=None, fetched=True, last_close=None):
    result = spx_result(rows, months, rule, active, own_cape, bought, used, today, fetched, last_close)
    print_spx(result, x)


def print_spx(result, x=None):
    rule, view, order = result["rule"], result["tiers"], result["order"]
    active, stale, bought, due = order["active"], order["stale"], order["bought"], order["due"]
    show_bought = bought is not None and bool(view)
    day, price, high, high_day = result["day"], result["price"], result["high"], result["high_day"]
    cape, cheap = result["cape"], result["cheap"]
    how = "自己填的数"
    if result["source"]:
        month, avg, value = result["source"]
        how = f"{month[:4]}-{month[4:6]} 的 {value:.2f}（月均价 {avg:,.0f}）按指数涨跌推算"
    brake, braked, line = rule["brake"], result["braked"], result["line"]
    print("# 标普500 读数")
    print()
    if not active:
        print("参数是示例，或者是还没确认的草案：**下面只是演示。** 没有自己的现行规则，问“今天怎么操作”，结论就是“规则未覆盖”。")
        print()
    print(f"- {show(day)} 收盘 {price:,.2f}，比一年最高收盘 {high:,.2f}（{show(high_day)}）低 **{result['drop']:.1%}**。")
    print(f"- 席勒市盈率约 **{cape:.1f}**（{how}）。近 20 年有 {cheap:.0f}% 的月份比现在贵，便宜度 {cheap:.0f}，"
          + (f"低于 {brake:g}：**刹车，跌到档位也先不买**。" if braked else "可以按档位买。"))
    if braked:   # 便宜度要到 25，席勒得低于近 20 年第 60 高的月份
        print(f"- 刹车放开：席勒低于约 {line:.1f}，按现在的盈利是指数约 {result['release']:,.0f} 点以下。")
    if result["review"]:
        print(f"- **席勒超过 {rule['review_cape']:g}：专门复核一次，要不要卖出手动买进的部分。** 复核不等于卖。")
    print()
    money = (lambda u: f"{unit_text(u)} 份" + (f"（{float(u) * x:,.0f} 元）" if x else ""))
    print("| 档位 | 对应点位 | 状态 | 按规则一共该有 | 从哪天以后算本轮 |" + (" 本轮已买 | 还差 |" if show_bought else ""))
    print("| --- | ---: | --- | ---: | --- |" + (" ---: | ---: |" if show_bought else ""))
    for t in view:
        v = view[t]
        if not v["trig"]:
            state = f"没触发，还要再跌 {v['distance']:.1%}"
        else:
            state = f"{show(v['trig'])} 触发，" + ("仍在档位下" if v["below"] else "已回到档位上方，先不补")
            state += "，刹车中" if v["below"] and braked else ""
        missing = order["short"][t] if show_bought and not stale else None
        owed = "—" if not v["trig"] else "待核验" if stale else money(due[t])
        since = "—" if not v["trig"] else show(v["rearm"]) if v["rearm"] else f"{show(v['since'])}（数据从这天起，没有重新生效过）"
        print(f"| 跌 {t:g}% | {v['level']:,.0f} | {state} | {owed} | {since} |"
              + (f" {unit_text(bought.get(t, 0))} 份 | {'待核验' if stale else f'{unit_text(missing)} 份'} |" if show_bought else ""))
    print()
    if stale:
        print("- 每季定投买几倍：待核验。")
    else:
        print(f"- 每季定投：今天的便宜度对应基础金额的 **{result['quarterly']:g} 倍**。倍数在每季约定的那天定一次，平时的读数只供参考。")
    for line in format_order(order, money):
        print(line)


def main():
    setup_output()
    ap = argparse.ArgumentParser(description="标普500 读数")
    ap.add_argument("--x", type=above_zero, help="一份等于多少钱，用来算各档金额")
    ap.add_argument("--cape", type=above_zero, help="自己填今天的席勒市盈率")
    ap.add_argument("--etf", nargs="*", default=[], help="国内场内标普 ETF 代码，如 sh513500 sz159612")
    ap.add_argument("--bought", nargs="*", help="对过账本：本轮每档已买几份，含今天已经下、没撤的单，如 10=10；一分没买写 0")
    ap.add_argument("--today", type=read_units, default=0, help="今天已经下了几份（要已经算在 --bought 里），规则里有每天上限时用")
    ap.add_argument("--offline", action="store_true", help="不联网，用上一次的缓存")
    args = ap.parse_args()
    rule, active = load_rule()
    bought = read_bought(args.bought, rule["tiers"])

    start = (dt.date.today() - dt.timedelta(days=1700)).replace(month=1, day=1).strftime("%Y%m%d")
    (rows, note1), (months, note2) = together([
        lambda: history("spx.json", spx_daily, start, args.offline, closed_only),
        lambda: history("shiller.json", cape_table, "18710101", args.offline)])
    if len(rows) < WINDOW:
        stop("标普日线不到一年，算不出一年最高。")
    report(rows, months, rule, active, args.x, args.cape, bought, args.today, fetched=not (args.offline or note1))
    for note in (note1, note2):
        if note:
            print(f"- 注意：{note}")
    if args.etf:
        etf_premium(split_list(args.etf))
    print()
    print("以上是规则读数，不是投资建议。数据取自公开接口，下单前请核对。")


if __name__ == "__main__":
    main()
