"""Offline V3 reply importer. Keep private replies outside the plugin."""
import argparse
import csv
import json
import re
import sys
from collections import defaultdict
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from make_increment_prompt import ROOT, V3, template
from archive_coverage import plan as archive_plan

sys.path.insert(0, str(ROOT / "engine"))
from data import catalog

HEADERS = {
    line: line.split("\t")
    for path in V3.glob("0[0-3]*.txt")
    for line in path.read_text("utf8").splitlines()
    if line.startswith("行程项编号\t")
}
LIST = template("00-增量").splitlines()[-1].split("\t")
EMPTY = {"", "-", "--", "—", "null", "[缺失]", "[空串]", "[null]", "[失败]", "[未查]", "[关联失败]"}
OUTPUT = "日期 航班号 是否共享航班 出发机场 到达机场 表定出发 实际起飞 表定到达 实际降落 scheduled_duration_minutes duration_minutes 里程(公里) 机型 注册号 实际起飞日期 到达日期 实际承运航司".split()


def parse(path, partial=None):
    header = None
    seen = False
    fenced = False
    lines = path.read_text("utf-8-sig").rstrip("\r\n").splitlines()
    for n, raw in enumerate(lines, 1):
        line = raw.strip(" \r")
        if line.startswith(chr(96) * 3):
            fenced = not fenced
            header = None
            continue
        if line in HEADERS:
            header = HEADERS[line]
            seen = True
        elif (
            "\t" in line
            or line.startswith("行程项编号")
            or (header and re.match(r"^\d+\s", line))
        ):
            fields = [x.strip() for x in line.split("\t")]
            if not header or len(fields) != len(header):
                if (
                    partial is not None
                    and header
                    and n == len(lines)
                    and len(fields) < len(header)
                ):
                    partial.append([path.name, n, "末行截断"])
                    break
                raise ValueError(f"{path.name}:{n} 表头或列数错误，检查截断或制表符")
            yield dict(zip(header, fields))
        elif line and fenced and header:
            raise ValueError(f"{path.name}:{n} 表内出现非 TSV 行，检查截断")
    if fenced and partial is not None:
        partial.append([path.name, len(lines), "代码块未闭合"])
    elif fenced:
        raise ValueError(f"{path.name} 代码块未结束，检查截断")
    if not seen:
        raise ValueError(f"{path.name} 未找到 V3 TSV 表头")


def clean(value):
    return "" if value in EMPTY else value


def flag(value):
    return {
        "true": True,
        "1": True,
        "是": True,
        "false": False,
        "0": False,
        "否": False,
    }.get(value.lower())


def merge_rows(rows, issues):
    result = {}
    for row in rows:
        for key, value in row.items():
            if not clean(value):
                continue
            if key in result and result[key] != value:
                issues.add(key + "冲突")
                result[key] = ""
            else:
                result[key] = value
    return result


def instant(raw, zone, default=None):
    if not raw:
        return None
    if re.fullmatch(r"\d{1,2}:\d\d(:\d\d)?", raw):
        if default is None:
            return None
        raw = f"{default} {raw.zfill(5 if raw.count(':') == 1 else 8)}"
    if not re.match(r"^\d{4}[-/]\d\d[-/]\d\d[T ]\d\d:\d\d", raw):
        raise ValueError("时间格式不明")
    stamp = datetime.fromisoformat(raw.replace("/", "-").replace("Z", "+00:00"))
    if stamp.tzinfo:
        return stamp.astimezone(zone)
    choices = {
        stamp.replace(tzinfo=zone, fold=i).astimezone(timezone.utc) for i in (0, 1)
    }
    valid = [
        t.astimezone(zone)
        for t in choices
        if t.astimezone(zone).replace(tzinfo=None) == stamp
    ]
    if len(valid) != 1:
        raise ValueError("夏令时重复或不存在")
    return valid[0]


def times(a, b, start, end, zones, issues, label):
    try:
        dep = instant(a, zones[0], start)
        arr = instant(b, zones[1], end)
        if not dep or not arr:
            issues.add(label + "缺少完整日期或时刻")
            return dep, arr, ""
        minutes = round(
            (
                arr.astimezone(timezone.utc) - dep.astimezone(timezone.utc)
            ).total_seconds()
            / 60
        )
        if not 0 < minutes < 3000:
            raise ValueError("时长异常")
        return dep, arr, minutes
    except ValueError as exc:
        issues.add(label + str(exc))
        return None, None, ""


def fare(ticket):
    parts = []
    for key in ("明细机票价格", "燃油费", "民航基金"):
        m = re.fullmatch(
            r"([A-Z]{3})?\s*(\d+(?:\.\d+)?)\s*([A-Z]{3})?", ticket.get(key, "")
        )
        if not m or (m[1] and m[3]):
            return None
        parts.append((m[1] or m[3], Decimal(m[2])))
    if len({unit for unit, _ in parts}) != 1:
        return None
    return str(sum(n for _, n in parts)) + (parts[0][0] or "")


