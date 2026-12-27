"""Anonymous synthetic tests for FlightAtlas V3 story engine, registration hygiene, camera, and calendar."""
import json
from datetime import datetime, timedelta, timezone
from math import atan2, degrees
from types import SimpleNamespace

import numpy as np
import pytest
from generate_video import font_paths, parser
from reader import registration, registration_raw
from video_plan import (
    build_global_spin_profile,
    calendar_summary,
    camera_transition_seconds,
    plan,
    recap_gentle_spin,
    segment_camera_state,
    view_direction_angle_deg,
)
from video_scene import make_scene
from video_stories import STORY_MIN_SPACING_FRAMES, story_quota


def _args(tmp_path, recs, *extra):
    p = tmp_path / "history.json"
    p.write_text(json.dumps({"kind": "flightatlas-history", "version": 1, "records": recs}), encoding="utf-8")
    return parser().parse_args(
        ["--history", str(p), "--year", "2026", "--output", str(tmp_path / "out"), "--plan-only", *extra]
    )


def _rec(**kw):
    base = dict(
        date="2026-03-10",
        flight="DEMO1",
        departure="PEK",
        arrival="CAN",
        departure_time="09:00",
        minutes=180,
        distance=1888,
        model="B738",
        carrier="中国国航",
    )
    base.update(kw)
    return base


class _Noop:
    def __call__(self, *a):
        pass


def test_registration_normalization_and_placeholders():
    assert registration("B6593") == "B-6593"
    assert registration("b 6593") == "B-6593"
    assert registration_raw("b 6593") == "b 6593"
    # Non-Chinese registrations must not have hyphens stripped or injected
    assert registration("N123AB") == "N123AB"
    assert registration("A7-BAN") == "A7-BAN"
    assert registration("A7BAN") == "A7BAN"
    assert registration("VH-OQA") == "VH-OQA"
    for ph in ("", " ", "-", "—", "--", "N/A", "na", "NULL", "unknown", "未知", "未记录", "TBD", "待定", "?", "/"):
        assert registration(ph) == ""
        assert registration_raw(ph) == ""


@pytest.mark.parametrize(
    "n,expected",
    [(1, 1), (5, 1), (6, 2), (20, 2), (21, 3), (50, 3), (51, 4), (100, 4), (101, 5), (200, 5)],
)
def test_story_quota_boundaries(n, expected):
    assert story_quota(n) == expected


def test_registration_coverage_missing_and_msn_conflict(tmp_path):
    # All missing -> non-blocking notice, no reunion story
    recs_empty = [
        _rec(date="2026-01-10", flight="CA101", departure="PEK", arrival="CAN"),
        _rec(date="2026-05-10", flight="CA102", departure="CAN", arrival="PEK"),
    ]
    res = plan(_args(tmp_path, recs_empty))
    cov = res["audit"]["registration_coverage"]
    assert cov["total"] == 2 and cov["available"] == 0 and cov["missing_or_unverifiable"] == 2
    assert cov["notice"] == "未取得飞机注册号，本次跳过同机重逢"
    assert not any(s["kind"] == "aircraft_reunion" for s in res["audit"]["stories"]["selected"])

    # Cross-year MSN conflict disables same-aircraft stories for that tail
    recs_conflict = [
        _rec(date="2025-05-01", flight="CA101", departure="PEK", arrival="SHA", registration="B-9999", msn="1001"),
        _rec(date="2026-02-01", flight="CA102", departure="PEK", arrival="CAN", registration="B-9999", msn="2002"),
        _rec(date="2026-06-01", flight="CA103", departure="CAN", arrival="PEK", registration="B-9999", msn="2002"),
    ]
    res_c = plan(_args(tmp_path, recs_conflict))
    assert not any(s["kind"] == "aircraft_reunion" for s in res_c["audit"]["stories"]["selected"])
    assert any(sk["reason"] == "msn_conflict" for sk in res_c["audit"]["stories"]["skipped"])


