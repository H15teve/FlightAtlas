"""Offline acceptance tests: no real itinerary or live APP calls."""
import csv
import json
from datetime import date
import subprocess
import sys

import pytest
from video_extract import INDEX, DYNAMIC, AIRFRAME, tsv, extract
from make_increment_prompt import ROOT

END = date(2025, 12, 31)


def create(tmp_path, name, rows, suffix=""):
    path = tmp_path / name
    path.write_text(tsv(rows) + "\n" + suffix, "utf8")
    return path


def records(n):
    ids = [
        [f"{i:05}", f"2025-{1+i//28:02}-{1+i%28:02}", f"CA{i:04}", "PEK", "XMN"]
        for i in range(n)
    ]
    index = [r + ["08:00", "11:00", "0", "已使用", "false"] for r in ids]
    dynamic = [
        r
        + [
            r[1] + "T08:10",
            r[1] + "T11:12",
            "1720",
            "B738",
            "B1234",
            "true",
            "-",
            "中国国航",
            "CA",
            r[2],
        ]
        for r in ids
    ]
    return index, dynamic


def test_fifty_normal(tmp_path):
    index, dyn = records(50)
    assert len(INDEX) == 10 and len(DYNAMIC) == 15
    assert extract(tmp_path / "first", 2025, END, [], [], annual=True) == "list"
    assert {p.name for p in (tmp_path / "first").glob("*.txt")} == {
        "list.txt",
        "annual.txt",
    }
    file = create(tmp_path, "index", [INDEX] + index, "范围完成 50")
    assert extract(tmp_path / "second", 2025, END, [file], []) == "dynamic"
    prompt = (tmp_path / "second/dynamic.txt").read_text("utf8")
    assert prompt.count("\tPEK\tXMN") == 50 and "跑道" not in prompt
    full = create(tmp_path, "dyn", [DYNAMIC] + dyn)
    out = tmp_path / "third"
    assert extract(out, 2025, END, [file], [full]) == "preflight"
    assert not list(out.glob("*.txt"))
    with (out / "flights.csv").open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 50 and all(r["duration_minutes"] == "182" for r in rows)
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/generate_video.py"),
            "--input",
            str(out / "flights.csv"),
            "--year",
            "2025",
            "--plan-only",
            "--output",
            str(tmp_path / "plan"),
        ],
        check=True,
    )
    assert (
        len(
            json.loads((tmp_path / "plan/video-audit.json").read_text("utf8"))[
                "segments"
            ]
        )
        == 50
    )


def test_resume_with_holes(tmp_path):
    index, dyn = records(6)
    head = create(tmp_path, "head", [INDEX] + index[:3], "00003\t2025-")
    assert extract(tmp_path / "one", 2025, END, [head], []) == "continue-list"
    assert "00002 " in (tmp_path / "one/continue-list.txt").read_text("utf8")
    tail = create(tmp_path, "tail", [INDEX] + index[2:], "范围完成 6")
    partial = create(tmp_path, "part", [DYNAMIC, dyn[0], dyn[2], dyn[3], dyn[4][:-1]])
    assert extract(tmp_path / "two", 2025, END, [head, tail], [partial]) == "dynamic"
    p = (tmp_path / "two/dynamic.txt").read_text("utf8")
    assert p.count("\tPEK\tXMN") == 3 and "00003 " in p and "00001\t" in p
    patch = create(tmp_path, "patch", [DYNAMIC, dyn[1], dyn[4], dyn[5]])
    assert (
        extract(tmp_path / "three", 2025, END, [head, tail], [partial, patch])
        == "preflight"
    )


def test_selective_retry(tmp_path):
    idx, rows = records(5)
    file = create(tmp_path, "idx", [INDEX] + idx, "范围完成 5")
    rows[0][9] = "-"
    rows[1][7] = "-"
    rows[2][4] = "CAN"
    rows[3][-1] = "CA00"
    reply = create(tmp_path, "reply", [DYNAMIC] + rows)
    out = tmp_path / "out"
    assert extract(out, 2025, END, [file], [reply]) == "dynamic"
    assert (out / "dynamic.txt").read_text("utf8").count("\tPEK\tXMN") == 3
    assert (out / "aircraft.txt").read_text("utf8").count("\tPEK\tXMN") == 1
    corrected = records(5)[1]
    again = create(
        tmp_path,
        "again",
        [DYNAMIC]
        + corrected[1:4]
        + [AIRFRAME, corrected[0][:5] + ["B738", "B1234", "CA0000"]],
    )
    assert extract(tmp_path / "done", 2025, END, [file], [reply, again]) == "preflight"
    assert not (tmp_path / "done/aircraft.txt").exists()


def test_conflict_and_scope(tmp_path):
    idx, rows = records(2)
    file = create(tmp_path, "idx", [INDEX] + idx, "范围完成 2")
    with pytest.raises(ValueError):
        extract(tmp_path / "scope", 2025, END, [file], [], expected=3)
    reply = create(tmp_path, "r", [DYNAMIC] + rows)
    rows[0][7] = "1810"
    clash = create(tmp_path, "clash", [DYNAMIC, rows[0]])
    assert extract(tmp_path / "conflict", 2025, END, [file], [reply, clash]) == "review"
    assert not (tmp_path / "conflict/flights.csv").exists()
