"""看板的只读输入。保留原行号，方便逐笔回到账本核对。"""
import datetime as dt
import json
import math
import re
import unicodedata
from pathlib import Path

import common as c


def clean(text):
    return re.sub(r"\s+|\*\*", "", unicodedata.normalize("NFKC", text)).casefold()


def short_name(name):
    return re.sub(r"[（(][^()（）]*[）)]", "", name).strip()


def date_key(value):
    if re.fullmatch(r"\d{4}年\d{1,2}月\d{1,2}日", value):
        value = value[:-1].replace("年", "/").replace("月", "/")
    m = re.fullmatch(r"(\d{4})([-/])(\d{1,2})\2(\d{1,2})", value)
    if m:
        try:
            return dt.date(int(m[1]), int(m[3]), int(m[4])).strftime("%Y%m%d")
        except ValueError:
            pass


def cells(line):
    return line.removeprefix("|").removesuffix("|").split("|")


def sections(text):
    depth = 0
    for n, line in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        title = re.match(r"^(#{1,6})(?!#)", clean(line))
        if title:
            level = len(title[1])
            if level <= depth:
                depth = 0
            if not depth and "指数基金" in clean(line):
                depth = level
                yield n, None
            # 标题也可能记着更正或份数，仍要走表外文字检查。
        if depth:
            yield n, clean(line)


def table(text):
    lines = list(sections(text))
    if not lines:
        return "没有指数基金一节", []
    records, header, skip = [], None, None
    found = False
    for i, (n, line) in enumerate(lines):
        if line is None:
            header = None
            continue
        if not line or n == skip:
            continue
        sep = lines[i+1][1] if i+1 < len(lines) and lines[i+1][0] == n+1 else ""
        if "|" in line and sep and "|" in sep and all(
                re.fullmatch(":?-+:?", part) for part in cells(sep)):
            header = [re.sub(r"^档位\(.*\)$", "档位", x) for x in cells(line)]
            for key in ("下单日期", "指数", "档位", "份数", "状态"):
                if header.count(key) != 1:
                    return f"第 {n} 行表头缺少或重复「{key}」", []
            found, skip = True, n+1
        elif "|" in line:
            row = cells(line)
            if any(row):
                records.append((n, dict(zip(header, row)), line) if header and len(row) == len(header)
                               else (n, None, "格数和表头对不上或没有表头。补齐竖线。"))
        elif "更正" in line or re.search(r"(\d|[零〇二两三四五六七八九十百千万亿]|[一二两三四五六七八九十百千万亿]一)份", line):
            records.append((n, None, "表外写了更正或份数，无法确定是哪只指数。照上面的办法记进表格，再把这句话删掉。"))
    return ("" if found else "指数基金一节没有表"), records


