"""按稿展示估值。图表来自 Python，试算写入单独的输出列。"""
import json
import math
from pathlib import Path

import bridge
import valuation as v
from page.render import e, fold, table


def load_draft(label, path, override=None):
    try:
        case = v.check(json.loads(path.read_text(encoding="utf-8-sig")), path.name)
        if override is not None:
            case = v.check(dict(case, price=override))
        result = v.valuation_result(case)
        return dict(label=label, result=result, supplied=override is not None)
    except (SystemExit, Exception) as exc:
        why = str(exc).removeprefix("停下了：") if isinstance(exc, SystemExit) else "请核对 UTF-8 编码、JSON 格式、字段和数字。"
        return dict(label=label, error=f"{path.name} 读不准。{why}")


def drafts(folder, override):
    def key(file):
        label = file.stem[3:]
        return ("甲乙丙丁".find(label[0]) if label and label[0] in "甲乙丙丁" else 4, label)
    return [load_draft(file.stem[3:],file,override) for file in sorted(folder.glob("估值_*.json"),key=key)]


def examples():
    root = Path(__file__).resolve().parents[1]/"examples"
    companies = []
    for name, files, target in [("青禾水壶", ["company_a","company_b"],15),("江湾银行",["bank"],None)]:
        docs = [load_draft(label,root/(file+".json")) for label,file in zip("甲乙",files)]
        case = docs[0]["result"]["case"]
        companies.append(dict(name=name,kind="company",drafts=docs,price=case["price"],target=target,
                              date=case["valuation_date"].replace("-",""),currency=case.get("currency","元"),
                              status="不动" if target else "规则未覆盖",
                              reason="现价高于研究价" if target else "没有现行规则"))
    return companies


def packed(obj):
    return e(json.dumps(obj,ensure_ascii=False,allow_nan=False,separators=(",",":")))


def money(x):
    return "—" if x is None else f"{x:,.2f}"


def pct(x):
    return "算不出" if x is None else f"{x:.1f}%"


def label_of(d):
    name = str(d["label"])
    return e(name if name.endswith("稿") else name+"稿")


def curve(result, target):
    case = result["case"]
    price, center = case["price"],result["center"]
    anchors = [price]+[x for x in (center,target) if x and x>0]
    pad = max(price*.18,(max(anchors)-min(anchors))*.25)
    lo = max(min(.01,min(anchors)),math.floor((min(anchors)-pad)*100)/100)
    hi = math.ceil((max(anchors)+pad)*100)/100
    prices = sorted(set([lo+(hi-lo)*i/60 for i in range(61)]+anchors))
    lines = [[v.implied_return(case,x,sc) for x in prices] for sc in
             [[s] for s in case["scenarios"]]+[None]]
    values = [a for line in lines for a in line if a is not None]+[case["required_return"]]
    bottom,top = math.floor(min(values))-1,math.ceil(max(values))+1
    top += (bottom-top)%4  # 五条横线，刻度都落在整数上
    return lo,hi,bottom,top,prices,lines


