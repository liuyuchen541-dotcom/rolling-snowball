"""用脚本的结构化读数生成静态图表，外部文字只作为文本插入。"""
import contextlib
from html import escape
import io
import json
import math
from pathlib import Path
import re

import common as c
import index_reading as idx
import spx_reading as sp


def asset(name):
    return Path(__file__).with_name(name).read_text(encoding="utf8")


REMINDER = "下单前再看一眼，基本面有没有变坏，规则里有没有写明的例外。"
EXPIRED = "过期了，重新生成再看"


def e(value):
    return escape(str(value))


def fresh(text, fallback=EXPIRED):
    return f'<span class="live">{text}</span><span class="old">{fallback}</span>'


def table(head, rows, mini=False):
    cls = "mini" if mini else "detailsTable"
    labels = "".join(f"<th>{x}</th>" for x in head)
    body = "".join("<tr>"+"".join(f"<td>{x}</td>" for x in row)+"</tr>" for row in rows)
    return f'<div class="scroll" tabindex="0"><table class="{cls}"><thead><tr>{labels}</tr></thead><tbody>{body}</tbody></table></div>'


def fold(text, title="对照原表"):
    return f'<details><summary>{title}</summary><small>表格显示不全时，向右滚动查看其余列 →</small>{text}</details>'


def printed_report(printer, item):
    """只复用命令行的表格和说明。判断和绘图仍取结构化结果。"""
    stream = io.StringIO()
    with contextlib.redirect_stdout(stream):
        printer(item)
    rows, tables, notes = [], [], []
    for line in stream.getvalue().replace("**", "").splitlines()+[""]:
        if line.startswith("|"):
            parts = [x.strip() for x in line[1:].removesuffix("|").split("|")]
            if not all(re.fullmatch(":?-+:?", x) for x in parts):
                rows.append([e(x) for x in parts])
            continue
        if rows:
            tables.append(table(rows[0], rows[1:]))
            rows = []
        if line.strip().startswith("-"):
            notes.append(f"<p>{e(line.strip(' -'))}</p>")
    return "".join(tables) or "<p>没有可显示的原表</p>", "".join(notes)


def original(p):
    source = p
    if p["bad"] or p["order"]["stale"]:
        source = dict(p, order=dict(p["order"], bought=None))
    printer = sp.print_spx if p["kind"] == "sp" else idx.print_drawdown
    return printed_report(printer, source)[0]


def title(p, label):
    return f'<div class="between"><h2>{label}</h2><small>{p["label"]}</small></div>'


def units(p, t):
    o = p["order"]
    if not o["active"]:
        return "—", "仅演示"
    if o["stale"]:
        return "—", "待核验"
    if p["bad"]:
        return f'— / {c.unit_text(o["due"][t])}', "待核验"
    due, count = o["due"][t], o["bought"].get(t, 0)
    gap = o["short"][t]
    return f"{c.unit_text(count)} / {c.unit_text(due)}", f"差 {c.unit_text(gap)} 份" if gap else "买齐了"


def state(p, t):
    v = p["tiers"][t]
    if not p["order"]["active"]:
        return "仅演示"
    if not v["hit"]:
        return "未触发"
    if not v["below"]:
        return "盘中涨回" if p["order"]["due"][t] else "涨回，先不补"
    if not p["order"]["due"][t]:
        return "刹车" if p["kind"] == "sp" else "0 倍"
    return units(p, t)[1].replace("差 ", "还差 ")


