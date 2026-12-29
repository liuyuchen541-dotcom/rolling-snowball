# -*- coding: utf-8 -*-
"""几个脚本共用的部分：取数、缓存、分档、便宜度。只用 Python 标准库，不单独运行。

数据来自中证指数公司、东方财富、腾讯等网站自己用的公开接口，没有官方保证，随时会变。
取到的数据缓存在 tools/data/（不进 git）；取不到时用上一次的缓存并提示，绝不用编的数顶替。
"""
import argparse
import bisect
import concurrent.futures
import contextlib
import datetime as dt
from decimal import Decimal
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
MINE = os.path.normpath(os.path.join(HERE, "..", "我的"))
EXAMPLE_RULES = os.path.join(HERE, "example_rules.json")
WINDOW = 243            # 一年的交易日数
RECENT = 1215           # 最近五年的交易日数
EPS = 1e-9              # 刚好跌到档位时，小数会差一点点，留一个极小的容差
FRESH_SECONDS = 1800    # 半小时内取过的数据直接用缓存，少打扰数据源
PART_SECONDS = 86400    # 没取完的历史，已经取到的几段留一天，再跑时接着取
CSINDEX_TURNS = threading.Semaphore(2)   # 中证官网同时问得太多会卡住，最多两路一起取
LIVE_MAX_MOVE = 0.21    # 盘中一天变动超过这个就当成数据出错
LIVE_MAX_LAG = 20       # 开市时，点位比现在旧了 20 分钟以上就不用（午休不算）
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
BEIJING = dt.timezone(dt.timedelta(hours=8))
_memory = {}            # 一次运行里取过的数据


def setup_output():
    """让中文在 Windows 的命令行里也能正常显示。"""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")


def split_list(values):
    """命令行里的一串值，用空格、逗号、顿号分开都认：["14,15", "16"] -> ["14", "15", "16"]。"""
    return [x for x in re.split(r"[\s,，、]+", " ".join(values or [])) if x]


def zero_or_more(text):
    """命令行里的份数：0 或正数。负数会把每天的上限算多，不收。"""
    try:
        x = float(text)
    except ValueError:
        x = -1
    if not 0 <= x < float("inf"):
        raise argparse.ArgumentTypeError(f"要写 0 或正数，写的是 {text}")
    return x


def above_zero(text):
    """命令行里的金额、市盈率：要比 0 大。"""
    x = zero_or_more(text)
    if not x:
        raise argparse.ArgumentTypeError(f"要比 0 大，写的是 {text}")
    return x


def whole_percent(rate, where):
    """比例写成 0.1 的，多半是想写 10%。"""
    if rate < 1:
        stop(f"{where}写的是 {rate:g}。所有比例都写百分数：10% 写成 10。")
    return rate


def stop(message):
    raise SystemExit("停下了：" + message)


def beijing_now():
    return dt.datetime.now(BEIJING)


def show_day(day):
    """20261225 → 2026-12-25；本来就带横线的原样返回。"""
    return day if "-" in day else f"{day[:4]}-{day[4:6]}-{day[6:]}"


# ---------------------------------------------------------------- 取数

def http_get(url, referer=None, timeout=20, tries=3):
    """返回字节。urllib 连不上时改用系统自带的 curl 再试一次（有些电脑的 Python 缺证书）。"""
    headers = {"User-Agent": UA}
    if referer:
        headers["Referer"] = referer
    last = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
                return r.read()
        except Exception as exc:  # 网络抖动、超时、返回截断都重试
            if getattr(exc, "code", None) in (403, 429):   # 网站嫌取得太多，接着敲只会被关得更久
                raise
            last = exc
            if i + 1 < tries:
                time.sleep(1.5)
    try:
        cmd = ["curl.exe" if os.name == "nt" else "curl", "-fsSL", "--max-time", str(timeout), "-A", UA]
        if referer:
            cmd += ["-e", referer]
        return subprocess.run(cmd + [url], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=timeout + 5, check=True).stdout
    except Exception:
        raise last


def get_json(url, referer=None, **kw):
    return json.loads(http_get(url, referer, **kw).decode("utf-8", "replace"))


