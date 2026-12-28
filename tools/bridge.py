# -*- coding: utf-8 -*-
"""价值桥：两份估值差在哪里，每一处值多少钱。做法见 流程/3_裁决.md。

用法（在仓库根目录运行）：
  python tools/bridge.py tools/examples/company_a.json tools/examples/company_b.json
  python tools/bridge.py 甲.json 乙.json --rate 10        两边都用 10% 的要求回报来比

两份输入和 valuation.py 用同一种格式，要同一家公司、同样的预测年数、同样多的情景。情景名字一样就按名字对，
不一样就按先后顺序对，所以先把两边的情景排成一一对应。两边先统一到同一个要求回报，再谈现金流的分歧。

除了从甲一步步走到乙，还会单独看每一组，并把“只取往上的”和“只取往下的”各合成一次：总数接近，不等于看法一致。
"""
import argparse
import copy

from common import above_zero, setup_output, stop, whole_percent
from valuation import expected, load, money

GENERAL_GROUPS = (
    ("起点和净金融资产", ("shares", "net_financial_assets", "last_year", "first_cash_in_years", "first_year_share"), ()),
    ("收入增速", (), ("revenue_growth",)),
    ("净利率", (), ("net_margin",)),
    ("现金转化率（资本开支、营运资金）", (), ("cash_conversion",)),
    ("十年以后（过渡期和永续期）", (), ("fade_years", "fade_return", "terminal_growth", "terminal_return")),
    ("情景概率", (), ("probability",)),
)
BANK_GROUPS = (
    ("每股净资产和时点", ("bvps", "first_cash_in_years"), ()),
    ("净资产回报率", (), ("roe",)),
    ("分红率", (), ("payout",)),
    ("永续期", (), ("terminal_growth", "terminal_roe")),
    ("情景概率", (), ("probability",)),
)


def line_up(a, b):
    """两边情景一一对应。返回按甲的顺序排好的乙。"""
    if a["model"] != b["model"]:
        stop("一份是普通公司、一份是银行，没法比。")
    if a["years"] != b["years"]:
        stop(f"甲预测 {a['years']} 年，乙预测 {b['years']} 年，先改成一样长。")
    if len(a["scenarios"]) != len(b["scenarios"]):
        stop(f"甲有 {len(a['scenarios'])} 个情景，乙有 {len(b['scenarios'])} 个。先合并成一样多：概率相加，假设按概率加权。")
    names_a = [s["name"] for s in a["scenarios"]]
    by_name = {s["name"]: s for s in b["scenarios"]}
    out = copy.deepcopy(b)
    if set(names_a) == set(by_name):
        out["scenarios"] = [copy.deepcopy(by_name[n]) for n in names_a]
    return out


def swap(base, other, group):
    """把 base 的一组假设换成 other 的。"""
    new = copy.deepcopy(base)
    _, top, inside = group
    for k in top:
        if k in other:
            new[k] = copy.deepcopy(other[k])
    for mine, theirs in zip(new["scenarios"], other["scenarios"]):
        for k in inside:
            mine[k] = copy.deepcopy(theirs[k])
    return new


def bridge(a, b, rate):
    """返回 dict：起点、终点、逐步替换、单独替换、只取往上的、只取往下的。"""
    groups = BANK_GROUPS if a["model"] == "bank" else GENERAL_GROUPS
    start, end = expected(a, rate), expected(b, rate)
    if start is None or end is None:
        stop("要求回报要比每个情景的永续增速高。")
    steps, now, last = [], a, start
    for g in groups:
        now = swap(now, b, g)
        v = expected(now, rate)
        steps.append((g[0], v, v - last))
        last = v
    alone = [(g, expected(swap(a, b, g), rate) - start) for g in groups]
    ends = []
    for sign in (1, -1):
        mixed = a
        for g, d in alone:
            if d * sign > 0:
                mixed = swap(mixed, b, g)
        ends.append(expected(mixed, rate))
    return dict(start=start, end=end, steps=steps, alone=[(g[0], d) for g, d in alone], high=ends[0], low=ends[1])


def bridge_result(a, raw, rate):
    """对齐情景后判断分歧；原要求回报下的价值仍按各自的原稿算。"""
    b = line_up(a, raw)
    r = bridge(a, b, rate)
    near = abs(r["end"] / r["start"] - 1) < 0.05
    wide = (r["high"] - r["low"]) / abs(r["start"]) > 0.10
    originals = [(who, case["required_return"], expected(case, case["required_return"]))
                 for who, case in (("甲", a), ("乙", raw)) if case["required_return"] != rate]
    return dict(r, a=a, b=b, rate=rate, difference=r["end"] - r["start"], originals=originals,
                near=near, wide=wide, offset=near and wide, big=max(r["alone"], key=lambda x: abs(x[1])))


def print_bridge(r):
    a, b, rate = r["a"], r["b"], r["rate"]
    unit = a.get("currency", "元")
    print(f"# 价值桥：{a['company']}")
    print()
    print(f"- 统一用 {rate:g}% 的要求回报：甲 **{money(r['start'])} {unit}**，乙 **{money(r['end'])} {unit}**，"
          f"差 {r['difference']:+,.2f}。")
    for who, original, amount in r["originals"]:
        print(f"- {who}原来用的是 {original:g}%，那时算出来是 {money(amount)} {unit}；"
              "这部分差别来自要求回报，不是现金流。")
    print("- 情景对应：" + "；".join(f"甲“{x['name']}”（{x['probability']:g}%）对乙“{y['name']}”（{y['probability']:g}%）"
                                for x, y in zip(a["scenarios"], b["scenarios"])) + "。")
    print()
    print("| 把甲的这一组换成乙的 | 一步步换，换到这里值 | 这一步的变化 | 只换这一组的变化 |")
    print("| --- | ---: | ---: | ---: |")
    print(f"| 起点：甲 | {money(r['start'])} | | |")
    for (name, v, d), (_, alone) in zip(r["steps"], r["alone"]):
        print(f"| {name} | {money(v)} | {d:+,.2f} | {alone:+,.2f} |")
    print(f"| 终点：乙 | {money(r['end'])} | **{r['difference']:+,.2f}** | |")
    print()
    print(f"- 只取乙比甲乐观的几组：{money(r['high'])}；只取乙比甲悲观的几组：{money(r['low'])}。真正的分歧有这么宽。")
    if r["offset"]:
        print("- **总数接近，是几处分歧互相抵消的结果，不能当成互相印证。** 逐项回原文，能用事实定的先定下来。")
    elif r["near"]:
        print("- 总数接近，各组的差别也都不大。再问一句：两边是不是共用了同一份材料、同一个假设？")
    else:
        big = r["big"]
        print(f"- 差别最大的一组是“{big[0]}”（单独换 {big[1]:+,.2f}），先去查它的依据。")
    print("- 一步步换的数字和先后顺序有关，单独换的加起来也不正好等于总差额；看大小和方向就够了。")


def main():
    setup_output()
    ap = argparse.ArgumentParser(description="价值桥：两份估值差在哪里")
    ap.add_argument("a", help="甲的输入文件")
    ap.add_argument("b", help="乙的输入文件")
    ap.add_argument("--rate", type=above_zero, help="统一用的要求回报（百分数），不写就用甲的")
    args = ap.parse_args()
    a, raw = load(args.a), load(args.b)
    rate = whole_percent(args.rate, "--rate ") if args.rate else a["required_return"]
    print_bridge(bridge_result(a, raw, rate))


if __name__ == "__main__":
    main()