def price_plot(result, target, unit, stamp):
    case = result["case"]
    price,rate,annual,center = case["price"],case["required_return"],result["annual"],result["center"]
    lo,hi,bottom,top,prices,lines = curve(result,target)
    def x(p):
        return (p-lo)*100/(hi-lo)
    def y(a):
        return (top-a)*100/(top-bottom)
    paths,legend = "",'<span>加权</span>'
    for i,line in enumerate(lines):
        main = i == len(lines)-1
        dash = "" if main else ["2 4","7 3","12 4 2 4","1 3","10 3"][i%5]
        if not main:
            s = case["scenarios"][i]
            legend += f'<span class="keyline"><svg width="24" height="8" aria-hidden="true"><path d="M0 4H24" stroke="currentColor" stroke-width="2" stroke-dasharray="{dash}"/></svg>{e(s["name"])}（概率 {s["probability"]:g}%）</span>'
        cmd, path = "M",""
        for p,a in zip(prices,line):
            if a is None:
                cmd = "M"
                continue
            path += f"{cmd}{10*x(p):.3f},{4*y(a):.3f}"
            cmd = "L"
        cls = "trend" if main else "fine"
        paths += f'<path class="{cls}" stroke-dasharray="{dash}" d="{path}"/>'
    axis = ""
    for j in range(5):
        a = top-(top-bottom)*j/4
        # 门槛占纵轴两行。紧邻的普通刻度让位，避免把标签压到曲线上。
        if abs(25*j - y(rate)) >= 14:
            axis += f'<i class="guide" style="--y:{25*j}%"></i><span class="yaxis" style="--y:{25*j}%">{a:g}%</span>'
    for j in range(3):
        axis += f'<span class="tick" style="left:{50*j}%;transform:translateX(-{50*j}%)">{money(lo+(hi-lo)*j/2)}</span>'
    axis += f'<i class="guide top" style="--y:{y(rate)}%"></i><span class="hurdle" style="top:{y(rate)}%" aria-label="门槛 {rate:g}%">门槛<br>{rate:g}%</span>'
    axis += f'<i class="spotline" style="left:{x(price)}%"></i><b class="spot" style="left:clamp(48px,{x(price)}%,100% - 48px)">现价 {price:g}</b>'
    if lo <= center <= hi:
        axis += f'<i class="anchor" style="left:{x(center)}%;top:{y(rate)}%"></i>'
    visibility = "hidden" if annual is None else ""
    pin = f'--x:{x(price)}%;--y:{y(annual) if annual is not None else 0}%'
    original_pin = f'<i class="pin originalPin" style="{pin}"></i>' if annual is not None else ""
    floor = max(lo,min(.01,price))
    tables = table(["买价","相当于加权价值的","加权年回报","最差情景的年回报"],
                   [(money(p),f"{ratio:.0%}",pct(a),pct(low)) for p,ratio,a,low in result["prices"]])
    tables += table(["要求回报"]+[e(s["name"]) for s in case["scenarios"]]+["加权"],
                    [[f"{r:g}%"]+[money(a) for a in vals]+[money(avg)] for r,vals,avg in result["rates"]])
    no_rate = "从最高永续增速再加 0.05 个百分点算到 60%，没有找到与买价对应的年回报。"
    explain = "长期年回报约 "+pct(annual) if annual is not None else "长期年回报算不出。" + no_rate
    reach = f"要到 {rate:g}%，得 {money(center)} {unit}以下。" if center > 0 else f"加权下来每股是 {money(center)} {unit}，什么价都到不了 {rate:g}%。"
    big = f"<b>{money(center)}</b> {unit}以下" if center > 0 else "<b>没有</b>"
    return f"""<article class="card price wide" data-no-rate="{no_rate}"><div class="between"><h2>买价和长期年回报</h2><small>现价 {price:g} {unit}（{stamp}）</small></div>
<div class="legend">{legend}</div><div class="return" data-scale="{packed([lo,hi,bottom,top])}">
{axis}<svg class="graph" viewBox="0 0 1000 400" preserveAspectRatio="none"><g class="trace">{paths}</g></svg>
<i class="pin" {visibility} style="{pin}"></i>{original_pin}</div>
<div class="control interactive">买价<input type="range" aria-label="拖动买价" min="{floor}" max="{hi}" step="any" value="{price:.10g}">
<input type="number" aria-label="填写买价" min="{floor}" max="{hi}" step="any" value="{price:.10g}">{unit}<output>{pct(annual)}</output></div>
<p>{price:g} {unit}买，{explain}{"；" if annual is not None else ""}{reach}</p>
{fold(tables,"买价和要求回报原表")}</article>
<article class="card target"><h2>到 {rate:g}% 的买价</h2>
<svg class="symbol" viewBox="0 0 120 120" aria-hidden="true"><g fill="none" stroke="currentColor" stroke-width="3"><circle cx="60" cy="60" r="53"/><circle cx="60" cy="60" r="34"/><circle cx="60" cy="60" r="15"/><path d="M60 60L113 7M91 7H113V29"/></g></svg>
<div class="big">{big}</div>
<div class="footline">情景区间 {money(result['worst'])} 至 {money(result['best'])} {unit}</div></article>"""