def clean(rows):
    """中证接口在假期会补一行抄自相邻交易日的数据，去掉。rows: [(日期, 收盘, 市盈率)]。"""
    out = []
    for row in rows:
        day = dt.date(int(row[0][:4]), int(row[0][4:6]), int(row[0][6:]))
        if day.weekday() >= 5 or row[0][4:] == "0101":
            continue
        if out and tuple(row[1:]) == tuple(out[-1][1:]):
            continue
        out.append(row)
    return out


def csindex(code, since):
    """中证指数官方日线，从 since（YYYYMMDD）到今天：[[日期, 收盘, 滚动市盈率或 None]]。每五年取一段；
    已经过完的那几段，取到一段存一段，中途断了，一天以内再跑会接着取，全部取完再清掉。"""
    today = beijing_now().strftime("%Y%m%d")
    rows, parts = {}, []
    for year in range(int(since[:4]), int(today[:4]) + 1, 5):
        begin, end = max(since, f"{year}0101"), min(f"{year + 4}1231", today)
        name, done = f"{code}_{begin}_{end}.part", end < today
        part = read_cache(name, PART_SECONDS) if done else None
        if part is None:
            url = ("https://www.csindex.com.cn/csindex-home/perf/index-perf"
                   f"?indexCode={code}&startDate={begin}&endDate={end}")
            with CSINDEX_TURNS:
                got = get_json(url, "https://www.csindex.com.cn/").get("data") or []
            part = [[r["tradeDate"], r["close"], r.get("peg")] for r in got if r.get("close")]
            if done and part:
                write_cache(name, part)
        if done and part:
            parts.append(name)
        rows.update({r[0]: r for r in part})
    for name in parts:
        with contextlib.suppress(OSError):
            os.remove(os.path.join(DATA, name))
    return sorted(rows.values())


def cgb10y(since):
    """中国十年期国债收益率，从 since 到今天：[[日期, 百分数]]。接口按日期从新到旧分页。"""
    out = {}
    for page in range(1, 25):
        url = ("https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPTA_WEB_TREASURYYIELD"
               "&columns=SOLAR_DATE,EMM00166466&sortColumns=SOLAR_DATE&sortTypes=-1"
               f"&pageSize=500&pageNumber={page}")
        rows = (get_json(url, "https://data.eastmoney.com/").get("result") or {}).get("data") or []
        for r in rows:
            day = r["SOLAR_DATE"][:10].replace("-", "")
            if day >= since and r.get("EMM00166466") is not None:
                out[day] = [day, r["EMM00166466"]]
        if not rows or rows[-1]["SOLAR_DATE"][:10].replace("-", "") <= since:
            break
    return sorted(out.values())


def longest_gap(days):
    """相邻两天最多隔了几天，以及隔开之后的那一天。"""
    parsed = [dt.date(int(d[:4]), int(d[4:6]), int(d[6:8])) for d in (x.replace("-", "") for x in days)]
    return max((((b - a).days, show_day(days[i + 1])) for i, (a, b) in enumerate(zip(parsed, parsed[1:]))), default=(0, ""))