def test_group_a_new_year_and_first_last_same_dep(tmp_path):
    # Actual 00:12 departure on Jan 1 triggers minute copy; scheduled-only disables it
    recs_actual = [
        _rec(date="2026-01-01", flight="DM01", departure="SGN", arrival="HAN", departure_time="00:12", minutes=96, distance=1139),
        _rec(date="2026-06-01", flight="DM02", departure="HAN", arrival="PEK", departure_time="10:00", minutes=220, distance=2300),
        _rec(date="2026-12-23", flight="DM03", departure="PEK", arrival="SGN", departure_time="18:00", minutes=280, distance=3400),
        _rec(date="2026-12-24", flight="DM04", departure="SGN", arrival="PEK", departure_time="02:37", minutes=274, distance=3400),
    ]
    res = plan(_args(tmp_path, recs_actual))
    by_kind = {s["kind"]: s for s in res["audit"]["stories"]["selected"]}
    assert by_kind["new_year_takeoff"]["title"] == "新年第 12 分钟，你已起飞"
    # Even though seg 3 arrived at SGN the day before, wording must NOT say "重返"
    fl = by_kind["first_last_same_dep"]
    assert "357 天后，再次从这里起飞" in fl["title"]
    assert "重返" not in fl["title"]
    assert fl["trigger_phase"] == "pre_takeoff"
    assert not any(e["title"] == "年度首飞" for e in res["audit"]["events"])

    # Scheduled-only Jan 1 takeoff disables minute-level New Year story
    recs_sched = [
        _rec(date="2026-01-01", flight="DM01", departure="SGN", arrival="HAN", departure_time=None, scheduled_departure="00:12", minutes=96, distance=1139),
    ]
    res_s = plan(_args(tmp_path, recs_sched))
    assert not any(s["kind"] == "new_year_takeoff" for s in res_s["audit"]["stories"]["selected"])
    assert any(sk["reason"] == "scheduled_time_only" for sk in res_s["audit"]["stories"]["skipped"])

    # Frequent base departure site (>=3 departures) must NOT trigger first_last_same_dep
    recs_base = [
        _rec(date="2026-01-10", flight="DM1", departure="PEK", arrival="CAN"),
        _rec(date="2026-05-10", flight="DM2", departure="PEK", arrival="SHA"),
        _rec(date="2026-12-10", flight="DM3", departure="PEK", arrival="CTU"),
    ]
    res_b = plan(_args(tmp_path, recs_base))
    assert not any(s["kind"] == "first_last_same_dep" for s in res_b["audit"]["stories"]["selected"])
    assert any(sk["reason"] == "frequent_departure_site" for sk in res_b["audit"]["stories"]["skipped"])


def test_group_a_roundtrip_and_yesterday_wording(tmp_path):
    # Adjacent reverse legs with same verified tail on consecutive local days -> "昨天"
    recs_adj = [
        _rec(date="2026-03-01", flight="DM1", departure="PEK", arrival="CKG", departure_time="10:00", minutes=150, registration="B-1234", msn="1001"),
        _rec(date="2026-03-02", flight="DM2", departure="CKG", arrival="PEK", departure_time="08:00", minutes=140, registration="B-1234", msn="1001"),
    ]
    res = plan(_args(tmp_path, recs_adj))
    rt = next(s for s in res["audit"]["stories"]["selected"] if s["kind"] == "same_aircraft_roundtrip")
    assert rt["title"] == "返程又坐上了 B-1234"
    assert "昨天" in rt["subtitle"]

    # Same-day reverse (<=24h, not previous local day) must NOT say "昨天"
    recs_same_day = [
        _rec(date="2026-03-01", flight="DM1", departure="PEK", arrival="CKG", departure_time="08:00", minutes=150, registration="B-5678", msn="2002"),
        _rec(date="2026-03-01", flight="DM2", departure="CKG", arrival="PEK", departure_time="15:00", minutes=140, registration="B-5678", msn="2002"),
    ]
    res_sd = plan(_args(tmp_path, recs_same_day))
    rt_sd = next(s for s in res_sd["audit"]["stories"]["selected"] if s["kind"] == "same_aircraft_roundtrip")
    assert "昨天" not in rt_sd["subtitle"]


