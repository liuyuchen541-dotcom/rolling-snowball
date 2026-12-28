# -*- coding: utf-8 -*-
"""要求回报（门槛）的参考值：国债收益率 + 波动倍数 × 股权风险溢价。用法和局限见 方法论/02_决策框架.md。

用法（在仓库根目录运行）：
  python tools/hurdle.py sh600519                     A 股：自动取周线、分红、沪深300全收益和国债
  python tools/hurdle.py sh600519 sz000333            几家一起比
  python tools/hurdle.py --rf 1.55 --erp 5.07 --beta 1.4     自己填数，哪个市场都能用

波动倍数（总 β）= 个股每周涨跌的波动 ÷ 市场每周涨跌的波动。它把“只属于这家公司的风险”也算了进去，
适合集中持有几只股票的人。普通 β 只算跟着市场一起动的部分，适合分散持有的人。两个都打印，
差得很多时，说明这只股票和大盘不怎么同步，不代表它没有风险。

股权风险溢价默认用 Damodaran 2026 年 7 月的数：中国 5.07%、美国约 4.4%。他每年 1 月和 7 月更新，用之前去他的主页核对。
算出来的只是参考：再按生意的确定性、同行的门槛和自己的其他选择调整，写下理由。
"""
import argparse
import datetime as dt
import math
import urllib.parse

from common import cgb10y, clean, csindex, get_json, history, setup_output, show_day, split_list, stop, together, whole_percent

MARKET = "H00300"      # 沪深300全收益
ERP_CHINA = 5.07
SPANS = (("近 5 年", 5), ("近 3 年", 3), ("近 2 年", 2))


def weekly_prices(code, begin):
    """腾讯不复权周线：[(日期, 收盘)]。"""
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={code},week,{begin},{dt.date.today()},400,"
    d = (get_json(url, "https://gu.qq.com/").get("data") or {}).get(code) or {}
    rows = d.get("week") or []
    if len(rows) < 60:
        stop(f"{code} 的周线太少或没取到。代码写成 sh600519、sz000333 这种。")
    return [(dt.date.fromisoformat(r[0]), float(r[2])) for r in rows]


def payouts(code):
    """东方财富的分红送转：[(除息日, 每股现金, 每股送转)]。"""
    q = dict(reportName="RPT_SHAREBONUS_DET", columns="ALL", filter=f'(SECURITY_CODE="{code[2:]}")', pageNumber=1,
             pageSize=100, sortColumns="REPORT_DATE", sortTypes=-1, source="WEB", client="WEB")
    d = get_json("https://datacenter-web.eastmoney.com/api/data/v1/get?" + urllib.parse.urlencode(q), "https://data.eastmoney.com/")
    rows = (d.get("result") or {}).get("data") or []
    return sorted((dt.date.fromisoformat(r["EX_DIVIDEND_DATE"][:10]), (r.get("PRETAX_BONUS_RMB") or 0) / 10,
                   (r.get("BONUS_IT_RATIO") or 0) / 10) for r in rows if r.get("EX_DIVIDEND_DATE"))


def week_returns(prices, events):
    """每周含分红、送转的涨跌：{(年, 周): 涨跌}。"""
    out = {}
    for (d0, p0), (d1, p1) in zip(prices, prices[1:]):
        shares, cash = 1.0, 0.0
        for day, dividend, bonus in events:
            if d0 < day <= d1:
                cash += dividend * shares
                shares *= 1 + bonus
        out[tuple(d1.isocalendar())[:2]] = (p1 * shares + cash) / p0 - 1
    return out


def market_returns(rows):
    """指数日线变成每周涨跌，取每周最后一个交易日。"""
    last = {}
    for day, close, *_ in rows:
        d = dt.date(int(day[:4]), int(day[4:6]), int(day[6:]))
        last[tuple(d.isocalendar())[:2]] = close
    weeks = sorted(last)
    return {b: last[b] / last[a] - 1 for a, b in zip(weeks, weeks[1:])}