def read_cache(name, keep=None):
    """读缓存。keep 是最多用几秒以前存的，不写就不管多旧。读不到、太旧，返回 None。"""
    path = os.path.join(DATA, name)
    try:
        if keep and time.time() - os.path.getmtime(path) > keep:
            return None
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def write_cache(name, value):
    """先写临时文件再替换，中途断掉也不会留下半个文件。"""
    os.makedirs(DATA, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=DATA, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(value, fh, ensure_ascii=False)
        os.replace(tmp, os.path.join(DATA, name))
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def merge(old, new):
    """把新取的一段接到旧缓存后面。重叠的日子点位对不上，说明数据源改过历史，返回 None，由调用的人整段重取。"""
    before = {r[0]: r for r in old}
    same = [r for r in new if r[0] in before]
    if not same or any(abs(r[1] / before[r[0]][1] - 1) > 1e-4 for r in same if before[r[0]][1]):
        return None
    before.update({r[0]: r for r in new})
    return sorted(before.values())


def history(name, fetch, start, offline=False, tidy=None):
    """取一段历史并缓存。fetch(起始日) 返回按日期排好的 [[日期, 数, …]]。
    有缓存时只取最近一小段接上去，每 30 天整段重取一次；取不到就用旧缓存。返回 (行, 提示或 None)。"""
    if name in _memory:
        return _memory[name]
    tidy = tidy or (lambda rows: rows)
    today = beijing_now().strftime("%Y%m%d")
    cache = read_cache(name)
    if cache and cache.get("start", "9") > start:   # 这次要的历史比缓存更早，整段重取
        cache = None if not offline else cache
    rows, note = (cache["rows"] if cache else None), None
    fresh = cache and time.time() - os.path.getmtime(os.path.join(DATA, name)) < FRESH_SECONDS
    if offline and not cache:
        stop(f"没有 {name} 的缓存，先联网运行一次。")
    if not offline and not fresh:
        try:
            new, full = None, cache["full"] if cache else today
            age = (dt.datetime.strptime(today, "%Y%m%d") - dt.datetime.strptime(full, "%Y%m%d")).days
            if rows and len(rows) > 30 and age < 30:
                new = merge(rows, fetch(rows[-30][0]))
            if new is None:
                new, full = fetch(start), today
            new = tidy(new)
            if not new:
                raise ValueError("返回为空")
            if rows and (len(new) < len(rows) or new[-1][0] < rows[-1][0]) and cache["start"] <= start:
                raise ValueError(f"历史变短了，原来 {len(rows)} 行，这次 {len(new)} 行")
            rows = new
            write_cache(name, dict(start=start, full=full, rows=rows))
        except Exception as exc:
            if not rows:
                stop(f"数据没取到，也没有缓存：{name}（{exc}）。多半是网站临时卡住，过几分钟再跑一次；写着 403 的，是短时间取得太多，等一刻钟再跑。已经取到的会留着。读数按“待核验”处理，不要用估计的数代替。")
            note = f"{name.replace('.json', '')} 这次没取到，用的是到 {show_day(rows[-1][0])} 为止的缓存（{exc}）。"
    _memory[name] = (rows, note)
    return _memory[name]


def together(jobs):
    """几件取数的活同时做，最多四件一起。"""
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(lambda job: job(), jobs))


def tencent(codes):
    """腾讯实时行情：{代码: 按 ~ 分开的字段}。常用字段（从 0 数）：1 名称，3 现价，4 昨收，30 时间。"""
    text = http_get("https://qt.gtimg.cn/q=" + ",".join(codes), "https://gu.qq.com/", timeout=15).decode("gbk", "replace")
    out = {}
    for line in text.split(";"):
        if '="' in line:
            key, body = line.strip().split('="', 1)
            out[key[2:]] = body.rstrip('"').split("~")
    return out


def live_csindex(code):
    """返回 (现在的点位, 昨收, 时间)。指数公司官网的当天走势，盘中也在更新。"""
    head = get_json(f"https://www.csindex.com.cn/csindex-home/perf/index-perf-oneday?indexCode={code}",
                    "https://www.csindex.com.cn/", timeout=10, tries=1)["data"]["intraDayHeader"]
    when = dt.datetime.strptime(head["tradeDate"] + head["tradeTime"], "%Y-%m-%d%H:%M:%S").replace(tzinfo=BEIJING)
    return float(head["current"]), float(head["closePre"]), when


def live_tencent(code):
    """同上。腾讯只有上交所发布的那些代码（000 开头，如 000510、000906）。"""
    if not code.startswith("000"):
        raise ValueError("腾讯没有这个代码")
    f = tencent(["sh" + code])["sh" + code]
    return float(f[3]), float(f[4]), dt.datetime.strptime(f[30], "%Y%m%d%H%M%S").replace(tzinfo=BEIJING)


def live_eastmoney(code):
    """同上。东方财富里 000 开头的归市场 1，其余中证指数归市场 2。"""
    market = 1 if code.startswith("000") else 2
    d = get_json(f"https://push2.eastmoney.com/api/qt/stock/get?secid={market}.{code}&fields=f43,f59,f60,f86",
                 "https://quote.eastmoney.com/", timeout=8, tries=1)["data"]
    scale = 10 ** int(d["f59"])
    return float(d["f43"]) / scale, float(d["f60"]) / scale, dt.datetime.fromtimestamp(int(d["f86"]), BEIJING)