def select(rows, status, issues):
    good = []
    for r in rows:
        if not clean(r[status]) or re.search("失败|未查|错误|不匹配|无结果|未命中|未完成", r[status]):
            issues.add(status + "待补查")
        else:
            good.append(r)
    return merge_rows(good, issues)


def convert(item, details, airports, issues):
    ident, day, flight, origin, dest = (item[k] for k in LIST[:5])
    queries = defaultdict(list)
    for r in details:
        if "查询航班号" in r:
            q = r["查询航班号"]
            if clean(r["返回航班号"]) != q:
                issues.add("动态返回号不匹配")
                continue
            queries[q].append(r)
    dyn = select(queries[flight], "动态状态", issues)
    operator = dyn.get("实际承运航班号", "")
    main = flag(dyn.get("是否主飞航班", ""))
    # A marketing carrier on a codeshare is not proof of the operating carrier.
    carrier = ""
    if main is True and operator in ("", flight) and dyn.get("航司名称"):
        if dyn.get("航司二字码") == flight[:2]:
            carrier = dyn["航司名称"]
        elif dyn.get("航司二字码"):
            issues.add("主飞航司二字码与航班号冲突")
        else:
            issues.add("主飞航司二字码待核")
    if main is True and operator and operator != flight:
        issues.add("主飞与实际承运号冲突")
    if main is not True or operator and operator != flight:
        issues.add("主飞标记或共享实际承运待核")
    if operator and operator != flight:
        actual = select(queries[operator], "动态状态", issues)
        if flag(actual.get("是否主飞航班", "")) is not True:
            issues.add("实际承运动态未核实")
    tickets = [r for r in details if "详情状态" in r]
    ticket = select(tickets, "详情状态", issues)
    price = fare(ticket)
    if tickets and price is None:
        issues.add("票价分项缺失或币种不一致")
    planes = [r for r in details if "机型查询号" in r]
    plane = select(
        [r for r in planes if r["机型查询号"] in {flight, operator} - {""}], "机型查询状态", issues
    )
    if planes and not plane:
        issues.add("机型查询号或状态待核")
    info = merge_rows(
        [{k: r.get(k, "") for k in ("机型", "注册号")} for r in (dyn, plane)], issues
    )
    km = dyn.get("飞行里程", "")
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:公里|km)?", km, re.I)
    if not match or Decimal(match[1]) <= 0:
        issues.add("里程待核")
        km = ""
    else:
        km = match[1]
    offset = {
        "0": 0,
        "false": 0,
        "否": 0,
        "当天": 0,
        "1": 1,
        "+1": 1,
        "true": 1,
        "是": 1,
        "次日": 1,
        "-1": -1,
    }.get(item["跨天标志"].lower())
    end = (
        date.fromisoformat(day) + timedelta(days=offset) if offset is not None else None
    )
    zones = [ZoneInfo(airports[k]["tz"]) for k in (origin, dest)]
    sd, sa, sm = times(
        dyn.get("计划起飞") or clean(item["开始时间"]),
        dyn.get("计划到达") or clean(item["结束时间"]),
        day,
        end,
        zones,
        issues,
        "表定",
    )
    ad, aa, am = times(
        dyn.get("实际起飞"), dyn.get("实际到达"), None, None, zones, issues, "实际"
    )
    for label, event, zone in zip(("出发", "到达"), (ad or sd, aa or sa), zones):
        supplied = dyn.get(label + "时区", "")
        if not supplied or event is None:
            continue
        offset_text = re.fullmatch(
            r"(?:GMT|UTC)?([+-])(\d{1,2})(?::?(\d\d))?", supplied
        )
        if offset_text:
            delta = timedelta(
                hours=int(offset_text[2]), minutes=int(offset_text[3] or 0)
            )
            expected = delta if offset_text[1] == "+" else -delta
        elif supplied == zone.key:
            continue
        else:
            issues.add(label + "时区格式待核")
            continue
        if event.utcoffset() != expected:
            issues.add(label + "时区冲突")
    if ad and abs((ad.date() - date.fromisoformat(day)).days) > 1:
        issues.add("实际出发日期冲突")
    if sd and sd.date().isoformat() != day:
        issues.add("表定出发日期冲突")

    def clock(t):
        return t.strftime("%H:%M") if t else ""

    row = [
        day,
        flight,
        {True: "否", False: "是"}.get(main, ""),
        origin,
        dest,
        clock(sd),
        clock(ad),
        clock(sa),
        clock(aa),
        sm,
        am,
        km,
        info.get("机型", ""),
        info.get("注册号", ""),
        ad.date() if ad else "",
        aa.date() if aa else "",
        carrier,
    ]
    return row, {"候选实际承运号": operator, "三项票价合计": price, "表定分钟": sm, "实际分钟": am}


def save_table(path, header, rows, delimiter="\t"):
    with path.open("x", encoding="utf-8-sig", newline="") as f:
        out = csv.writer(f, delimiter=delimiter)
        out.writerow(header)
        out.writerows(rows)


