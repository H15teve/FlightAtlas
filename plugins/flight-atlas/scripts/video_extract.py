"""Offline video extraction. Rebuild from all saved replies, never from headline totals."""
import argparse
import json
import re
from collections import defaultdict
from datetime import date
from pathlib import Path

from import_qianrang import (
    LIST,
    HEADERS,
    OUTPUT,
    catalog,
    clean,
    convert,
    flag,
    merge_rows,
    save_table,
)
from make_increment_prompt import annual_prompt
from reader import registration

KEY = LIST[:5]
INDEX = KEY + LIST[-5:]
DYNAMIC = KEY + "实际起飞 实际到达 飞行里程 机型 注册号 是否主飞航班 实际承运航班号 航司名称 航司二字码 返回航班号".split()
AIRFRAME = KEY + ["机型", "注册号", "返回航班号"]
LONG = next(h for h in HEADERS.values() if "动态状态" in h)
END = re.compile(r"^范围完成[ \t：:]+([0-9]+)$")


def tsv(rows):
    return "\n".join("\t".join(r) for r in rows)


def list_prompt(start, end, anchor=None):
    resume = ""
    if anchor:
        resume = f"续查时先核对上一条完整记录 {anchor}，从其下一条开始。无法定位就从首页重查，勿跳过同日其他航段。\n"
    return f"""请读取本人 {start} 至 {end} 的历史行程，按出发机场当地日期，包含首尾。只取本人已使用且有效的航段。
{resume}请自行连续翻页，保持来源顺序，覆盖整个区间后一次输出。不要查客票详情、动态或个人资料，不要运行程序。逐段抄录行程项编号和原始航班号，保留前导零。开始和结束时间填各机场当地表定时刻，跨天标志照录。缺值写 -，不要估算。
仅输出一个 TSV 表，严格使用以下表头和真实制表符。最后另起一行写“范围完成 N”，N 为整个区间的已飞总段数。没查完就写“未完成”，在完整行处暂停。
{tsv([INDEX])}
"""


def query_prompt(items, anchor=None, aircraft=False):
    target = "执飞机型和注册号" if aircraft else "航班动态"
    task = (
        "只补机型和注册号，按日期、航班号和起降机场查询执飞机型。"
        if aircraft
        else "实际起飞、实际到达保留各机场当地完整日期和时间（YYYY-MM-DDTHH:mm），注意跨日。飞行里程只取该段原始公里数。机型和注册号直接取动态，缺少时才查该段执飞机型。是否主飞航班只抄原始 true 或 false，实际承运航班号只取明确返回值，不凭共享列表推断。"
    )
    resume = f"上次最后一条完整记录为 {anchor}。本次清单已包含漏项和未完成项，仅查下列记录。\n" if anchor else ""
    return f"""请一次处理下方清单中本人的全部航段，只查{target}。请在内部自行分批，逐段串行核对，遇到个别失败继续下一段，尽量一次统一返回。不要输出过程，不要运行程序、计算或猜测，不查票价和座位。
{resume}每行前五列照抄清单。核对出发当地日期、原始航班号和起降三字码，经停只取匹配的分段。{task}最后一列填实际查询返回的航班号，不能唯一匹配时后续字段全部填 -。
只输出一张 TSV 表，使用真实制表符，缺值写 -，保留前导零。若输出受限，在完整行后暂停。表头如下。
{tsv([AIRFRAME if aircraft else DYNAMIC])}

待查清单
{tsv([KEY]+[list(row[:5]) for row in items])}
"""


def read_tables(paths, headers, log):
    for path in paths:
        header = None
        for number, raw in enumerate(path.read_text("utf-8-sig").splitlines(), 1):
            line = raw.strip(" \r")
            marker = END.fullmatch(line)
            if marker and INDEX in headers:
                log["counts"].append(int(marker[1]))
                continue
            if not line or line.startswith(chr(96) * 3):
                continue
            cells = [x.strip() for x in line.split("\t")]
            if cells in headers:
                header = cells
                continue
            if line.startswith(KEY[0]) and "\t" in line:
                raise ValueError(f"{path.name}:{number} 表头不匹配，请核实来源")
            if "\t" not in line and not re.match(r"^[0-9]", line):
                continue
            if not header or len(cells) != len(header) or not all(cells):
                log["skipped"].append([path.name, number, "残行或列数不符"])
                continue
            yield dict(zip(header, cells))


def identity(row):
    return tuple(row[k] for k in KEY)


def label(key):
    return " ".join(key)