def traded_minutes(when):
    """到这个时刻，今天开了多少分钟的市：9:30—11:30 和 13:00—15:00，一共 240。"""
    m = when.hour * 60 + when.minute
    return min(max(m - 570, 0), 120) + min(max(m - 780, 0), 120)


def is_current(when, now):
    """这条行情能不能当成“现在”：要是北京时间今天的；开市时不能旧太多；15:00 以后，要等到收盘以后的那条。"""
    if when.date() != now.date():
        return False
    if now.strftime("%H%M") >= "1500":
        return when.strftime("%H%M") >= "1500"
    return traded_minutes(now) - traded_minutes(when) <= LIVE_MAX_LAG


def index_live(code, last_day, last_close, now=None):
    """中证指数今天的点位，三个来源依次试。不是今天的、太旧的、昨收对不上手上最后一天收盘的、变动离谱的都不用；都不行返回 None。
    含分红的点位只能按价格涨跌推算，有成分股除息的那天会差一点点，收盘以后以全收益指数为准。"""
    now = now or beijing_now()
    for ask in (live_csindex, live_tencent, live_eastmoney):
        try:
            price, prev, when = ask(code)
        except Exception:
            continue
        day = when.strftime("%Y%m%d")
        if (is_current(when, now) and price > 0 and prev > 0 and day > last_day and abs(prev / last_close - 1) <= 5e-4
                and abs(price / prev - 1) <= LIVE_MAX_MOVE):
            return dict(day=day, ratio=price / last_close, closed=when.strftime("%H%M") >= "1500",
                        label=when.strftime("%Y-%m-%d %H:%M"))
    return None


def may_be_open(last_day, now=None):
    """今天是工作日、已经过了 9:30，而手上最新的收盘还是以前的。它不认识节假日，所以休市的日子也会这么说。"""
    now = now or beijing_now()
    return now.weekday() < 5 and now.strftime("%H%M") >= "0930" and last_day < now.strftime("%Y%m%d")


def last_weekday(now=None, ready="1700"):
    """最近一个应该已经有收盘价的工作日，ready 是当天几点以后才有。它不认识节假日，所以只在没取到新数据时，用来判断缓存是不是旧了。"""
    now = now or beijing_now()
    day = now.date() - dt.timedelta(days=0 if now.strftime("%H%M") >= ready else 1)
    while day.weekday() >= 5:
        day -= dt.timedelta(days=1)
    return day.strftime("%Y%m%d")


# ---------------------------------------------------------------- 规则文件

def rule_file():
    """先读 我的/指数规则.json，没有就用示例。返回 (内容, 是不是读者自己的)。"""
    mine = os.path.join(MINE, "指数规则.json")
    own = os.path.exists(mine)
    return load_json(mine if own else EXAMPLE_RULES, written), own


def written(pairs):
    """写成 null 的当作没写。status 和 confirmed_on 除外：某一条写成 null，是说这一条还没确认，
    不能当成没写、改用最外层的确认日期。"""
    return {k: v for k, v in pairs if v is not None or k in ("status", "confirmed_on")}


def load_json(path, hook=None):
    try:
        with open(path, encoding="utf-8-sig") as fh:
            return json.load(fh, object_pairs_hook=hook)
    except (OSError, ValueError) as exc:
        stop(f"文件读不出来：{path}（{exc}）。")


def confirmed(rule, data, today=None):
    """读者确认过才算现行：status 写“现行”，confirmed_on 写确认那天的日期（如 2026-12-28）。
    写在最外层，对每一条都算；写在某一条里，以那一条为准。"""
    try:
        when = dt.date.fromisoformat(str(rule.get("confirmed_on", data.get("confirmed_on"))))
    except ValueError:
        return False
    return rule.get("status", data.get("status")) == "现行" and when <= (today or beijing_now().date())


# ---------------------------------------------------------------- 便宜度

def pct_low(sorted_hist, x):
    """数越小越便宜的尺子（市盈率）：历史上有百分之多少的日子比现在贵。"""
    return 100 * (1 - bisect.bisect_right(sorted_hist, x) / len(sorted_hist))