def run(paths, output, start=None, end=None, complete=False, base=None):
    records = defaultdict(list)
    issues = defaultdict(set)
    snapshots = []
    previous = set()
    pages = []
    partial = []
    if base:
        check = json.loads((base / "audit.json").read_text("utf8"))
        if not check.get("可作增量基准"):
            raise ValueError("上次列表尚未核对完整或存在未决冲突")
        for rec in json.loads((base / "sources.json").read_text("utf8")):
            snapshots.append(rec)
            r = rec["row"]
            records[r[LIST[0]]].append(r)
            previous.add(r[LIST[0]])
    list_cut = False
    for path in paths:
        lines = path.read_text("utf-8-sig").splitlines()
        before = len(partial)
        if any(line.startswith("行程项编号") and line.endswith("变化字段或疑点") for line in lines):
            pages.append(
                {
                    "file": path.name,
                    "末行": next(
                        (x for x in reversed(lines) if "范围完成" in x or "未完成" in x), ""
                    ),
                }
            )
        for r in parse(path, partial):
            key = r[LIST[0]]
            snapshots.append({"file": path.name, "row": r})
            records[key].append(r)
            if start and not start <= r["日期"] <= end:
                issues[key].add("超出日期范围")
        if len(partial) > before and any(
            line in HEADERS and HEADERS[line][:15] == LIST for line in lines
        ):
            list_cut = True
    airports, _ = catalog({})
    history, targets, flights, audit = [], [], [], []
    for key, rows in records.items():
        problems = issues[key]
        identities = {tuple(r[k] for k in LIST[:5]) for r in rows}
        items = [r for r in rows if list(r) == LIST]
        if any("分类" in r for r in rows):
            problems.add("变更或待核，需确认")
        if len(identities) != 1 or not items or not re.fullmatch("[0-9]+", key):
            problems.add("编号、航段身份或列表待核")
        item = merge_rows(items, problems)
        if items:
            try:
                if date.fromisoformat(item["日期"]).isoformat() != item["日期"]:
                    raise ValueError
                if not re.fullmatch("[A-Z0-9]{2,3}[0-9]{1,5}[A-Z]?", item["原始航班号"]):
                    raise ValueError
                for k in LIST[3:5]:
                    if not airports.get(item[k], {}).get("tz"):
                        raise ValueError
            except (ValueError, KeyError):
                problems.add("日期、航班号或机场时区待核")
            if flag(item.get("是否无效", "")) is not False or item.get("状态描述") not in {
                "已使用",
                "已乘坐",
                "已乘机",
                "已出行",
            }:
                problems.add("使用或有效状态待核")
        entry = dict(zip(LIST[:5], next(iter(identities))))
        if not problems:
            original = [
                next((r[k] for r in items if clean(r[k])), items[0][k]) for k in LIST
            ]
            history.append(original)
            if key not in previous:
                targets.append(original)
            row, extra = convert(dict(zip(LIST, original)), rows, airports, problems)
            flights.append(row)
            entry.update(extra)
        entry["待核"] = sorted(problems)
        audit.append(entry)
    listing_ok = (
        complete
        and not list_cut
        and len(flights) == len(records)
        and not any("冲突" in x for group in issues.values() for x in group)
    )
    if pages and (
        "范围完成" not in pages[-1]["末行"] or re.search("未完成|未范围完成|范围未完成", pages[-1]["末行"])
    ):
        listing_ok = False
    output.mkdir(parents=True, exist_ok=False)
    prompts = archive_plan(output, history, records, issues, save_table, LIST)
    for name, obj in [
        ("sources", snapshots),
        (
            "audit",
            {
                "范围已人工核对": complete,
                "可作增量基准": listing_ok,
                "起止日期": [start, end],
                "分页": pages,
                "截断": partial,
                "按来源补查": prompts,
                "航段": audit,
            },
        ),
    ]:
        (output / (name + ".json")).write_text(
            json.dumps(obj, ensure_ascii=False, indent=2), "utf8"
        )
    save_table(output / "history.tsv", LIST, history)
    save_table(
        output / "pending.tsv",
        LIST[:5] + ["待核事项"],
        [
            [entry[k] for k in LIST[:5]] + ["、".join(entry["待核"])]
            for entry in audit
            if entry["待核"]
        ],
    )
    ready = listing_ok and bool(flights)
    if ready:
        save_table(output / "flights.csv", OUTPUT, flights, ",")
    print(
        json.dumps(
            {
                "ids": len(records),
                "listed": len(history),
                "targets": len(targets),
                "review": sum(bool(x) for x in issues.values()),
                "csv_for_preflight": ready,
            }
        )
    )
    return ready


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("replies", nargs="+", type=Path)
    p.add_argument("--base", type=Path)
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--from", dest="start")
    p.add_argument("--through", dest="end")
    p.add_argument(
        "--complete",
        action="store_true",
        help="Only after independent page and range checks",
    )
    args = p.parse_args()
    try:
        if args.start or args.end:
            if (
                not args.start
                or not args.end
                or date.fromisoformat(args.start) > date.fromisoformat(args.end)
            ):
                p.error("日期范围无效")
        ready = run(
            args.replies, args.output, args.start, args.end, args.complete, args.base
        )
        if args.complete and not ready:
            sys.exit(2)
    except (ValueError, OSError, KeyError) as exc:
        p.error(str(exc))