def test_group_a_return_to_origin_short_two_leg_demoted(tmp_path):
    # Ordinary 2-leg 3-day roundtrip should be demoted below threshold
    recs_short = [
        _rec(date="2026-03-01", flight="DM1", departure="PEK", arrival="CAN"),
        _rec(date="2026-03-04", flight="DM2", departure="CAN", arrival="PEK"),
    ]
    res = plan(_args(tmp_path, recs_short))
    assert not any(s["kind"] == "return_to_origin" for s in res["audit"]["stories"]["selected"])


def test_group_a_reunion_and_partial_registration(tmp_path):
    recs = [
        _rec(date="2026-02-01", flight="CA101", departure="XMN", arrival="PEK", registration="B-6593", msn="3973"),
        _rec(date="2026-04-01", flight="CA102", departure="PEK", arrival="SHA", registration=None),
        _rec(date="2026-05-27", flight="CA103", departure="CKG", arrival="PEK", registration="B-6593", msn="3973"),
        _rec(date="2026-08-01", flight="CA104", departure="PEK", arrival="CAN", registration="B-9988", msn="4000"),
    ]
    res = plan(_args(tmp_path, recs))
    reunions = [s for s in res["audit"]["stories"]["selected"] if s["kind"] == "aircraft_reunion"]
    assert len(reunions) == 1
    assert reunions[0]["evidence"]["gap_days"] == 115
    # With partial coverage, must NOT claim "隔了 N 次" or "首次"
    import re as _re
    assert not _re.search(r"隔了\s*\d+\s*次", reunions[0]["subtitle"]) and "首次" not in reunions[0]["subtitle"]


def test_group_b_flight_reunion_preserves_leading_zero(tmp_path):
    recs = [
        _rec(date="2026-01-10", flight="DM009", departure="PEK", arrival="CAN"),
        _rec(date="2026-03-10", flight="DM100", departure="SHA", arrival="PEK"),
        _rec(date="2026-06-20", flight="DM009", departure="PEK", arrival="CAN"),
        _rec(date="2026-08-20", flight="DM200", departure="CAN", arrival="SHA"),
    ]
    res = plan(_args(tmp_path, recs))
    fr = [s for s in res["audit"]["stories"]["selected"] if s["kind"] == "flight_reunion"]
    assert len(fr) == 1 and "DM009" in fr[0]["title"]


def test_group_b_revisit_distinguishes_same_city_airports_and_transfers(tmp_path):
    # PEK vs PKX are different sites -> must NOT trigger revisit_place
    recs_city = [
        _rec(date="2026-01-10", flight="DM1", departure="CAN", arrival="PEK"),
        _rec(date="2026-09-10", flight="DM2", departure="CAN", arrival="PKX"),
    ]
    res_city = plan(_args(tmp_path, recs_city))
    assert not any(s["kind"] == "revisit_place" for s in res_city["audit"]["stories"]["selected"])

    # Same-code airport transfer HET-close (before 2026-07-01) vs HET-open (on/after) -> distinct sites
    recs_xfer = [
        _rec(date="2026-01-05", flight="DM1", departure="PEK", arrival="HET"),
        _rec(date="2026-10-05", flight="DM2", departure="PEK", arrival="HET"),
    ]
    res_xfer = plan(_args(tmp_path, recs_xfer))
    assert not any(s["kind"] == "revisit_place" for s in res_xfer["audit"]["stories"]["selected"])


def test_group_b_continuous_journey_and_exclusions(tmp_path):
    # 3 connected real legs, layovers 2h & 3h, total < 48h -> triggers
    recs_ok = [
        _rec(date="2026-03-01", flight="DM1", departure="PEK", arrival="CKG", departure_time="08:00", minutes=150),
        _rec(date="2026-03-01", flight="DM2", departure="CKG", arrival="SZX", departure_time="12:30", minutes=120),
        _rec(date="2026-03-01", flight="DM3", departure="SZX", arrival="HGH", departure_time="17:30", minutes=120),
    ]
    res_ok = plan(_args(tmp_path, recs_ok))
    cj = [s for s in res_ok["audit"]["stories"]["selected"] if s["kind"] == "continuous_journey"]
    assert len(cj) == 1 and "含候机" in cj[0]["title"]

    # Estimated/scheduled leg breaks continuity
    recs_est = list(recs_ok)
    recs_est[1] = dict(recs_est[1], departure_time=None, scheduled_departure="12:30")
    res_est = plan(_args(tmp_path, recs_est))
    assert not any(s["kind"] == "continuous_journey" for s in res_est["audit"]["stories"]["selected"])