def pct_high(sorted_hist, x):
    """数越大越便宜的尺子（股息率、盈利收益率减国债）：历史上有百分之多少的日子比现在贵。"""
    return 100 * bisect.bisect_left(sorted_hist, x) / len(sorted_hist)


def yield_lookup(yields):
    """返回一个函数：给日期，取当天或之前最近一天的国债收益率。"""
    keys = sorted(yields)

    def at(day):
        return yields[keys[max(0, bisect.bisect_right(keys, day) - 1)]]
    return at


def fill_pe(closes, pes):
    """中间缺的市盈率沿用上一个；末尾还没公布的，按最后一个有市盈率的日子和指数涨跌推算。
    返回 (市盈率列表, 末尾有几天是推算的)。"""
    known = [i for i, v in enumerate(pes) if v and v > 0]
    if not known:
        stop("这个指数没有市盈率数据，便宜度算不出来。")
    out, last = [], None
    for v in pes:
        last = v if v and v > 0 else last
        out.append(last)
    k = known[-1]
    for i in range(k + 1, len(pes)):
        out[i] = pes[k] * closes[i] / closes[k]
    return out, len(pes) - 1 - k


def yearly_dividend(price, total):
    """过去一年每份指数发了多少分红（指数点）：由全收益和价格指数每天涨幅的差累加。前一年没有，返回 None。"""
    cum = [0.0]
    for j in range(1, len(price)):
        cum.append(cum[-1] + price[j - 1] * (total[j] / total[j - 1] - price[j] / price[j - 1]))
    return [None if i < WINDOW else cum[i] - cum[i - WINDOW] for i in range(len(price))]


# ---------------------------------------------------------------- 分档

def daily_drops(series, window=WINDOW):
    """从满一年的第一天起，按当时能看到的收盘算跌幅，供分档和画图共用。"""
    for i in range(window - 1, len(series)):
        yield i, series[i] / max(series[i - window + 1:i + 1]) - 1


def tier_view(days, series, tiers, window=WINDOW):
    """按跌幅分档。series 用含分红的点位；tiers 是百分数，如 [5, 10, 20]。
    每档触发一次以后，要等跌幅回到这一档的一半以内（刚好一半不算），才重新生效。满一年的那个收盘就开始判断。
    返回 {档位: dict(level=触发点位, trig=触发日或 None, rearm=最近一次重新生效的日子或 None, below=现在是否在档位下)}。"""
    if len(series) < window:
        stop(f"点位只有 {len(series)} 个交易日，不到一年（{window} 个），算不出一年最高。")
    trig = {t: None for t in tiers}
    rearm = {t: None for t in tiers}
    for i, dd in daily_drops(series, window):
        for t in tiers:
            if trig[t] is None and dd <= -t / 100 + EPS:
                trig[t] = days[i]
            elif trig[t] is not None and dd > -t / 200 + EPS:
                trig[t], rearm[t] = None, days[i]
    recent = series[-window:]
    high = max(recent)
    now = series[-1]
    view = {t: dict(level=high * (1 - t / 100), trig=trig[t], rearm=rearm[t],
                    below=now <= high * (1 - t / 100) * (1 + EPS)) for t in tiers}
    return dict(tiers=view, high=high, high_day=days[-window:][recent.index(high)], now=now, drop=1 - now / high)


def quantity(number):
    """按录入的十进制份数计算，避免把二进制浮点尾差当成一笔新订单。"""
    return Decimal(str(number))


def unit_value(n):
    """沿用原来的数值接口。转成浮点会丢份数时保留十进制。"""
    value = float(n)
    return value if quantity(value) == n else n


def read_units(text):
    """命令行读份数，同一笔在 --bought、--monthly、--today 里精度一致。"""
    zero_or_more(text)
    n = quantity(text)
    if n < 0 or +n != n:
        raise argparse.ArgumentTypeError("份数为负或有效数字太多，请核对")
    return unit_value(n)