def extract(out, year, through, lists, replies, expected=None, annual=False):
    start = date(year, 1, 1)
    if through.year != year or through < start or through > date.today():
        raise ValueError("截止日期必须在目标年内且不晚于本机今天")
    out.mkdir(parents=True, exist_ok=False)
    log = dict(
        counts=[], skipped=[], review={}, optional=[], last_list=None, last_dynamic=None
    )

    def write(name, text):
        (out / name).write_text(text, "utf8")

    def finish(stage):
        log["stage"] = stage
        write("extract-audit.json", json.dumps(log, ensure_ascii=False, indent=2))
        return stage

    if annual:
        write("annual.txt", annual_prompt(year).decode())
    if not lists:
        write("list.txt", list_prompt(start, through))
        return finish("list")
    airports, _ = catalog({})
    items = {}
    for row in read_tables(lists, [INDEX, LIST, LIST + ["分类", "变化字段或疑点"]], log):
        key = identity(row)
        uid, day, flight, a, b = key
        if "分类" in row:
            raise ValueError(f"{uid} V3 列表有变更或待核项，请先确认")
        if not re.fullmatch("[0-9]+", uid) or not re.fullmatch(
            "[A-Z0-9]{2,3}[0-9]{1,5}[A-Z]?", flight
        ):
            raise ValueError("编号或航班号异常，请核对原始列表")
        if (
            not start.isoformat() <= day <= through.isoformat()
            or date.fromisoformat(day).isoformat() != day
        ):
            raise ValueError(f"{uid} 日期范围异常")
        if any(not airports.get(k, {}).get("tz") for k in (a, b)):
            raise ValueError(f"{uid} 缺少机场时区")
        if (
            row["状态描述"] not in ("已使用", "已乘坐", "已乘机", "已出行")
            or flag(row["是否无效"]) is not False
        ):
            log["skipped"].append([uid, "状态待核"])
            continue
        item = {k: row[k] for k in INDEX}
        if uid in items and items[uid] != item:
            raise ValueError(f"{uid} 清单同号冲突，保留两份原文待核")
        items[uid] = item
        log["last_list"] = label(key)
    counts = set(log["counts"])
    if expected is not None:
        counts.add(expected)
    log["listed"] = len(items)
    save_table(
        out / "video-list.tsv", INDEX, [list(r.values()) for r in items.values()]
    )
    if len(counts) > 1 or counts and len(items) > min(counts):
        raise ValueError("清单与来源总数冲突，请核对范围")
    if not counts or len(items) != next(iter(counts)):
        write(
            "continue-list.txt",
            list_prompt(start, through, None if counts else log["last_list"]),
        )
        return finish("continue-list")
    if any(entry[-1] == "状态待核" and entry[0] not in items for entry in log["skipped"]):
        return finish("review")
    if not items:
        return finish("empty")

    details = defaultdict(list)
    for row in read_tables(replies, [DYNAMIC, AIRFRAME, LONG], log):
        key = identity(row)
        uid = key[0]
        if uid not in items or key != identity(items[uid]):
            log["skipped"].append([uid, "不属于清单或五列不匹配"])
            continue
        if row["返回航班号"] != key[2] or row.get("查询航班号", key[2]) != key[2]:
            log["skipped"].append([uid, "返回号不匹配或末行截断"])
            continue
        if "动态状态" in row and re.search("失败|未查|未命中|错误", row["动态状态"]):
            log["skipped"].append([uid, "动态查询失败"])
            continue
        if list(row) != AIRFRAME:
            log["last_dynamic"] = label(key)
        details[uid].append(row)

    missing, optional, flights, conflicts = [], [], [], []
    for uid, item in items.items():
        key = identity(item)
        if not details[uid]:
            missing.append(key)
            continue
        issues = set()
        # Merge only nonempty observations for the same verified flight.
        observations = [{k: r[k] for k in DYNAMIC if k in r} for r in details[uid]]
        dyn = merge_rows(observations, issues)
        dyn.update({"查询航班号": key[2], "动态状态": "成功"})
        if not dyn.get("实际起飞") or not dyn.get("实际到达"):
            issues.add("实际时刻缺失")
        if not dyn.get("航司名称") or dyn.get("航司二字码") != key[2][:2]:
            issues.add("航司信息待核")
        row, extra = convert(item, [dyn], airports, issues)
        try:
            tail = registration(row[13])
        except ValueError:
            tail = ""
            row[13] = ""
        if any("冲突" in x for x in issues):
            log["review"][uid] = sorted(issues)
            conflicts.append(key)
            continue
        if (
            issues == {"主飞标记或共享实际承运待核", "实际承运动态未核实"}
            and flag(dyn.get("是否主飞航班", "")) is False
            and re.fullmatch("[A-Z0-9]{2}[0-9]{1,5}[A-Z]?", extra["候选实际承运号"])
        ):
            log["review"][uid] = [f"共享承运候选 {extra['候选实际承运号']} 需确认"]
        elif issues:
            missing.append(key)
            log.setdefault("retry", {})[uid] = sorted(issues)
            continue
        if not row[12] or not tail:
            optional.append(key)
        flights.append(row)
    log.update(
        ready_rows=len(flights), pending=len(missing), optional=[k[0] for k in optional]
    )
    if optional:
        write("aircraft.txt", query_prompt(optional, aircraft=True))
    if conflicts:
        write("verify.txt", query_prompt(conflicts))
    if missing:
        write("dynamic.txt", query_prompt(missing, log["last_dynamic"]))
        return finish("dynamic")
    if len(flights) != len(items):
        return finish("review")
    save_table(out / "flights.csv", OUTPUT, flights, ",")
    return finish("review" if log["review"] else "preflight")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--year", type=int, required=True)
    p.add_argument("--through", type=date.fromisoformat)
    p.add_argument("--list", nargs="+", type=Path, default=[])
    p.add_argument("--reply", nargs="+", type=Path, default=[])
    p.add_argument(
        "--expected", type=int, help="Independently checked complete list count"
    )
    p.add_argument("--annual", action="store_true")
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    try:
        through = args.through or min(date.today(), date(args.year, 12, 31))
        print(
            extract(
                args.output,
                args.year,
                through,
                args.list,
                args.reply,
                args.expected,
                args.annual,
            )
        )
    except (OSError, ValueError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