def plot(p, full, long):
    data = p["curve"] if long else p["curve"][-p["window"]:]
    tiers = p["tiers"]
    depth = max(max(tiers), math.ceil(max(v for _, v in data)/5)*5)
    focus = max((t for t, row in tiers.items() if row["below"]), default=0)
    guides, levels = "", ""
    for t in [0]+list(tiers):
        cls = "top" if not t else "focus" if t == focus else "" if tiers[t]["hit"] else "future"
        y = f'--y:{100*t/depth:.3f}%'
        label = f"−{t:g}%" if t else "0%"
        guides += f'<div class="guide {cls}" data-t="{label}" style="{y}"></div>'
        text = (f'<b>跌 {t:g}%</b><span>{tiers[t]["level"]:,.0f} 点</span><em>{state(p,t)}</em>'
                if t else "一年最高")
        levels += f'<div class="level {cls}" style="{y}">{text}</div>'
    last = max(1, len(data)-1)
    hits = {v["hit"] for v in tiers.values()}
    points, coords, marks, months = [], [], [], {}
    for i, (day, v) in enumerate(data):
        x, y = i/last*100, v/depth*100
        coords.append(f"{10*x:.2f},{4*y:.2f}")
        points.append([c.show_day(day), round(v, 5), sum(v+c.EPS*100 >= t for t in tiers)])
        if day in hits:
            marks.append(f'<i class="hit" title="{c.show_day(day)}" style="--x:{x:.3f}%;--y:{y:.3f}%"></i>')
        if i or len(data) == len(p["curve"]) or p["curve"][-len(data)-1][0][:6] != day[:6]:
            months.setdefault(day[:6], x)
    ticks, prev = "", -22
    for month, pos in months.items():
        if pos-prev < 19 or (pos > 88 and prev > 68):
            continue
        label = f"{month[:4]}.{month[4:]}" if long or not ticks else f"{int(month[4:])} 月"
        align = "transform:none" if pos < 10 else "transform:translateX(-100%)" if pos > 90 else ""
        ticks += f'<span class="tick" style="left:{pos:.3f}%;{align}">{label}</span>'
        prev = pos
    key = f'g{p["id"]}{int(full)}{int(long)}'
    xy = " ".join(coords)
    label = e(p.get("live") or "现在")
    tail = [v for _,v in data[-max(2,len(data)//6):]]
    above = "above" if max(tail)-data[-1][1] > data[-1][1]-min(tail) else ""
    hollow = "hollow" if p.get("live") else ""
    hidden = "hidden" if long else ""
    return f"""<div class="plotgrid" {hidden}>
<div class="plot" tabindex="0" aria-label="跌幅走势，左右键查看交易日" data-points='{json.dumps(points,separators=(',',':'))}'>
{guides}<svg class="graph" viewBox="0 0 1000 400" preserveAspectRatio="none" aria-hidden="true">
<defs><linearGradient id="{key}" x1="0" y1="0" x2="0" y2="1"><stop stop-color="var(--orange)" stop-opacity=".03"/><stop offset="1" stop-color="var(--orange)" stop-opacity=".35"/></linearGradient></defs>
<g class="trace"><polyline fill="url(#{key})" points="0,0 {xy} 1000,0"/><polyline class="trend" points="{xy}"/></g></svg>
{ticks}{''.join(marks)}<i class="snow {hollow}" style="--y:{y}%"></i><span class="now {above}" style="--y:{y}%">{label}</span>
<i class="cursor" hidden></i><div class="tip" aria-live="polite" hidden></div></div>
<div class="levels">{levels}</div></div>"""


def chart(items, full=False):
    picker = ""
    if not full:
        options = "".join(f'<option value="{p["id"]}">{e(p["name"])}</option>' for p in items)
        picker = f'<select aria-label="选择指数" id="picker">{options}</select>'
    cls = "full" if full else "wide"
    html = f"""<article class="card chart {cls}"><div class="between"><h2>比一年最高低了多少</h2>
<div class="tools interactive">{picker}<div class="switch"><button aria-pressed="true">1 年</button><button aria-pressed="false">全部</button></div></div></div>"""
    for p in items:
        group = "" if full else p["group"]
        html += f'<div class="series" {group}>'
        if p.get("error"):
            html += f'<h2>{p["label"]}</h2>读数取不到</div>'
            continue
        nxt = next((v for v in p["tiers"].values() if not v["hit"]), None)
        note = f'下一档 {nxt["level"]:,.0f} 点，还要再跌 {nxt["distance"]:.1%}' if nxt else "各档都已触发过"
        basis = "含分红" if p["rule"].get("total_return_index") else "价格指数"
        html += f"""<div class="reading"><div class="big">低 <b>{p['drop']:.1%}</b></div><small>{note}</small></div>
{plot(p,full,False)}{plot(p,full,True)}
<div class="between plotfoot"><small>{p['label']} · {c.show_day(p['date'])} · {basis} · 圆圈标出本轮触发日</small>
{fold(p['original'],'档位和读数原表')}</div></div>"""
    return html+"</article>"


def ring(p):
    o, book = p["order"], p["book"]
    uncertain = p["bad"] or o["stale"] or not o["active"]
    total = o["total"]
    bought = sum(min(c.quantity(d), c.quantity(book["bought"].get(t, 0))) for t, d in o["due"].items())
    empty = "仅演示" if not o["active"] else "待核验" if uncertain else "没到档" if not any(v["hit"] for v in p["tiers"].values()) else (
        "刹车，不买" if p.get("braked") else "0 倍，不买" if not p["times"] else "已涨回")
    dashed = 'stroke-dasharray="5 5"' if uncertain else ""
    arc, label = "", f'<b class="emptytext">{empty}</b>'
    if total and not uncertain:
        pair = f"{c.unit_text(bought)} / {c.unit_text(total)}"
        label = (f'<b class="long">{pair}</b>' if len(pair) > 9 else f'<b>{pair}</b>') + "份"
        arc = f'<circle class="arc" cx="55" cy="55" r="49" pathLength="100" stroke="var(--gold)" stroke-dasharray="100" stroke-dashoffset="{100-100*float(bought/c.quantity(total))}" stroke-linecap="round"/>'
    a = "—" if uncertain else f"{c.unit_text(bought)}"
    b = "—" if o["stale"] else f"{c.unit_text(total)}"
    limit = "—" if uncertain or o["units"] is None else c.unit_text(o["units"])
    foot = p["decision"]
    if p["status"] == "买":
        foot = fresh(p["dated"]+(f'，还差 {c.unit_text(o["rest"])} 份' if o["rest"] else "，就买齐了"))
    return f"""{title(p,'本轮份数')}<div class="ring"><svg viewBox="0 0 110 110" aria-hidden="true">
<circle cx="55" cy="55" r="49" {dashed}/>{arc}</svg><div>{label}</div></div>
<div class="facts"><div>已买<b>{a}</b></div><div>该有<b>{b}</b></div><div class="live">今天最多<b>{limit}</b></div></div>
<div class="footline">{foot}</div>{fold(p['original'])}"""


def parts(p):
    o, rows, bars = p["order"], [], ""
    for t, v in p["tiers"].items():
        due = o["due"][t]
        known = o["active"] and due and not (o["stale"] or p["bad"])
        fill = min(100, float(c.quantity(p["book"]["bought"].get(t, 0))*100/c.quantity(due))) if known else 0
        cls = "empty reached" if not known and v["hit"] else "empty" if not known else "gap" if fill < 100 else ""
        bars += f'<i class="{cls}" style="flex:{t};--filled:{fill}%"></i>'
        rows.append([f"跌 {t:g}%", f'{v["level"]:,.0f}', units(p,t)[0] if due else "—", state(p,t)])
    if o["monthly"] and not o["stale"]:
        rows.append(["月度", "—", *units(p, c.MONTHLY)])
    return (title(p, "各档份数")+'<small>实心已买，雾蓝斜线还差</small><div class="parts">'+bars+'</div>'
            +table(["档位", "点位", "已买 / 该有", "状态"], rows, True)+fold(p["original"]))


def ledger_card(p):
    book, o = p["book"], p["order"]
    text = title(p, "账本里数进去的")+("<p>"+e(book["missing"])+"</p>" if book["missing"] else "")
    for n, reason in book["errors"]+book["warnings"]:
        text += f'<p>第 {n} 行 · {e(reason)}</p>'
    if book["rows"]:
        rows = [[c.show_day(d), c.tier_name(t), "—" if o["stale"] else f"{c.unit_text(u)} 份", status]
                for n,d,t,u,status in book["rows"]]
        text += table(["下单日期","档位","份数","状态"], rows, True)
        if not p["bad"] and not o["stale"] and any(c.quantity(u) > c.quantity(o["due"].get(t,0)) for t,u in book["bought"].items()):
            text += "<small>圆环按每档该有的份数封顶，多买的不抵其他档。</small>"
        if book["errors"]:
            return text+f'<div class="footline">还有 {len(book["errors"])} 行没读准，先不算总数</div>'
        text += f'<div class="footline">这一轮数进去 {len(rows)} 笔'
        if not o["stale"]:
            text += f'，共 {c.unit_text(sum(c.quantity(r[3]) for r in book["rows"]))} 份'
        text += "</div>"
    elif book["errors"]:
        text += f'<div class="footline">还有 {len(book["errors"])} 行没读准，先不算总数</div>'
    elif not book["missing"]:
        text += "<p>账本里这一轮没有它的记录</p>"
    return text


def gauge(p):
    scores = p["scores"]
    detail = f'全部历史 {scores[0]:.1f} · 近五年 {scores[1]:.1f}'
    if len(scores) > 2:
        detail += f' · 压力测试 {scores[2]:.1f} 和 {scores[3]:.1f}'
    text = f'<div class="gauge"><div class="between"><b>{p["label"]}　{min(scores):.1f} 分 · {p["times"]:g} 倍</b><small>{detail}</small></div>'
    rules = p["rule"]["multipliers"]
    positive = sorted({v for _,v in rules if v > 0})
    bounds = sorted({0,100} | {v for v, _ in rules if 0 < v < 100})
    # 相邻分界太近时保留色带比例，把分界和倍数成对移到下方。
    at_end = any(v == 100 for v, _ in rules)
    dense = at_end or any(hi-lo < 18 or len(f"{c.multiplier(lo, rules):g}") > 3
                          for lo, hi in zip(bounds, bounds[1:]))
    text += '<div class="rail dense">' if dense else '<div class="rail">'
    keys = []
    for i, (lo, hi) in enumerate(zip(bounds, bounds[1:])):
        times = c.multiplier(lo, rules)
        label = f"{times:g} 倍" if times else "不买"
        shade = (times-positive[0])/(positive[-1]-positive[0]) if times and len(positive)>1 else 0
        css = "colored" if times else ""
        if dense:
            keys.append(f'<span><b>{lo:g} 分起</b> {label}</span>')
            label = ""
        elif abs(min(scores)-(lo+hi)/2) < 7:
            css += " near"
        text += f'<span class="{css}" style="width:{hi-lo}%;--n:{i};--shade:{100*shade:.2f}%"><b>{label}</b></span>'
    if at_end:
        times = c.multiplier(100, rules)
        label = f"{times:g} 倍" if times else "不买"
        keys.append(f'<span><b>100 分</b> {label}</span>')
    for i,v in enumerate(sorted(set(scores))):
        cls = "" if i else "key"
        text += f'<i class="{cls}" style="left:{v}%"></i>'
    for v in ([0, 100] if dense else bounds):
        align = "transform:none" if not v else "transform:translateX(-100%)" if v == 100 else ""
        text += f'<em style="left:{v}%;{align}">{v:g}</em>'
    legend = '<div class="railKey">'+"".join(keys)+"</div>" if keys else ""
    return text+"</div>"+legend+"</div>"


def small_plot(data, today, line=None, stairs=False):
    values = [v for _, v in data]+[today]+([] if line is None else [line])+list(stairs or [])
    lo, hi = min(values), max(values)

    def y(v):
        return 95-90*(v-lo)/(hi-lo or 1)

    path = ""
    previous = None
    for i, (_, v) in enumerate(data):
        x = i/max(len(data)-1,1)*1000
        if stairs and previous == v and i != len(data)-1:
            continue
        if previous is None:
            path = f"M0 {y(v):.2f}"
        elif stairs:
            path += f"H{x:.1f}V{y(v):.2f}"
        else:
            path += f"L{x:.1f} {y(v):.2f}"
        previous = v
    extra = "" if line is None else f'<i class="guide brake" style="--y:{y(line)}%"></i>'
    ticks = ""
    if stairs:
        for value in sorted(set(stairs)):
            label = ("现在 " if value == today else "")+f"{value:g}%"
            ticks += f'<b class="step" style="top:{y(value)}%">{label}</b>'
    css = " stairs" if stairs else ""
    return f"""<div class="microplot{css}">{ticks}<i class="guide" style="--y:{y(today)}%"></i>{extra}
<svg class="graph" viewBox="0 0 1000 100" preserveAspectRatio="none" aria-hidden="true">
<path class="trace trend" d="{path}"/></svg>
<span class="tick" style="left:0;transform:none">{e(c.show_day(data[0][0]))}</span>
<span class="tick" style="left:100%">{e(c.show_day(data[-1][0]))}</span></div>"""


def histories(p):
    if p["kind"] == "sp":
        boundary = p["line"]
        if boundary is None:
            rank = int(len(p["history"])*p["rule"]["brake"]//100)
            if rank:
                boundary = sorted(x[2] for x in p["history"])[-rank]
        plot_html = small_plot([(m[0], m[2]) for m in p["history"]], p["cape"], boundary)
        note = f'刹车线 {boundary:.1f}' if boundary is not None else ""
        return f"""<article class="card micro wide">{title(p,'席勒市盈率 · 近 20 年')}
<p>历史上 {p['cheap']:.0f}% 的月份比现在贵 · 虚线 {p['cape']:.1f} · {note}</p>
{plot_html}{fold(p['original'])}</article>"""
    html = '<article class="card scaleCard"><h2>便宜度 · 粗线为最低读数</h2>'+gauge(p)
    html += '<p>分界点位按盈利、分红和国债不变估算</p>'
    html += table(["便宜度","约合点位"], [(f"{v:g} 分",f"{x:,.0f}") for v,x in p["marks"]], True)
    html += fold(p["original"])+"</article>"
    rule, latest = p["rule"], p["latest"]
    for key, values in p["values"].items():
        series = [(d,v) for d,v in zip(p["days"],values) if d >= rule["valuation_start"] and v is not None]
        note = ""
        if not idx.own_history(rule):
            note = f'历史用 {e(rule.get("valuation_note",rule["valuation_index"]))}，虚线用 {e(p["name"])} 自己的读数，两者可能接不上。'
        html += f"""<article class="card micro"><h2>历史上 {latest['full'][key]:.0f}% 的日子比现在贵</h2>
<small>{p['label']} · {idx.RULERS[key][0]} · 当前虚线 {latest['now'][key]:.2f}</small>
{small_plot(series,latest['now'][key])}<small>{note}</small>{fold(p['original'])}</article>"""
    return html


def industry(p):
    walk, rule = p["walk"], p["rule"]
    series = [(d,rule["weights"][level]) for d,level in zip(walk["days"],walk["path"])]
    tables, notes = printed_report(idx.print_position, p)
    marks = "".join(f"<p>到 {s:g} 分才{direction} {weight:g}% · 约 {point:,.0f} 点</p>"
                    for direction,weight,s,point in p["marks"])
    return f"""<article class="card wide">{title(p,'该持有满仓金额的 '+str(p['weight'])+'%')}
<p>便宜度 · 全部历史 {walk['full'][-1]:.1f} · 近五年 {walk['near'][-1]:.1f}</p>
{small_plot(series,p['weight'],stairs=rule["weights"])}{marks}
<small>换档要多跨 {rule.get('hysteresis',5):g} 分，清仓后回到 {rule.get('reentry',50):g} 分才重新开始。</small>
{fold(tables)}</article><article class="card"><h2>脚本原规则与注意事项</h2>{notes}</article>"""


def prepare(p, n, date, demo):
    p["id"] = f"item{n}"
    p["label"] = e(p["name"])+(" · 虚构" if demo else "")
    p["check"] = p["reason"]
    p["reading"] = c.show_day(p["date"]) if p["date"] else "日期待核验"
    p["detail"] = ""
    if p.get("error"):
        p["detail"] = "读数取不到"
    elif p["kind"] == "company":
        if p["price"]:
            p["reading"] += f' · {p["price"]:g} {p["currency"]}'
        if p["target"]:
            p["detail"] = f'研究价 {p["target"]:g} {p["currency"]}'
        if p["status"] == "不动":
            p["check"] = "到价再查原因"
    elif p["kind"] == "position":
        p["reading"] += f' · {p["price"]:,.0f} 点'
        p["detail"] = f'该持有 {p["weight"]:g}%'
    else:
        o = p["order"]
        p["original"] = original(p)
        p["reading"] += f' · 低 {p["drop"]:.1%}'
        stage = sum(bool(v["below"]) for v in p["tiers"].values())
        p["stage"] = f"第 {stage} 档" if stage else "没到档"
        p["detail"] = f'{p["stage"]} · 最低 {min(p["scores"]):.1f} 分 · {p["times"]:g} 倍'
        if p["kind"] == "sp":
            p["detail"] = f'席勒 {p["cape"]:.1f} · 便宜度 {p["cheap"]:.0f} · '+("刹车" if p["braked"] else "未刹车")
        if p["status"] == "买":
            p["check"] = "核对盘中点位和例外" if any("上次收盘" in x for x in p["notes"]) else "核对基本面和例外"
        elif p["status"] == "不动":
            p["check"] = "核对账本" if p["bad"] else "暂无待查项"
        if p["review"]:
            p["check"] += " · 很贵了，专门复核"
        if not o["stale"] and not p["bad"] and o["gap"]:
            p["detail"] += f' · 还差 {c.unit_text(o["gap"])} 份'
    p["action"] = f'买 {c.unit_text(p["order"]["units"])} 份' if p["status"] == "买" else p["status"]
    p["dated"] = date+"："+p["action"]
    p["decision"] = fresh(p["dated"]) if p["status"] == "买" else p["dated"]


def short_check(p):
    if p.get("invalid_rule") and not p.get("broken_file"):
        return "规则格式有误"
    if p.get("broken_file"):
        return "文件读不了"
    if p.get("error"):
        return "读数取不到"
    if p.get("stale") or p.get("order", {}).get("stale"):
        return "最近的收盘没取到"
    if "拿着几成" in p["check"]:
        return "现在拿着几成"
    return p["check"].rstrip("。")


def headline(items):
    buys = [p["name"]+" "+p["action"] for p in items if p["status"] == "买"]
    checks = [p for p in items if p["status"] == "待核验"]
    unknown = sum(p["status"] == "规则未覆盖" for p in items)
    if buys:
        return "今天要动手的："+"、".join(buys)+"。"+(f"另有 {len(checks)} 样待核验。" if checks else "")
    if checks:
        return "今天先不下单。还要查清："+"、".join(
            p["name"]+"（"+short_check(p)+"）"
            for p in checks)+"。"
    if unknown < len(items):
        return "今天不用动。"+(f"另有 {unknown} 样还没定规则。" if unknown else "")
    return "你还没有确认过的规则，下面只是演示。"


def tile(p):
    cls, mark, sym = {"买":("white","dot",""), "待核验":("yellow","","?"),
                      "不动":("","dash",""), "规则未覆盖":("uncovered","unknown","")}[p["status"]]
    long = "long" if p["status"] == "规则未覆盖" or len(p["action"]) > 6 else ""
    reading = re.sub(r"^\d{4}-(\d{2})-(\d{2})", lambda m: f"{int(m[1])} 月 {int(m[2])} 日", p["reading"])
    if p["kind"] == "drawdown" and not p.get("error"):
        reading = reading.split(" · ")[0]+(" 盘中" if p["today"] else " 收盘")
    check = p["check"]
    if p["status"] == "待核验" and p.get("order", {}).get("stale"):
        check = "缺最近收盘，查更新" if "收盘" in check else "核对行情日期"
    if p.get("error"):
        check = "文件读不了" if p.get("broken_file") else "核对规则和缓存"
    action = fresh(p["action"]) if p["status"] == "买" else p["action"]
    return f"""<a class="tile {cls}" href="#{p['id']}"><div class="between">{p['label']}<i class="mark {mark}">{sym}</i></div>
<small>{p['dated'].split('：')[0]}</small><strong class="{long}">{action}</strong>
<small>{e(reading)}<br><span aria-label="还要查什么">{e(check)}</span></small></a>"""


def overview(items, draws, sentence, date):
    buying = items and items[0]["status"] == "买"
    stats, lead = "", date
    text = e(sentence)
    multi = sum(p["status"] == "买" for p in items) > 1
    if buying:
        lead += fresh("，今天要动手的", " · 已过期")
        text = fresh("、".join(e(p["name"]) + ' <span class="keep">'+p["action"]+"</span>" for p in items if p["status"] == "买"))
        p = items[0]
        count = sum(x["status"] == "待核验" for x in items)
        down = '<svg class="icon" viewBox="0 0 24 24"><path d="m3 5 6 7 4-4 8 10m-6 0h6v-6"/></svg>'
        dial = '<svg class="icon" viewBox="0 0 24 24"><path d="M2 17a10 10 0 1 1 20 0M12 16l5-7"/><circle cx="12" cy="16" r="1"/></svg>'
        for icon, value, sub in [(down,p["stage"],f'还差 {c.unit_text(p["order"]["gap"])} 份'),
                                 (dial,f'{min(p["scores"]):.1f}',f'便宜度，按 {p["times"]:g} 倍'),
                                 ("?",f"另有 {count} 样","待核验")]:
            if (icon == "?" and not count) or (multi and icon != "?"):
                continue
            stats += f'<div class="metric"><i>{icon}</i><div><strong>{value}</strong><small>{sub}</small></div></div>'
        stats = '<div class="stats">'+stats+'</div>'
    cls = "long" if multi or len(sentence)>35 else ""
    out = f'<main id="overview"><div class="heads"><div><p class="eyebrow">{lead}</p><h1 class="{cls}">{text}</h1></div>{stats}</div><div class="grid">'
    if draws:
        first = next((p for p in draws if p["status"] == "买"), draws[0])
        draws = [first]+[p for p in draws if p is not first]
        for n,p in enumerate(draws):
            p["group"] = f'data-group="{p["id"]}"'+(" hidden" if n else "")
        out += chart(draws)
    if draws:
        out += '<div class="tiles">'+"".join(tile(p) for p in items[:4])+"</div>"
    extra = items[4:] if draws else items
    if extra:
        out += '<div class="tiles extra full">'+"".join(tile(p) for p in extra)+"</div>"

    def linked(fn, cls):
        result = ""
        for p in draws:
            content = title(p,"读数取不到") if p.get("error") else fn(p)
            result += f'<article class="card {cls}" {p["group"]}>{content}</article>'
        return result

    out += linked(ring,"green")+linked(parts,"")
    out += '<article class="card"><h2>还要查什么</h2>'
    for p in items:
        if p["status"] == "待核验":
            out += f'<div class="entry"><i>?</i><div>{p["label"]}<small>{e(p["check"])}</small></div></div>'
    out += f'<div class="entry"><i>✓</i><div>{REMINDER}</div></div><div class="footline">定投照旧，和这里分开算</div></article>'
    scales = [p for p in draws if p["kind"] == "drawdown" and not p.get("error")]
    if scales:
        out += '<article class="card wide scaleCard"><div class="between"><h2>便宜度</h2><small>历史上有多少日子比现在贵 · 粗线标出最低读数</small></div>'
        out += "".join(gauge(p) for p in scales)+fold("".join(p["original"] for p in scales))+"</article>"
    out += linked(ledger_card,"ledger")+'</div><div class="summary">'
    rows = [[f'<a href="#{p["id"]}">{p["label"]}</a>',e(p["reading"]),e(p["detail"]),p["decision"],e(p["check"])] for p in items]
    return out+fold(table(["品种","读数或现价（日期）","按规则","结论","还要查什么"],rows)+"<p>定投照旧，和上面分开算</p>","查看总览五列列表")+"</div></main>"


def detail(p):
    text = f'<section id="{p["id"]}" class="indexgroup"><div class="heads"><div><p class="eyebrow">{p["label"]} · {e(p["reading"])}</p><h1>{p["decision"]}</h1></div></div>'
    reason = fresh(e(p["reason"]), "") if p["status"] == "买" else e(p["reason"])
    text += f'<p>{e(p["detail"])}　{reason}</p>'
    if p.get("error") or p["kind"] == "company":
        return text+"</section>"
    if p["status"] == "买":
        order = p["order"]
        allocation = "、".join(f"{c.tier_name(t)} {c.unit_text(n)} 份" for t,n in order["today"].items() if n)
        text += "<p>"+fresh(allocation+"。"+REMINDER, "")+"</p>"
    notes = list(p["notes"])
    if p["kind"] == "drawdown":
        last = p["latest"]
        notes.append(f'只看价格低 {last["price_drop"]:.1%}，市盈率 {last["pe"]:.2f}，十年国债 {last["bond"]:.2f}%。')
        if p["today"]:
            close = p["close"]
            notes.append(f'最近收盘低 {close["view"]["drop"]:.1%}，{close["times"]:g} 倍。盘中低 {p["drop"]:.1%}，{last["times"]:g} 倍。')
        if p["rule"].get("monthly_extra"):
            notes.append("每月另买 · "+("待核验" if p["order"]["stale"] else "满足，和档位合用每天上限" if p["monthly_met"] else "现在不满足"))
    if p["kind"] == "sp":
        notes.append(f'席勒月表到 {p["source"][0][:4]}-{p["source"][0][4:6]}。')
        if p["braked"]:
            notes.append(f'便宜度低于 {p["rule"]["brake"]:g}，刹车。席勒低于约 {p["line"]:.1f} 时放开，约 {p["release"]:,.0f} 点。')
        if p["quarterly"] is not None:
            notes.append(f'季度定投 {p["quarterly"]:g} 倍。')
    if p.get("review"):
        notes.append("很贵了，专门复核一次要不要卖出手动买进的部分。复核不等于卖。")
    if p.get("order",{}).get("stale") and p["reason"] != p["order"]["stale"]:
        notes.append(p["order"]["stale"])
    text += '<div class="notes">'+"<br>".join(e(x) for x in notes)+'</div><div class="grid summary">'
    if p["kind"] == "position":
        text += industry(p)
    else:
        text += chart([p],True)+histories(p)
        for fn,cls in [(ring,"green"),(parts,""),(ledger_card,"ledger")]:
            text += f'<article class="card {cls}">{fn(p)}</article>'
    return text+"</div></section>"


def page(indices, companies, now, demo):
    date = f"{now.month} 月 {now.day} 日"
    items = indices+companies
    for n,p in enumerate(items):
        prepare(p,n,date,demo)
    items.sort(key=lambda p: ["买","待核验","不动","规则未覆盖"].index(p["status"]))
    sentence = headline(items)
    draws = [p for p in indices if p["kind"] in ("drawdown","sp")]
    header = asset("header.html").replace("@clock","虚构演示 · 固定北京时间" if demo else "北京时间").replace("@time",now.strftime("%Y-%m-%d %H:%M"))
    if any(p["status"] == "规则未覆盖" for p in indices):
        header += "<p>未确认的指数规则仅作演示，结论为规则未覆盖。</p>"
    header += "<noscript>脚本已关闭，无法检查过期时间。下列数字只代表生成时的情况。</noscript>"
    body = overview(items,draws,sentence,date)
    # 只有规则没有估值时，卡片跳到总览下的核对说明，不在公司页生成空稿。
    rule_only = "".join(detail(p) for p in companies if not p.get("drafts"))
    body = body.removesuffix("</main>")+rule_only+"</main>"
    body += '<main id="index">' + ("".join(detail(p) for p in indices) or "<p>没有指数规则</p>")+"</main>"
    from page.company import company_page
    body += company_page([p for p in items if p["kind"] == "company"],date)
    caption = "虚构演示" if demo else "本地看板"
    flag = "data-demo" if demo else ""
    return f"""<!doctype html>
<html lang="zh-CN" data-generated="{now:%Y-%m-%dT%H:%M}" {flag}><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>滚雪球 · {caption}</title><script>{asset('clock.js')}</script><style>{asset('style.css')}</style></head>
<body>{header}{body}<footer><span>滚雪球 · {caption}</span><span>不是投资建议</span></footer></div>
<script>{asset('calculate.js')}</script><script>{asset('page.js')}</script><script>{asset('company.js')}</script></body></html>
""", sentence