def test_group_b_complete_history_milestone_and_first_family(tmp_path):
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({"complete_history": True}), encoding="utf-8")
    recs = [
        _rec(date="2025-05-01", flight="DM0", departure="PEK", arrival="CAN", distance=99000, model="B738"),
        _rec(date="2026-03-01", flight="DM1", departure="PEK", arrival="SHA", distance=2000, model="A359"),
    ]
    res = plan(_args(tmp_path, recs, "--config", str(cfg)))
    kinds = {s["kind"] for s in res["audit"]["stories"]["selected"]}
    assert "history_milestone" in kinds or "first_aircraft_family" in kinds
    # Annual stats remain strictly 2026-only
    assert res["audit"]["flights"] == 1 and res["audit"]["distance_km"] == 2000

    # Without complete_history=True, history claims must stay disabled
    res_no = plan(_args(tmp_path, recs))
    kinds_no = {s["kind"] for s in res_no["audit"]["stories"]["selected"]}
    assert "history_milestone" not in kinds_no and "first_aircraft_family" not in kinds_no


def test_birthday_dedup_per_day_and_toggles(tmp_path):
    recs = [
        _rec(date="2026-12-23", flight="DM1", departure="XMN", arrival="SGN", departure_time="09:00", distance=1843),
        _rec(date="2026-12-23", flight="DM2", departure="SGN", arrival="HAN", departure_time="17:00", distance=200),
    ]
    res_off = plan(_args(tmp_path, recs, "--birthday", "12-23", "--no-extra-events"))
    bday_events = [e for e in res_off["audit"]["events"] if "生日" in e["title"]]
    assert len(bday_events) == 1
    assert bday_events[0]["title"].endswith("生日航班🎂")
    assert res_off["audit"]["stories"]["enabled"] is False

    res_nostories = plan(_args(tmp_path, recs, "--birthday", "12-23", "--no-stories"))
    assert res_nostories["audit"]["stories"]["enabled"] is False
    # Short eggs (longest/shortest) remain active under --no-stories
    assert any(e["kind"] == "shortest" for e in res_nostories["audit"]["extra_events"]["selected"])


def test_camera_transition_table_and_determinism(tmp_path):
    assert camera_transition_seconds(0) == pytest.approx(0.65)
    assert camera_transition_seconds(30) == pytest.approx(0.90)
    assert camera_transition_seconds(60) == pytest.approx(1.20)
    assert camera_transition_seconds(90) == pytest.approx(1.60)
    assert camera_transition_seconds(180) == pytest.approx(2.20)

    # Identical inputs yield identical plans deterministically
    recs = [
        _rec(date="2026-01-01", flight="DM1", departure="SGN", arrival="HAN", departure_time="00:12", minutes=96, distance=1139, registration="B-1234", msn="1"),
        _rec(date="2026-06-15", flight="DM2", departure="HAN", arrival="PEK", departure_time="10:00", minutes=220, distance=2300, registration="B-1234", msn="1"),
        _rec(date="2026-12-20", flight="DM3", departure="PEK", arrival="SGN", departure_time="14:00", minutes=270, distance=3400, registration="B-5678", msn="2"),
    ]
    r1 = plan(_args(tmp_path, recs))
    r2 = plan(_args(tmp_path, recs))
    assert r1["audit"]["frames"] == r2["audit"]["frames"]
    assert r1["audit"]["stories"] == r2["audit"]["stories"]
    assert r1["audit"]["events"] == r2["audit"]["events"]


def test_calendar_tie_two_and_many_months():
    def row(m, d):
        return {"date": f"2026-{m:02d}-{d:02d}", "a": "PEK", "b": "CAN", "sites": ["PEK", "CAN"]}

    two_tie = calendar_summary([row(1, 1), row(1, 2), row(8, 1), row(8, 2), row(3, 1)], 2026)
    assert two_tie["busiest_months"] == [1, 8]
    assert "并列最繁忙" in two_tie["peak_summary_text"]

    all_eq = calendar_summary([row(m, 1) for m in range(1, 7)], 2026)
    assert all_eq["busiest_months"] == []
    assert all_eq["peak_summary_text"] == "6 个月有飞行记录"


