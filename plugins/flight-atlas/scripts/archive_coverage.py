"""Plan source-specific V3 queries from the verified list and saved responses."""
import re
from collections import defaultdict

from make_increment_prompt import generate


def status_ok(value):
    return bool(value and not re.search(r"失败|未查|未完成|错误|关联失败|待核|^\[|^--?$", value))


def missing_sources(rows, issues):
    # An explicit empty result is distinct from an unqueried source.
    def present(field, marker=None):
        return any(
            (not marker or marker in r) and status_ok(r.get(field)) for r in rows
        )

    ticket = present("详情状态")
    dynamic = any(
        status_ok(r.get("动态状态")) and r.get("返回航班号") == r.get("查询航班号") == r["原始航班号"]
        for r in rows
    )
    if not ticket or not dynamic:
        yield "01", "全部" if not (ticket or dynamic) else ("航班动态" if ticket else "行程详情")
    if dynamic and any(
        x.startswith(
            ("实际缺少", "实际时长", "里程待核", "实际时间格式", "实际起飞冲突", "实际到达冲突", "飞行里程冲突", "主飞标记")
        )
        for x in issues
    ):
        yield "01", "航班动态"
    if ticket and any(
        x.startswith(("票价分项", "明细机票价格冲突", "燃油费冲突", "民航基金冲突")) for x in issues
    ):
        yield "01", "行程详情"

    fields = [("机型查询状态", "执飞机型"), ("体验状态", "机上体验"), ("指引状态", "登机到达指引"), ("查询状态", "座位图")]
    absent = [
        name
        for field, name in fields
        if not present(field, "座位图查询号" if name == "座位图" else None)
    ]
    if len(absent) == len(fields):
        yield "02", "全部"
    else:
        for name in absent:
            yield "02", name
        if any(x in issues for x in ("注册号冲突", "机型冲突")):
            yield "02", "执飞机型"

    chain = [r for r in rows if "来源" in r and "查询状态" in r]
    if not chain:
        yield "03", "全部"
    else:
        # Do not automatically retry permanent denials or expired sources.
        failed = {
            r["来源"]
            for r in chain
            if not status_ok(r["查询状态"])
            and not re.search("不可重试|超出日期|过期|无权限", r["错误提示"] + r["查询状态"])
        }
        sources = {"普通航班状态链", "普通状态链", "扩展状态链", "前序执飞链", "按注册号当日执飞列表", "机上体验", "座位图"}
        for name in sorted(failed):
            if not any(r["来源"] == name and status_ok(r["查询状态"]) for r in chain):
                yield "03", name if name in sources else "失败的运行记录来源"


def plan(output, history, records, issues, save_table, header):
    groups = defaultdict(list)
    for item in history:
        uid = item[0]
        for key in sorted(set(missing_sources(records[uid], issues[uid]))):
            groups[key].append(item)
    manifest = []
    for i, ((key, source), items) in enumerate(sorted(groups.items()), 1):
        stem = f"archive-{key}-{i:02}"
        path = output / (stem + ".tsv")
        save_table(path, header, items)
        (output / (stem + ".txt")).write_text(
            generate(key, path, source=source), "utf8"
        )
        manifest.append({"来源": source, "提示词": stem + ".txt", "航段数": len(items)})
    return manifest
