"""Synthetic V3 responses only."""
import json
import subprocess
import sys
from datetime import date
from zoneinfo import ZoneInfo

import pytest

from import_qianrang import HEADERS, LIST, fare, instant, run
from make_increment_prompt import ROOT, generate
from reader import read_flights


def table(column, values, key="001"):
    header = next(h for h in HEADERS.values() if column in h)
    fields = [key, "2026-06-01", "CA0010", "HND", "PEK"]
    return (
        "\t".join(header)
        + "\n"
        + "\t".join(fields + [values.get(k, "[缺失]") for k in header[5:]])
    )


def reply(tmp_path, **extra):
    item = table(
        "列表航司", dict(开始时间="23:00", 结束时间="01:00", 跨天标志="1", 状态描述="已使用", 是否无效="false")
    )
    values = dict(
        查询航班号="CA0010",
        动态状态="成功",
        返回航班号="CA0010",
        是否主飞航班="true",
        实际起飞="2026-06-01 23:10",
        实际到达="2026-06-02 01:20",
        飞行里程="2100",
        机型="B738",
        注册号="B-1234",
    )
    values.update(extra)
    ticket = table(
        "详情状态", dict(详情状态="成功", 明细机票价格="550CNY", 燃油费="0CNY", 民航基金="50CNY", 座位号="18A")
    )
    path = tmp_path / "page.txt"
    path.write_text(
        "表一\n```tsv\n"
        + item
        + "\n```\n"
        + ticket
        + "\n"
        + table("动态状态", values)
        + "\n清单结束",
        "utf8",
    )
    return path


@pytest.mark.parametrize(
    "flag,code,expected",
    [
        ("true", "CA", "中国国航"),
        ("false", "CA", ""),
        ("[缺失]", "CA", ""),
        ("true", "ZH", None),
    ],
)
def test_dynamic_carrier(tmp_path, flag, code, expected):
    import csv

    page = reply(tmp_path, 是否主飞航班=flag, 航司名称="中国国航", 航司二字码=code)
    out = tmp_path / "import"
    assert run([page], out, complete=True) == (expected is not None)
    if expected is not None:
        with (out / "flights.csv").open(encoding="utf-8-sig") as f:
            assert next(csv.DictReader(f))["实际承运航司"] == expected


def test_local_pipeline(tmp_path):
    page = reply(tmp_path)
    out = tmp_path / "import"
    assert run([page, page], out, complete=True)
    data = json.loads((out / "audit.json").read_text("utf8"))["航段"]
    assert len(data) == 1 and data[0]["实际分钟"] == 190 and data[0]["表定分钟"] == 180
    assert data[0]["三项票价合计"] == "600CNY" and not data[0]["待核"]
    csv = out / "flights.csv"
    assert "18A" not in csv.read_text("utf8")
    assert read_flights(csv, {})[0][0]["flight"] == "CA0010"
    prompt = generate("00", out / "history.tsv", date(2026, 6, 8), date(2026, 6, 10))
    assert "开始日期=2026-06-01" in prompt and "001\t2026" in prompt
    assert "补查来源=座位图" in generate("02", out / "history.tsv", source="座位图")
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/generate_video.py"),
            "--input",
            str(csv),
            "--year",
            "2026",
            "--plan-only",
            "--output",
            str(tmp_path / "plan"),
        ],
        check=True,
    )
    assert (tmp_path / "plan/video-audit.json").exists()
    update = reply(tmp_path, 注册号="[未查]", 飞行里程="[失败]")
    assert run([update], tmp_path / "next", complete=True, base=out)
    assert (tmp_path / "next/flights.csv").read_bytes() == csv.read_bytes()


def test_conflict_and_partial(tmp_path):
    page = reply(tmp_path)
    assert not run([page], tmp_path / "partial")
    other = tmp_path / "other"
    other.write_text(page.read_text("utf8").replace("PEK", "CAN"), "utf8")
    assert not run([page, other], tmp_path / "bad", complete=True)
    assert not (tmp_path / "bad/flights.csv").exists()
    other.write_text(page.read_text("utf8").replace("001\t2026", "2026"), "utf8")
    with pytest.raises(ValueError):
        run([other], tmp_path / "truncated")