def test_global_spin_profile_monotone_and_regional_static_fallback():
    loc = {"PEK": [116.58, 40.08], "LHR": [-0.46, 51.47], "JFK": [-73.78, 40.64], "GRU": [-46.47, -23.43]}
    rows = [{"a": "PEK", "b": "LHR"}, {"a": "LHR", "b": "JFK"}, {"a": "JFK", "b": "GRU"}]
    prof, peak = build_global_spin_profile(loc, rows, 0.0, 210, 30)
    assert len(prof) == 73
    assert prof[0][1] == 0.0 and prof[-1][1] == 360.0
    assert all(b[1] >= a[1] for a, b in zip(prof, prof[1:]))
    assert peak > 0

    # Wide equatorial spread where no gentle arc keeps all airports above dot>=0.20 -> static fallback
    wide_hem = {"A": [-78.0, 0.0], "B": [78.0, 0.0]}
    _, deg, _, can_rot = recap_gentle_spin(wide_hem, 0.0)
    assert can_rot is False and deg == 0.0


def test_freeze_random_access_matches_sequential(tmp_path):
    recs = [_rec(date="2026-01-10", flight="DM1"), _rec(date="2026-06-10", flight="DM2", departure="CAN", arrival="PEK")]
    res = plan(_args(tmp_path, recs))
    fz = res["timeline"]["outro"]["freeze"]["start"]
    last_f = res["audit"]["frames"] - 1
    lib = SimpleNamespace(path=_Noop(), paste=_Noop(), render=_Noop())
    scene = make_scene(res, lib, [], font_paths(_args(tmp_path, recs)), {})
    # Camera/light at freeze_start equals last_f
    c_fz, l_fz = scene.camera_at(fz)
    c_end, l_end = scene.camera_at(last_f)
    assert np.allclose(c_fz, c_end) and np.allclose(l_fz, l_end)
    # Seeking back to the dark Pacific cover must not reuse the frozen camera.
    cam, light = scene.camera_at(0)
    assert np.allclose(cam[:2], [-146, -5])
    assert np.allclose(light, scene.camera_at(30)[1])


def test_v4_lighting_transition_duration_and_extremes(tmp_path):
    from video_plan import analyze_lighting_transition, lighting_transition_seconds
    from video_scene import sun_transition

    # Same-day short gap: small brightness change -> no extra extension
    recs_same_day = [
        _rec(date="2026-03-01", flight="DM1", departure="PEK", arrival="CKG", departure_time="10:00", minutes=120),
        _rec(date="2026-03-01", flight="DM2", departure="CKG", arrival="PEK", departure_time="13:00", minutes=120),
    ]
    res_same = plan(_args(tmp_path, recs_same_day))
    tr_same = res_same["timeline"]["transitions"][0]
    assert tr_same["frames"] == 21
    assert "lighting" not in tr_same["extend_reason"]

    # Opposite time-of-day (day -> night): extended to >= 30 frames (1.0s) with monotone lighting_u_table
    recs_dn = [
        _rec(date="2026-03-01", flight="DM1", departure="PEK", arrival="CKG", departure_time="08:00", minutes=150),
        _rec(date="2026-03-05", flight="DM2", departure="CKG", arrival="LZY", departure_time="06:44", minutes=120),
    ]
    res_dn = plan(_args(tmp_path, recs_dn))
    tr_dn = res_dn["timeline"]["transitions"][0]
    assert tr_dn["frames"] >= 30
    assert "lighting" in tr_dn["extend_reason"]
    lut = tr_dn["lighting_u_table"]
    assert len(lut) == 33 and lut[0] == 0.0 and lut[-1] == 1.0
    assert all(b > a for a, b in zip(lut, lut[1:]))

    # Extreme 12h opposite sun vectors stay unit-norm without singularities
    t0 = datetime(2026, 6, 21, 12, 0, tzinfo=timezone.utc)
    t1 = datetime(2026, 6, 22, 0, 0, tzinfo=timezone.utc)
    for u in (0.0, 0.25, 0.5, 0.75, 1.0):
        sv = sun_transition(t0, t1, u)
        assert abs(float(np.linalg.norm(sv)) - 1.0) < 1e-9
    # Small brightness threshold check
    assert lighting_transition_seconds(0.10, 0.12, 15.0) == 0.0
    assert 1.0 <= lighting_transition_seconds(0.95, 1.10, 150.0) <= 1.35