def read_book(path):
    try:
        return table(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return "没有交易记录.md", []
    except (OSError, UnicodeError):
        return "交易记录.md 无法按 UTF-8 读取", []


def positive(value):
    if not re.fullmatch(r"\d+(?:\.\d+)?", value):
        return None
    number = float(value)
    return number if 0 < number < math.inf else None


def count(book, specs, today):
    missing, records = book
    names = {}
    result = {}
    for spec in specs:
        name = spec["name"]
        for label in (short_name(name), spec.get("code")):
            if label:
                names.setdefault(clean(label), set()).add(name)
        result[name] = dict(missing=missing and missing+"，请照 模板/交易记录.md 补上",
                            rows=[], errors=[], warnings=[], bought={c.MONTHLY: 0}, used=0)
    previous = None
    for n, row, raw in records:
        if row is None:
            for item in result.values():
                item["errors"].append((n, raw))
            continue
        day = date_key(row["下单日期"])
        reverse = day and previous and day < previous
        if day and day <= today:
            previous = day
        owners = names.get(row["指数"], set())
        label = row["档位"]
        m = re.fullmatch(r"跌?(\d+(?:\.\d+)?)%(?:档|补足)?", label)
        tier = c.MONTHLY if label in ("月度", "每月另买") else float(m[1]) if m else None
        raw_amount = row["份数"].removesuffix("份")
        amount = c.quantity(raw_amount) if positive(raw_amount) else None
        for spec in specs:
            name, since = spec["name"], spec["since"]
            if len(owners) == 1 and name not in owners:
                continue
            item = result[name]
            month = day and day[:6] == today[:6]
            reason = ""
            if label in ("定规则以前", "定规则以前买的"):
                pass
            elif day and not month and since and day <= min(since.values()):
                pass
            elif row["状态"] == "已撤":
                if "更正" in raw:
                    item["warnings"].append((n, "这一行是已撤的更正，没有算进去。被它更正的那一行，也改成‘已撤’了吗？"))
            elif "更正" in raw:
                reason = "有更正，请对照原账"
            elif not day or day > today:
                reason = "下单日期读不准或晚于今天"
            elif len(owners) != 1:
                reason = "指数名称或代码对不上，请核对所有指数"
            elif not (spec.get("monthly") if tier == c.MONTHLY else tier in since):
                reason = "档位和规则对不上"
            elif not amount or +amount != amount:
                reason = "份数不是一个正数或有效数字太多"
            elif row["状态"] not in ("已成交", "已下单"):
                reason = "状态读不准"
            elif month if tier == c.MONTHLY else day > since[tier]:
                item["rows"].append((n, day, tier, amount, row["状态"]))
                bought = item["bought"]
                bought[tier] = bought.get(tier, 0) + amount
                if day == today:
                    item["used"] += amount
                continue
            if reason:
                item["errors"].append((n, reason+"。把这一行的状态改成‘已撤’，再照对的另记一行。"
                                       "它要是更正别的行的，被更正的那一行也改成‘已撤’。新记的那一行，不要再写‘更正’两个字。"))
            if reverse:
                item["warnings"].append((n, row["下单日期"]+" 这一行没有算进这一轮，看看年份有没有写错"))
    for item in result.values():
        item["used"] = c.unit_value(item["used"])
        item["bought"] = {t: c.unit_value(n) for t, n in item["bought"].items()}
    return result


def fields(text):
    for line in text.splitlines():
        line = clean(line).lstrip(">-")
        if "|" in line:
            parts = cells(line)
        else:
            parts = line.split(":", 1)
        if len(parts) == 2:
            yield parts


def company(folder, override, now):
    name = folder.name
    today = now.strftime("%Y%m%d")
    def decision(status, reason):
        return dict(name=name, status=status, reason=reason, price=price, date=day,
                    currency=currency, target=target, kind="company")

    price, day, currency, target = None, "", "", None
    try:
        pairs = list(fields((folder/"现行规则.md").read_text(encoding="utf-8-sig")))
    except FileNotFoundError:
        pairs = []
    except (UnicodeError, OSError):
        return decision("待核验", "现行规则.md 读不了")
    if [v.split("。")[0] for k, v in pairs if k == "状态"] != ["现行"]:
        quotes = {}
        for file in folder.glob("估值_*.json"):
            try:
                case = json.loads(file.read_text(encoding="utf-8-sig"))
                stamp = date_key(case["valuation_date"])
                value = positive(str(case["price"]))
                if stamp and value:
                    quotes.setdefault(stamp, set()).add((value, str(case.get("currency", "元"))))
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                continue
        if quotes and len(quotes[max(quotes)]) == 1:
            day = max(quotes)
            (price, currency), = quotes[day]
        if override is not None:
            price, day = override, today
        return decision("规则未覆盖", "没有读到现行规则")
    values = [v.split("。")[0] for k, v in pairs if k == "研究价"]
    values = [re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", v) for v in values]
    m = re.search(r"(\d+(?:\.\d+)?)(港元|美元|人民币|元|港币|日元|欧元)", values[0]) if len(values) == 1 else None
    if not m or re.search(r"[\d负~—至+-]", values[0][:m.start()]+values[0][m.end():]) or not positive(m[1]):
        return decision("待核验", "研究价或币种读不准")
    target, currency = float(m[1]), m[2]
    quotes = {}
    try:
        for file in folder.glob("估值_*.json"):
            case = json.loads(file.read_text(encoding="utf-8-sig"))
            if clean(case.get("currency", "元")) != currency:
                return decision("待核验", "估值和研究价的币种不一致")
            if override is None:
                stamp = date_key(case["valuation_date"])
                value = positive(str(case["price"]))
                if not stamp or stamp > today or not value:
                    raise ValueError
                quotes.setdefault(stamp, set()).add(value)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return decision("待核验", "估值文件、现价或日期读不准")
    if override is not None:
        price, day = override, today
    elif quotes:
        day = max(quotes)
        if len(quotes[day]) != 1:
            return decision("待核验", "最新一天的现价不一致")
        price, = quotes[day]
    if price is None or day < c.last_weekday(now):
        return decision("待核验", "没有最近一个工作日或更新的现价")
    if price <= target:
        return decision("待核验", "到了研究价，先按流程 4 查原因，不是马上买")
    if any(k == "卖出" and re.search(r"\d", v) for k, v in pairs):
        return decision("待核验", "规则里写了卖出条件，对照原文")
    return decision("不动", "现价高于研究价")


def folders(root):
    return [p for p in sorted((Path(root)/"公司").glob("*")) if p.is_dir()
            and ((p/"现行规则.md").exists() or any(p.glob("估值_*.json")))]