def scenes(result,unit):
    case, rows = result["case"],result["scenarios"]
    bank = case["model"]=="bank"
    keys = ["explicit","terminal"] if bank else ["explicit","fade","terminal","assets"]
    labels = ["未来分红的现值","期末净资产价值的现值"] if bank else [f'前 {case["years"]} 年',"过渡期","永续期","净金融资产"]
    sums = [sum(min(0,x) for x in row["parts"].values()) for row in rows]
    low = min(sums)
    high = max([case["price"]]+[sum(max(0,x) for x in row["parts"].values()) for row in rows])
    def pos(a):
        return (a-low)*100/(high-low)
    text = f'<article class="card scenes"><h2>几种情景 · 每股价值</h2><small>实线为现价 {case["price"]:g} {unit}</small>'
    text += '<div class="swatches">'+"".join(f'<span class="part{j}">{name}</span>' for j,name in enumerate(labels))+"</div>"
    raw = []
    for row in rows:
        sc,parts = row["scenario"],row["parts"]
        name,prob,story = e(sc["name"]),f'{sc["probability"]:g}%',e(sc.get("story",""))
        raw.append([name,prob,money(row["value"])]+[money(parts[k]) for k in keys]+[pct(row["annual"]),story])
        text += f'<div class="scene"><div class="between"><b>{name}（概率 {prob}）</b><b>{money(row["value"])} {unit}</b></div>'
        text += f'<div class="stack" style="--spot:{pos(case["price"])}%;--zero:{pos(0)}%">'
        left = right = 0
        for j,key in enumerate(keys):
            amount = parts[key]
            offset = right if amount >= 0 else left+amount
            left += min(0,amount)
            right += max(0,amount)
            text += f'<i class="part{j}" title="{labels[j]} {money(amount)}" style="--n:{j};left:{pos(offset)}%;width:{abs(amount)*100/(high-low)}%"></i>'
        text += "</div>"+f'<small>{story}</small></div>'
    return text+fold(table(["情景","概率","每股价值"]+labels+["按现价买的年回报","说明"],raw))+"</article>"


def signed(value):
    return "—" if value is None else f"{value:+,.2f}"


def bars(values, maximum):
    marks = ""
    for j,value in enumerate(values):
        if value is None:
            continue
        side = "left" if value >= 0 else "right"
        width = abs(value)*50/(maximum or 1)
        marks += f'<i class="{side}" style="--n:{j};{side}:50%;width:{width}%;top:{j*8}px"></i>'
    return '<div class="bars diverge">'+marks+'</div>'


def sensitivity(result,unit):
    rows = result["sensitivity"]
    scale = max(abs(x or 0) for r in rows for x in (r[3],r[6]))
    text = f'<article class="card sens wide"><h2>每个假设值多少钱</h2><small>每行挪的幅度不一样 · 每股变化（{unit}）</small>'
    raw = []
    for label,lo,a,da,hi,b,db in rows:
        raw.append([label,lo,money(a),signed(da),hi,money(b),signed(db)])
        text += f"""<div class="sensitivity"><b>{label}</b><div><div class="diff"><span>{lo}　{signed(da)}</span><span>{hi}　{signed(db)}</span></div>
{bars([da,db],scale)}</div></div>"""
    return text+fold(table(["假设","往差里挪","每股价值","差","往好里挪","每股价值","差"],raw))+"</article>"


def comparison(docs):
    a,b = docs[:2]
    names = label_of(a)+" → "+label_of(b)
    head = f'<article class="card full bridge"><div class="between"><h2>两份估值差在哪</h2><b>{names}</b></div>'
    if "error" in a or "error" in b:
        return head+"<p>有估值稿读不了，暂时没法比。</p></article>"
    first,second = a["result"]["case"],b["result"]["case"]
    if first.get("currency","元") != second.get("currency","元"):
        return head+"<p>两稿币种不同，暂时没法比。</p></article>"
    try:
        r = bridge.bridge_result(first,second,first["required_return"])
    except (SystemExit,Exception) as exc:
        why = str(exc).removeprefix("停下了：") if isinstance(exc,SystemExit) else "两稿没法比，请核对两份估值里的数。"
        return head+"<p>"+e(why)+"</p></article>"
    if r["offset"]:
        why = "总数接近，是几处分歧互相抵消的结果，不能当成互相印证。"
    elif r["near"]:
        why = "总数接近，各组的差别也都不大。再问一句：两边是不是共用了同一份材料、同一个假设？"
    else:
        why = f'差别最大的一组是“{r["big"][0]}”（单独换 {signed(r["big"][1])}），先去查它的依据。'
    text = head+f'<p>{why}</p><p>统一用 {r["rate"]:g}% 的要求回报，{money(r["start"])} → {money(r["end"])} {e(first.get("currency","元"))}，差 {signed(r["difference"])}。</p>'
    if r["originals"]:
        text += "<small>两份原稿的要求回报不同。这里只比较同一要求回报下的价值。</small>"
    scale = max(abs(step[2]) for step in r["steps"])
    rows = []
    for (label,total,diff),(_,alone) in zip(r["steps"],r["alone"]):
        rows.append([label,money(total),signed(diff),signed(alone)])
        text += f'<div class="bridgeRow"><span>{label}</span>{bars([diff],scale)}<b>{signed(diff)}　→　{money(total)}</b></div>'
    return text+fold(table(["替换项","换到这里值","这一步的变化","只换这一组的变化"],rows))+"</article>"