def test_v4_staged_swap_no_overlap_across_paces():
    from video_scene import staged_swap_opacities

    for total in (30, 48, 74, 96):
        saw_blank = False
        saw_full_new = False
        for k in range(total):
            old_op, new_op = staged_swap_opacities(k, total, f_out=5, f_gap=2, f_in=6)
            assert 0.0 <= old_op <= 1.0 and 0.0 <= new_op <= 1.0
            assert old_op * new_op == 0.0, f"overlap at k={k}/{total}: {old_op}, {new_op}"
            if old_op == 0.0 and new_op == 0.0:
                saw_blank = True
            if new_op == 1.0:
                saw_full_new = True
        assert saw_blank and saw_full_new


def test_v4_revisit_intermediate_departures_demoted_and_wording(tmp_path):
    # 2 intermediate departures from SZX over 213 days -> demoted below threshold (not selected)
    recs_freq = [
        _rec(date="2026-01-04", flight="DM1", departure="HAN", arrival="SZX"),
        _rec(date="2026-03-14", flight="DM2", departure="SZX", arrival="PEK"),
        _rec(date="2026-07-16", flight="DM3", departure="SZX", arrival="PEK"),
        _rec(date="2026-08-05", flight="DM4", departure="PEK", arrival="SZX"),
    ]
    res_freq = plan(_args(tmp_path, recs_freq))
    assert not any(s["kind"] == "revisit_place" for s in res_freq["audit"]["stories"]["selected"])

    # Clean revisit with 0 intermediate departures -> "再次飞抵<地名>" with no space before city name
    recs_clean = [
        _rec(date="2026-01-10", flight="DM1", departure="PEK", arrival="SZX"),
        _rec(date="2026-04-01", flight="DM2", departure="SHA", arrival="CAN"),
        _rec(date="2026-08-10", flight="DM3", departure="PEK", arrival="SZX"),
        _rec(date="2026-10-01", flight="DM4", departure="CTU", arrival="CAN"),
    ]
    res_clean = plan(_args(tmp_path, recs_clean))
    rv = [s for s in res_clean["audit"]["stories"]["selected"] if s["kind"] == "revisit_place"]
    assert len(rv) == 1
    assert "再次飞抵深圳" in rv[0]["title"]
    assert "抵达 " not in rv[0]["title"]

@pytest.mark.parametrize("older", [False, True])
def test_revisit_or_older_plane_supersedes_tenth_segment(tmp_path, older):
    records = [
        _rec(date=f"2026-02-{i:02}", flight=f"DM{i}") for i in range(1, 10)
    ]
    if not older:
        records.extend([
            _rec(date="2024-08-08", departure="WUX", arrival="HKG"),
            _rec(date="2024-08-10", departure="HKG", arrival="FOC"),
            _rec(date="2027-01-01", departure="HKG", arrival="PEK"),
        ])
    records.append(_rec(date="2026-07-19", departure="HKG", arrival="PEK",
                        delivery="1991-01-10" if older else None))
    audit = plan(_args(tmp_path, records, "--birthday", "1999-01-01"))["audit"]
    titles = [ev["title"] for ev in audit["events"] if ev["segment"] == 10]
    assert audit["flights"] == 10
    assert ("这架飞机比我还大！👴" if older else "时隔 708 天，再访香港") in titles
    assert not any("第 10 次飞行" in t for t in titles)


def test_recent_departure_resets_revisit_clock(tmp_path):
    records = [
        _rec(date="2025-01-01", departure="PEK", arrival="HKG"),
        _rec(date="2025-12-20", departure="HKG", arrival="SHA"),
        _rec(date="2026-01-01", departure="SZX", arrival="HKG"),
    ]
    audit = plan(_args(tmp_path, records))["audit"]
    assert not any(s["kind"] == "revisit_place" for s in audit["stories"]["selected"])