def unit_text(n):
    """份数不能用 :g 截成六位有效数字，否则可能超过当天上限。"""
    text = format(quantity(n), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def due_units(view, per_point, times):
    """这个时点每一档一共该有几份：触发过、现在还在档位下面的才有。"""
    each = quantity(per_point) * quantity(times)
    return {t: unit_value(each * quantity(t)) if v["trig"] and v["below"] else 0
            for t, v in view["tiers"].items()}


def read_bought(values, tiers):
    """命令行里的 --bought 5=5 10=10 → {5: 5.0, 10: 10.0}；只写 0 表示看过账本、本轮一分没买；没写这一项返回 None。"""
    if values is None:
        return None
    words = split_list(values)
    if words == ["0"]:
        return {}
    out = {}
    for word in words:
        m = re.fullmatch(r"(\d+(?:\.\d+)?)%?[=:：](\d+(?:\.\d+)?)", word)
        tier = next((t for t in tiers if m and float(m.group(1)) == t), None)
        if tier is None or tier in out:
            stop(f"--bought 里的“{word}”看不懂。写“档位=本轮已买几份”，如 --bought 5=5 10=10；"
                 f"这条规则的档位是 {'、'.join(f'{t:g}' for t in tiers)}；本轮一分没买，写 --bought 0。")
        try:
            out[tier] = read_units(m.group(2))
        except argparse.ArgumentTypeError as exc:
            stop(str(exc))
    if not out:
        stop("--bought 后面要写每档本轮已买几份，如 --bought 5=5 10=10；一分没买，写 --bought 0。")
    return out


def still_to_buy(due, bought, room=None):
    """每一档单独算还差几份，最少是 0：某一档买多了，不拿去抵别的档。room 是今天还能买几份，从浅的档开始买，买满为止。
    返回 ({档位: 还差几份}, {档位: 今天买几份})。"""
    short = {t: max(0, quantity(d) - quantity(bought.get(t, 0))) for t, d in due.items()}
    left = sum(short.values()) if room is None else max(0, quantity(room))
    today = {}
    for t in sorted(short):
        today[t] = min(short[t], left)
        left -= today[t]
    return ({t: unit_value(n) for t, n in short.items()}, {t: unit_value(n) for t, n in today.items()})


MONTHLY = float("inf")   # 每月另买，当成排在最后的一档：档位先买，剩下的上限才轮到它


def tier_name(t):
    return "每月另买" if t == MONTHLY else f"跌 {t:g}% 档"


def order_result(due, bought, used, cap, active, stale=None):
    """最后的结论，只给一个。due 每档一共该有几份，每月另买的条件满足时也算一档，键是 MONTHLY；
    bought 账本里每档已经买的（None 是没填，里面没有 MONTHLY 是没填这个月另买过几份）；
    used 今天一共下了几份（已经算在 bought 里，这里只用来扣每天的上限）；cap 每天最多几份；
    active 是不是读者确认过的现行规则；stale 数据为什么不能用（None 是能用）。"""
    total, monthly = unit_value(sum(map(quantity, due.values()))), due.get(MONTHLY)
    short = today = gap = buy = rest = None
    if bought is not None:
        short, today = still_to_buy(due, bought, None if cap is None else quantity(cap) - quantity(used))
        if monthly and MONTHLY not in bought:
            short[MONTHLY] = None
        elif not stale:
            needed = sum(map(quantity, short.values()))
            allocated = sum(map(quantity, today.values()))
            gap, buy, rest = unit_value(needed), unit_value(allocated), unit_value(needed - allocated)
    if stale:
        code, status, reason = "stale", "待核验", stale
    elif not total:
        code, status, reason = "empty", "不动", "今天没有要手动买的档位"
        gap = buy = rest = 0
    elif bought is None:
        code, status, reason = "ledger", "待核验", "要先对账本"
    elif monthly and MONTHLY not in bought:
        code, status, reason = "monthly", "待核验", "每月另买，这个月已经买了几份？"
    elif not gap:
        code, status, reason = "complete", "不动", "该有的都买齐了"
    elif not buy:
        code, status, reason = "limit", "不动", "今天已经达到上限"
    else:
        code, status, reason = "buy", "买", "按档位补足" if not rest else "先买到今天的上限"

    # 演示保留试算，供原命令打印；对外的结论和可执行份数单独给出。
    return dict(active=active, stale=stale, used=used, cap=cap, due=due, bought=bought, total=total,
                monthly=monthly, short=short if not stale else None, gap=gap, rest=rest,
                today=today if buy is not None else None, buy=buy, units=buy if active else None,
                status=status if active else "规则未覆盖", reason=reason if active else "规则未经确认",
                code=code)


def order_lines(due, bought, used, cap, show, active, stale=None):
    return format_order(order_result(due, bought, used, cap, active, stale), show)


def format_order(result, show):
    active, stale, code = result["active"], result["stale"], result["code"]
    used, cap = result["used"], result["cap"]
    total, monthly = result["total"], result["monthly"]
    gap, buy, today = result["gap"], result["buy"], result["today"]
    head = "- 结论：" if active else "- 演示（不是确认过的规则，不当作买卖结论）："
    if code == "stale":
        return [f"{head}**待核验**。{stale}上面是旧读数，不能当成今天的，也不给份数。"]
    if code == "empty":
        return [f"{head}今天没有要手动买的档位" + ("。定投照旧，和手动买分开算。" if active else "。")]
    plan = f"按规则一共该有 {show(total)}" + (f"，其中每月另买 {unit_text(monthly)} 份" if monthly else "") + "。"
    if code == "ledger":
        return [f"{head}{plan}**今天该买几份，要先对账本：** 每一档各算“该有的 − 本轮这一档已经买的”，"
                "最少是 0，再加起来；某一档买多了，不拿去抵别的档。",
                "- 数好账本，把每档本轮已买的份数填上再跑一次，如 `--bought 5=5 10=10`（今天已经下、没撤的单也算进去）；"
                "本轮一分没买，写 `--bought 0`。" + ("每月另买，再填这个月已经买了几份，没买过写 `--monthly 0`。" if monthly else "")
                + "账本读不到，结论就是“待核验”。"]
    if code == "monthly":
        return [f"{head}{plan}**还差一个数：** 每月另买，这个月已经买了几份？数好账本，加上它再跑一次，没买过写 `--monthly 0`。"]
    limit = "" if cap is None else f"每天最多 {show(cap)}，今天已经下了 {unit_text(used)} 份。"
    if code == "complete":
        return [f"{head}该有的 {show(total)}都买齐了，今天不动。"]
    if code == "limit":
        return [f"{head}还差 {show(gap)}，但是{limit}今天不再买，下个交易日按最新数据重算。"]
    each = "、".join(f"{tier_name(t)} {unit_text(today[t])} 份" for t in sorted(today) if today[t])
    rest = f"剩下的 {unit_text(result['rest'])} 份，下个交易日按最新数据重算，再接着买。" if result["rest"] else ""
    return [f"{head}**今天买 {show(buy)}**（{each}）。{limit}{rest}下单前再看一眼：基本面有没有变坏，规则里有没有写明的例外。"]


def multiplier(score, table):
    """table 如 [[75, 3], [50, 1]]：75 以上 3 倍，50 到 75 一倍，再低不买。"""
    for line, times in sorted(table, reverse=True):
        if score >= line:
            return times
    return 0


def walk_levels(scores, bounds, hysteresis=5, reentry=50):
    """按便宜度走出每天该在哪一档。往上一档要超过分界 hysteresis 分，往下一档要低于分界 hysteresis 分；
    到了最低档（清仓）以后，便宜度回到 reentry 才重新买。"""
    out, level, gone = [], None, False
    for s in scores:
        if level is None:
            level = bisect.bisect_right(bounds, s)
        else:   # 一次跨过好几档时，逐条边界检查
            while level < len(bounds) and s >= bounds[level] + hysteresis:
                level += 1
            while level > 0 and s < bounds[level - 1] - hysteresis:
                level -= 1
        if level == 0:
            gone = True
        elif gone and s >= reentry:
            gone = False
        out.append(0 if gone else level)
    return out


def solve(func, target, lo, hi, steps=80):
    """func 随 x 增大而减小，找 func(x) = target 的 x（二分法）。"""
    for _ in range(steps):
        mid = (lo + hi) / 2
        if func(mid) >= target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2