# 各项幅度为 sensitivity 的三倍。边界取所有情景、所有年份的交集。
GENERAL = [("每年收入增速","revenue_growth",3,-99.999,None),("净利率","net_margin",3,None,None),
           ("现金转化率","cash_conversion",30,None,None),("过渡期长度","fade_years",15,0,60)]
BANK = [("净资产回报率","roe",3,None,None),("分红率","payout",15,0,100),
        ("永续净资产回报率","terminal_roe",3,None,None)]
SHARED = [("永续增速","terminal_growth",1.5,-99.999,20),("要求回报","required_return",3,1,None)]


def controls(case):
    base = next((s for s in case["scenarios"] if "基准" in s["name"]),case["scenarios"][len(case["scenarios"])//2])
    specs = BANK if case["model"]=="bank" else GENERAL
    for label,key,width,minimum,maximum in specs+SHARED:
        sources = [case] if key=="required_return" else case["scenarios"]
        values = [v.at(s[key],i) for s in sources for i in range(case["years"])]
        original = case[key] if key=="required_return" else base[key]
        lo = -width if minimum is None else max(-width,minimum-min(values))
        hi = width if maximum is None else min(width,maximum-max(values))
        suffix = "年" if key=="fade_years" else "个百分点"
        yield dict(label=label,key=key,base=v.at(original,0),lo=lo,hi=hi,width=width,
                   unit=suffix,scenario="全部" if key=="required_return" else e(base["name"]),
                   year="首年" if isinstance(original,list) else "")


def answers(case,price):
    rate = case["required_return"]
    return [v.expected(case,rate),v.implied_return(case,price)]+[v.value(case,s,rate) for s in case["scenarios"]]


def checks(case):
    tests = []
    for ctrl in controls(case):
        key = ctrl["key"]
        for bound in [ctrl["lo"],ctrl["hi"]]:
            for delta in [bound, bound/2 if key!="fade_years" else int(bound/2)]:
                new = dict(case,required_return=case[key]+delta) if key=="required_return" else v.shifted(case,key,delta)
                price = case["price"]*(1+len(tests)/100)
                tests.append([{key:delta},price,answers(new,price)])
    return tests


def trial(result,unit):
    case = result["case"]
    inputs = ""
    for ctrl in controls(case):
        label,key,base = ctrl["label"],ctrl["key"],ctrl["base"]
        step = 1 if ctrl["width"]>=15 else .1
        suffix = "年" if key=="fade_years" else "%"
        # 滑杆的两头向零取到整格，格子才对得上 0；填数用原来的界限。
        low,high = [math.trunc(round(ctrl[k]/step,6))*step for k in ("lo","hi")]
        inputs += f"""<div class="adjust" data-key="{key}" data-base="{base}" data-width="{ctrl['width']}">
<div class="between"><b>{label}</b><small>{ctrl['scenario']}{ctrl['year']} {base:g}{suffix} → <span>{base:g}</span>{suffix}</small></div>
<div class="control"><input type="range" min="{low:g}" max="{high:g}" step="{step}" value="0" aria-label="调整{label}"><input type="number" min="{ctrl['lo']}" max="{ctrl['hi']}" step="any" value="0" aria-label="填写{label}变化量">{ctrl['unit']}</div></div>"""
    rows = [["每股价值",money(result["center"])],["按现价买的长期年回报",pct(result["annual"])]]
    rows += [[e(r["scenario"]["name"]),money(r["value"])] for r in result["scenarios"]]
    table_html = table(["每股（"+unit+"）","估值稿","试算"],[[name,val,val] for name,val in rows])
    return f"""<article class="card trial full"><noscript>要打开网页脚本才能试算</noscript>
<div class="interactive"><div class="between"><h2>试着改假设</h2><button type="button">恢复原样</button></div>
<div class="trialgrid"><div>{inputs}</div><div class="results"><b>这是试算，没有改你的估值稿</b>
<p>所有情景一起挪，逐年数字每年都挪相同幅度。</p>{table_html}<p role="status"></p></div></div></div></article>"""


def draft_html(doc,target,today):
    if doc.get("error"):
        return '<article class="card">'+e(doc["error"])+'</article>'
    r = doc["result"]
    case = r["case"]
    unit = e(case.get("currency","元"))
    stamp = "你给的，"+today if doc["supplied"] else e(case.get("valuation_date") or "日期没写")
    warnings = "".join("<p>"+e(w)+"</p>" for w in r["warnings"])
    if warnings:
        warnings = '<aside class="audit"><b>自查提醒</b>'+warnings+'</aside>'
    # 页面只带重算需要的数字，研究笔记等自由文本不交给脚本。
    keys = v.BANK if case["model"]=="bank" else v.GENERAL
    data = {k:case[k] for k in ("model","price","required_return","years","first_cash_in_years",
                                "first_year_share","shares","net_financial_assets","bvps") if k in case}
    if case["model"]=="general":
        data["last_year"] = dict(revenue=case["last_year"]["revenue"])
    data["scenarios"] = [{k:sc[k] for k in keys+("probability",)} for sc in case["scenarios"]]
    return f"""<div class="manuscript" data-case="{packed(data)}" data-tests="{packed(checks(case))}">
{warnings}<p class="mismatch" hidden>网页试算与估值脚本不一致，已停用滑杆和填数。下方仍为估值稿的原数。</p>
<div class="grid">{price_plot(r,target,unit,stamp)}{scenes(r,unit)}{sensitivity(r,unit)}{trial(r,unit)}</div></div>"""


def company_page(companies,date):
    docs = [p for p in companies if p.get("drafts")]
    html = '<main id="company">'
    if not docs:
        html += "<p>还没有写好估值的公司。想研究一家，对 AI 说‘帮我研究某某公司’</p>"
    if len(docs)>1:
        options = "".join(f'<option value="{p["id"]}">{p["label"]}</option>' for p in docs)
        html += f'<label class="interactive companyChoice">选择公司　<select id="firms">{options}</select></label>'
    for p in docs:
        drafts_list = p["drafts"]
        html += f'<section id="{p["id"]}" class="firm"><div class="heads"><h1>{p["label"]}</h1><span>{p["decision"]} · {e(p["reason"])}</span></div>'
        summaries,buttons = [],[]
        for doc in drafts_list:
            r = doc.get("result")
            val = money(r["center"])+" "+e(r["case"].get("currency","元")) if r else "读不了"
            summaries.append(label_of(doc)+" "+val)
            buttons.append(f'<button type="button">{label_of(doc)}</button>')
        html += '<div class="between draftHead"><b>'+"　·　".join(summaries)+'</b>'
        if len(buttons)>1:
            html += '<div class="switch interactive">'+"".join(buttons)+'</div>'
        html += "</div>"
        for doc in drafts_list:
            try:
                text = draft_html(doc,p["target"],date)
            except (Exception,SystemExit):
                text = "<p>估值图生成不了，请核对情景和输入范围。</p>"
            html += f'<div class="draft"><b class="draft-name">{label_of(doc)}</b>{text}</div>'
        if len(drafts_list)>1:
            html += comparison(drafts_list)
        for doc in drafts_list:
            if doc.get("result") and not doc["result"]["warnings"]:
                html += f'<p class="notes">{label_of(doc)} · 没有触发自动提醒。这不代表没错，再对着 方法论/07_复核清单.md 查一遍。</p>'
        html += "</section>"
    return html+"</main>"