def stats(stock, market, since):
    """返回 (周数, 个股年化波动, 市场年化波动, β, 总 β)。since 是 (年, 周)。"""
    weeks = sorted(w for w in stock if w in market and w > since)
    if len(weeks) < 50:
        return None
    x, y = [market[w] for w in weeks], [stock[w] for w in weeks]
    mx, my = sum(x) / len(x), sum(y) / len(y)
    cov = sum((a - mx) * (b - my) for a, b in zip(x, y)) / (len(x) - 1)
    vx = sum((a - mx) ** 2 for a in x) / (len(x) - 1)
    vy = sum((b - my) ** 2 for b in y) / (len(y) - 1)
    return len(weeks), math.sqrt(vy * 52), math.sqrt(vx * 52), cov / vx, math.sqrt(vy / vx)


def main():
    setup_output()
    ap = argparse.ArgumentParser(description="要求回报的参考值")
    ap.add_argument("codes", nargs="*", help="A 股代码，如 sh600519 sz000333")
    ap.add_argument("--rf", type=float, help="无风险利率（百分数），不写就取中国十年期国债")
    ap.add_argument("--erp", type=float, default=ERP_CHINA, help=f"股权风险溢价（百分数），默认中国 {ERP_CHINA}")
    ap.add_argument("--beta", type=float, help="自己填 β 或波动倍数，直接算")
    args = ap.parse_args()
    args.codes = split_list(args.codes)
    whole_percent(args.erp, "--erp ")
    if args.beta is not None:
        if args.rf is None:
            stop("自己填 --beta 时，也要填 --rf（无风险利率）。")
        print(f"要求回报参考值 = {args.rf:g}% + {args.beta:g} × {args.erp:g}% = **{args.rf + args.beta * args.erp:.1f}%**")
        return
    if not args.codes:
        ap.print_help()
        return
    if any(c[:2] not in ("sh", "sz") for c in args.codes):
        stop("自动取数只支持 A 股，写成 sh600519、sz000333。港股、美股请自己填 --rf、--erp、--beta。")
    today = dt.date.today()
    begin = today - dt.timedelta(days=5 * 365 + 40)
    jobs = [lambda: history(f"{MARKET}.json", lambda s: csindex(MARKET, s), "20160101", tidy=clean)[0],
            lambda: history("cgb10y.json", cgb10y, "20050101")[0]]
    jobs += [lambda c=c: (weekly_prices(c, begin), payouts(c)) for c in args.codes]
    market_rows, bonds, *stocks = together(jobs)
    rf = args.rf if args.rf is not None else bonds[-1][1]
    market = market_returns(market_rows)
    print("# 要求回报的参考值")
    print()
    print(f"- 无风险利率 {rf:.2f}%" + ("" if args.rf is not None else f"（中国十年期国债，{show_day(bonds[-1][0])}）")
          + f"，股权风险溢价 {args.erp:g}%；市场用沪深300全收益，到 {show_day(market_rows[-1][0])}。")
    print()
    print("| 股票 | 窗口 | 周数 | 个股年化波动 | 市场年化波动 | β | 按 β 算 | 总 β | 按总 β 算 |")
    print("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    this_week = tuple(today.isocalendar())[:2]
    for code, (prices, events) in zip(args.codes, stocks):
        returns = {w: v for w, v in week_returns(prices, events).items() if w < this_week}   # 这一周没走完，不算
        for label, years in SPANS:
            s = stats(returns, market, tuple((today - dt.timedelta(days=years * 365)).isocalendar())[:2])
            if not s:
                print(f"| {code} | {label} | 历史不够 | | | | | | |")
                continue
            n, vol, mvol, beta, total = s
            print(f"| {code} | {label} | {n} | {vol:.1%} | {mvol:.1%} | {beta:.2f} | {rf + beta * args.erp:.1f}% | "
                  f"{total:.2f} | **{rf + total * args.erp:.1f}%** |")
    print()
    print("这是参考，不是答案：几个窗口差得多，说明它不稳定。周期股、高投入的科技公司，风险主要写在情景里，不要再往上加。")


if __name__ == "__main__":
    main()
