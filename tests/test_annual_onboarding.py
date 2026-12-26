"""Check year-specific prompts and optional data recovery."""
import json
import subprocess
import sys

from build import BASE
from video_plan import load_optional_annual_report


def test_year_prompt_cli(tmp_path):
    target = tmp_path / "annual.txt"
    cmd = [sys.executable, str(BASE / "scripts/make_increment_prompt.py"),
           "--annual-year", "2024", "--output", str(target)]
    subprocess.run(cmd, check=True)
    text = target.read_text("utf-8")
    assert "2024" in text and "{{YEAR}}" not in text and "2026" not in text
    template = json.loads(text.splitlines()[-1])
    assert template["percentile"]["value"] is None
    for key in ("delaySummary", "waitingSummary", "waitingStories", "flytiReq"):
        assert template[key] is None and key in text.rstrip().rsplit("\n", 1)[0]
    assert "不要运行程序" in text and "LONG_WAIT" in text
    out = tmp_path / "quick"
    subprocess.run([sys.executable, str(BASE / "scripts/video_extract.py"),
                    "--year", "2024", "--annual", "--output", str(out)], check=True)
    assert (out / "annual.txt").read_text("utf-8") == text
    assert subprocess.run(cmd, capture_output=True).returncode == 2


def test_optional_reply_is_scoped_and_nonblocking(tmp_path):
    path = tmp_path / "annual.json"
    record = {"year": 2024, "percentile": {"year": 2024, "metric": "飞行里程",
              "population": "平台用户", "value": 92}}
    path.write_text("```json\n" + json.dumps(record) + "\n```", "utf-8")
    report, _, _ = load_optional_annual_report(path, 2024, "export", [])
    assert report["percentile"]["value"] == 92
    for bad in [dict(record, year=2023), None, "{"]:
        path.write_text(bad if isinstance(bad, str) else json.dumps(bad), "utf-8")
        report, cues, warnings = load_optional_annual_report(path, 2024, "export", [])
        assert not report and not cues and warnings


def test_quoted_report_and_codeshare(tmp_path):
    path = tmp_path / "annual.json"
    row = dict(f="CA1234", raw_flight="ZH9999", a="SZX", b="PEK", date="2025-01-03", row=1)
    event = dict(date=row["date"], flight="ZH9999", departure="SZX", arrival="PEK")
    report = dict(year=2025, percentile={"年份":2025,"metric":"飞行里程","popu纬度ion":None,
                  "选中值":93.42,"匹配文本":"超全国用户 93.42%{-0.3%}"},
                  max_temp_diff=dict(event,value_c=20),
                  waiting_record=dict(event,minutes=None,text="超长待机5h17min。当天航旅用户最长候机时长为4h10min"))
    path.write_text(json.dumps(report), "utf8")
    accepted, _, warnings = load_optional_annual_report(path,2025,"export",[row])
    assert not warnings and accepted["percentile"]["population"]=="全国用户"
    assert accepted["waiting_record"]["minutes"]==317 and accepted["max_temp_diff"]["segment"]==1
    report["percentile"]["选中值"]=92
    path.write_text(json.dumps(report), "utf8")
    accepted, _, warnings = load_optional_annual_report(path,2025,"export",[row,dict(row,f="ZH9999")])
    assert accepted["percentile"] is None and accepted["max_temp_diff"] is None
    assert accepted["waiting_record"] is None and len(warnings)==3


def test_mileage_cohort_requires_matching_indicator_and_quote(tmp_path):
    path = tmp_path / "report.json"
    pct = dict(year=2025, metric="超全国用户", population="全国用户", value=91.5)
    for indicator, quote, ok in [(91.5, "flownMileagePercent 91.5", True),
                                 (92, "flownMileagePercent 91.5", False),
                                 (91.5, "flightCountPercent 91.5", False),
                                 (91.5, "flownMileagePercent 90", False),
                                 (None, "flownMileagePercent 91.5", False)]:
        data = dict(year=2025, percentile=dict(pct, text="超全国用户 91.5%；" + quote),
                    flytiReq={"indicators": {"flownMileagePercent": indicator}})
        path.write_text(json.dumps(data), "utf8")
        report, _, warnings = load_optional_annual_report(path, 2025, "export", [])
        assert bool(report["percentile"]) == ok and bool(warnings) != ok