def test_guardrails(tmp_path):
    page = reply(tmp_path, 实际到达="01:20", 是否主飞航班="false", 实际承运航班号="NH001")
    run([page], tmp_path / "out", complete=True)
    row = json.loads((tmp_path / "out/audit.json").read_text("utf8"))["航段"][0]
    assert row["实际分钟"] == "" and row["候选实际承运号"] == "NH001" and row["待核"]
    for raw in ["2026-11-01 01:30", "2026-03-08 02:30"]:
        with pytest.raises(ValueError):
            instant(raw, ZoneInfo("America/New_York"))
    assert fare(dict(明细机票价格="100CNY", 燃油费="50USD", 民航基金="0CNY")) is None
    assert fare(dict(明细机票价格="100", 燃油费="0")) is None


def test_page_gate_and_batches(tmp_path):
    header = next(h for h in HEADERS.values() if "分类" in h)
    page = tmp_path / "page"
    values = dict(开始时间="09:00", 结束时间="11:00", 跨天标志="0", 状态描述="已使用", 是否无效="false")
    lines = ["\t".join(LIST)] + [
        table("列表航司", values, str(i)).splitlines()[-1] for i in range(4)
    ]
    lines += ["\t".join(header), "未完成，下一页2"]
    page.write_text("\n".join(lines), "utf8")
    assert not run([page], tmp_path / "partial", complete=True)
    assert not list((tmp_path / "partial").glob("batch-*.tsv"))
    for source in ("01", "02", "03"):
        (prompt,) = (tmp_path / "partial").glob(f"archive-{source}-*.txt")
        assert prompt.read_text("utf8").count("\t2026-06-01\tCA0010\t") == 4
    with pytest.raises(ValueError):
        run([page], tmp_path / "next", base=tmp_path / "partial")
    lines[-1] = "范围完成"
    page.write_text("\n".join(lines), "utf8")
    assert run([page], tmp_path / "full", complete=True)


def test_timezone_and_operator_conflict(tmp_path):
    page = reply(tmp_path, 出发时区="UTC+08:00", 实际承运航班号="NH001")
    assert not run([page], tmp_path / "out", complete=True)
    pending = (tmp_path / "out/pending.tsv").read_text("utf8")
    assert "出发时区冲突" in pending and "主飞与实际承运号冲突" in pending


def test_archive_all_then_only_misses(tmp_path):
    values = dict(开始时间="09:00", 结束时间="11:00", 跨天标志="0", 状态描述="已使用", 是否无效="false")
    page = tmp_path / "list"
    page.write_text("\n".join(table("列表航司", values, str(i)) for i in range(50)), "utf8")
    out = tmp_path / "coverage"
    run([page], out)
    prompts = json.loads((out / "audit.json").read_text("utf8"))["按来源补查"]
    assert len(prompts) == 3 and all(r["航段数"] == 50 for r in prompts)
    for rec in prompts:
        prompt = (out / rec["提示词"]).read_text("utf8")
        assert prompt.count("\t2026-06-01\tCA0010\t") == 50
        assert "最多3段" not in prompt
    ticket = tmp_path / "tickets"
    data = dict(详情状态="成功", 明细机票价格="100", 燃油费="0", 民航基金="0")
    ticket.write_text(
        "\n".join(table("详情状态", data, str(i)) for i in range(49)) + "\n49\t2026-0",
        "utf8",
    )
    run([page, ticket], tmp_path / "gaps")
    log = json.loads((tmp_path / "gaps/audit.json").read_text("utf8"))
    assert log["截断"]
    first = [r for r in log["按来源补查"] if r["提示词"].startswith("archive-01")]
    assert sorted((x["来源"], x["航段数"]) for x in first) == [("全部", 1), ("航班动态", 49)]


def test_archive_missing_seat_only():
    from archive_coverage import missing_sources

    rows = [
        {"机型查询状态": "成功", "体验状态": "成功", "指引状态": "成功"},
        {"座位图查询号": "CA0001", "查询状态": "失败"},
    ]
    assert [s for k, s in missing_sources(rows, set()) if k == "02"] == ["座位图"]
