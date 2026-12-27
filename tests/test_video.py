import json
from pathlib import Path
import pytest
from build import BASE
from generate_video import logos, parse_frame_range, parser, resolve_award_assets, run
from video_plan import (
    apply_extra_events,
    aircraft_awards,
    birthday,
    calendar_summary,
    compute_seasons,
    distance_comparison,
    load_optional_annual_report,
    plan,
    progress,
    timeline,
    winners,
)
from video_scene import sun, interpolate, landing_intensity
from datetime import datetime, timezone
import numpy as np


def args(tmp_path, *extra):
    return parser().parse_args(
        [
            "--input",
            str(BASE / "examples/sample.csv"),
            "--year",
            "2025",
            "--output",
            str(tmp_path / "out"),
            "--plan-only",
            *extra,
        ]
    )


def history(tmp_path, records, *extra):
    p = tmp_path / "flight-history.json"
    p.write_text(json.dumps(dict(kind="flightatlas-history", version=1, records=records)))
    return args(tmp_path, "--history", str(p), *extra)


def record(**extra):
    return dict(
        dict(
            date="2025-02-28",
            flight="DEMO1",
            departure="PEK",
            arrival="XMN",
            distance=1600,
            minutes=150,
            model="B738",
            carrier="厦门航空",
            departure_time="23:30",
        ),
        **extra,
    )


@pytest.mark.parametrize("preset,size", [("720p", (720, 1280)), ("1080p", (1080, 1920)), ("4k", (2160, 3840))])
def test_portrait_keeps_timeline(tmp_path, preset, size):
    default = plan(args(tmp_path, "--resolution", preset))["audit"]
    vertical = plan(args(tmp_path, "--resolution", preset, "--orientation", "portrait"))["audit"]
    assert default["orientation"] == "landscape"
    assert default["resolution"] == size[::-1]
    assert vertical["orientation"] == "portrait"
    assert vertical["resolution"] == size
    assert vertical["timeline"] == default["timeline"]


def test_plan_without_graphics_or_network(tmp_path):
    a = args(tmp_path, "--birthday", "02-02", "--resolution", "4K")
    data = run(a)["audit"]
    assert data["flights"] == 10 and data["distance_km"] == 13350 and data["minutes"] == 1440
    assert data["types"] == 7 and data["carriers"] == 7
    assert data["top_routes"] == [(("PEK", "XMN"), 3)]
    assert data["resolution"] == (3840, 2160)
    assert {1, 2, 10}.issubset({e["segment"] for e in data["events"]})
    assert any(e["title"] == "生日快乐🎂" for e in data["events"])
    assert data["calendar"]["flight_days"] == 10
    assert data["timeline"]["total_frames"] == data["frames"]
    assert list(a.output.iterdir()) == [a.output / "video-audit.json"]
    with pytest.raises(ValueError, match="输出目录"):
        run(a)


def test_filter_sort_rollover_and_birthday(tmp_path):
    records = [
        record(date="2024-02-29", distance=None),
        record(),
        record(flight="DEMO2", departure_time="10:20"),
    ]
    result = plan(history(tmp_path, records))
    assert [r["f"] for r in result["rows"]] == ["DEMO2", "DEMO1"]
    assert result["rows"][1]["landing"] == "02:00 +1"
    assert result["audit"]["events"][0]["title"] == "年度首飞"
    assert birthday("02-29") == "02-29"
    with pytest.raises(ValueError):
        birthday("02-30")
    with pytest.raises(ValueError, match="没有"):
        plan(args(tmp_path, "--year", "2020"))


@pytest.mark.parametrize(
    "bad,reason",
    [
        (dict(date="2025-03"), "日期"),
        (dict(codeshare=True), "共享"),
        (dict(departure_time=None), "起飞"),
        (dict(minutes=None), "时长"),
        (dict(distance=None), "里程"),
        (dict(arrival="PEK"), "同机场"),
    ],
)
def test_invalid_rows_block_render(tmp_path, bad, reason):
    with pytest.raises(ValueError, match=reason):
        plan(history(tmp_path, [record(**bad)]))


def test_cross_zone_clocks(tmp_path):
    r = record(departure="IST", arrival="BEG", departure_time="20:07", arrival_time="19:23", minutes=1396)
    row = plan(history(tmp_path, [r], "--duration-source", "clocks"))["rows"][0]
    assert row["minutes"] == 76 and row["landing"] == "19:23"
    assert row["start"].endswith("17:07:00+00:00")
    assert plan(history(tmp_path, [r]))["rows"][0]["minutes"] == 1396


def test_mixed_miles_and_codes(tmp_path):
    cache = tmp_path / "cache.json"
    cache.write_text(
        json.dumps(
            {
                "records": {
                    "BJS-XMN": {
                        "tpm_miles": 1000,
                        "basis": "IATA TPM",
                        "source": "synthetic",
                        "queried_on": "2025-01-02",
                    }
                }
            }
        )
    )
    opts = ["--tpm-cache", str(cache), "--distance-source"]
    assert plan(history(tmp_path, [record()], *opts, "tpm"))["audit"]["distance_km"] == 1609
    assert (
        plan(
            history(tmp_path, [record(), record(flight="DEMO3", distance=None)], *opts, "export-then-tpm")
        )["audit"]["distance_km"]
        == 3209
    )
    with pytest.raises(ValueError, match="TPM"):
        plan(history(tmp_path, [record()], "--distance-source", "tpm"))


def test_simultaneous_events_do_not_overlap():
    rows = [
        dict(
            model="未记录",
            airline="未记录",
            date="2025-02-28",
            a="PEK",
            b="CAN",
            group="未加入三大联盟",
            km=10001,
            minutes=601,
        )
        for _ in range(10)
    ]
    starts, events, hist = timeline(rows, "02-28")
    cues = events[9]
    assert len(cues) == 3 and "生日" in cues[0]["title"]
    assert all(c["pause"] == 0 for c in cues)
    assert all(x["end"] <= y["trigger"] for x, y in zip(cues, cues[1:]))
    assert cues[-1]["end"] <= starts[-1] - starts[-2]
    travel = rows[-1]["travel"]
    assert all(
        progress(rows[-1], j, cues) < progress(rows[-1], j + 1, cues)
        for j in range(10, 10 + travel)
    )
    for cue in cues:
        if cue["ratio"] is not None:
            assert progress(rows[-1], cue["trigger"], cues) >= cue["ratio"]
    assert hist[-1]["PEK", "CAN"]["未加入三大联盟"] == 10
    assert rows[-1]["types"] == rows[-1]["carriers"] == 0
    assert winners(["A", "B", "A", "B", "未记录"]) == [("A", 2), ("B", 2)]


def test_geometry_and_annual_membership(tmp_path):
    assert interpolate(np.array([179.0]), np.array([-179.0]), 0.5)[0] == 180
    assert np.isclose(np.linalg.norm(sun(datetime(2024, 2, 29, tzinfo=timezone.utc))), 1)
    cfg = tmp_path / "config.json"
    cfg.write_text(
        json.dumps(
            {
                "alliance_memberships": [
                    dict(
                        carrier="示例航空",
                        alliance="天合联盟",
                        source="synthetic",
                        checked_on="2030-12-31",
                        **{"from": "2029-01-01"},
                    )
                ]
            }
        )
    )
    r = record(date="2030-01-01", carrier="示例航空")
    assert (
        plan(history(tmp_path, [r], "--year", "2030", "--config", str(cfg)))["rows"][0]["group"] == "天合联盟"
    )
    assert plan(history(tmp_path, [r], "--year", "2030"))["rows"][0]["group"] == "归属待核验"


def test_aircraft_and_delay(tmp_path):
    records = [
        record(
            delivery="2025-01-23",
            arrival_time="02:00",
            scheduled_departure="22:30",
            scheduled_arrival="01:00",
        ),
        record(delivery="1999-01-02", flight="DEMO2", arrival_time="02:00", scheduled_arrival="01:01"),
        record(delivery="2025-01-22", flight="DEMO3", arrival_time="00:30", scheduled_arrival="23:25"),
    ]
    a = plan(history(tmp_path, records, "--birthday", "2000-02-28"))
    assert [r["special"] for r in a["rows"]] == [["崭新出厂", "晚到 60 分钟"], ["这架飞机比我还大！👴"], ["超绝大延误"]]
    assert a["rows"][0]["arrival_delay_verifiable"] is True
    assert a["rows"][2]["arrival_delay_verifiable"] is False
    assert "2000-02-28" not in json.dumps(a["audit"])
    assert not plan(history(tmp_path, records, "--birthday", "02-28"))["rows"][1]["special"]
    for i, cues in a["events"].items():
        assert all(x["end"] <= y["trigger"] for x, y in zip(cues, cues[1:]))
        assert cues[-1]["end"] <= a["starts"][i + 1] - a["starts"][i]


def test_annual_farewell_and_cutover(tmp_path):
    records = [
        record(date="2026-11-24", arrival="HET"),
        record(date="2026-11-25", departure="HET", departure_time="18:00", flight="OZ1", carrier="韩亚航空"),
        record(date="2026-11-25", arrival="HET", flight="OZ2", carrier="韩亚航空"),
        record(date="2026-11-27", departure="呼和浩特盛乐", flight="MF3"),
        record(date="2026-11-28", departure="XMN", arrival="PEK", flight="MF4"),
    ]
    a = plan(history(tmp_path, records[::-1], "--year", "2026"))
    assert [r["special"] for r in a["rows"]] == [[], ["再见白塔👋"], ["启航盛乐🛫", "再见韩亚👋"], [], ["再见高崎👋"]]
    assert a["loc"]["HET-open"] != a["loc"]["HET-close"]
    assert a["rows"][0]["map_labels"] == ["北京首都", "呼和浩特白塔"]
    assert a["rows"][2]["map_labels"] == ["北京首都", "呼和浩特盛乐"]
    assert a["rows"][0]["arr"] == "呼和浩特白塔"
    assert a["rows"][2]["arr"] == "呼和浩特盛乐"
    assert a["rows"][-1]["group"] == "天合联盟"
    assert a["audit"]["airports"] == 4


def test_new_airports(tmp_path):
    names = {"LTJ": "轮台", "BFY": "滕湖", "ZZH": "翼云", "DXN": "诺伊达", "JJU": "卡科尔托克"}
    for code, name in names.items():
        r = record(date="2026-12-20", arrival=code)
        a = plan(history(tmp_path, [r], "--year", "2026"))
        assert a["rows"][0]["special"] == [f"启航{name}🛫"]


def test_landing_light_outlasts_ring():
    assert landing_intensity(-1) == 0
    assert 0 < landing_intensity(0) < landing_intensity(2) == 1
    assert all(landing_intensity(i) > landing_intensity(i + 1) for i in range(2, 24))
    assert landing_intensity(18) > 0
    assert landing_intensity(24) == 0


@pytest.mark.parametrize("minutes, value", [(30, "0.5"), (1440, "24"), (11040, "184"), (8465, "141.1")])
def test_total_hours_in_recap(minutes, value):
    from video_plan import recap_duration
    assert recap_duration(minutes) == {"value": value, "unit": "小时"}


def test_city_alias_preserves_distinct_airports():
    from video_plan import map_labels
    row = dict(a="IST", b="SAW", dep="伊斯坦布尔", arr="伊斯坦布尔")
    config = {"map_city_names": {"IST": "伊斯坦布尔", "SAW": "伊斯坦布尔"}}
    map_labels([row], {"transfers": set()}, config)
    assert row["departure_city"] == "伊斯坦布尔"
    assert row["map_labels"] == ["伊斯坦布尔新机场", "伊斯坦布尔萨比哈"]
    assert row["map_label_sources"] == ["multiple", "multiple"]
    config["airport_display_names"] = {"IST": "自定义机场名"}
    map_labels([row], {"transfers": set()}, config)
    assert row["map_labels"][0] == "自定义机场名"
    assert row["map_label_sources"][0] == "airport_display_names"


def test_airport_labels_without_other_airports_in_year(tmp_path):
    records = [
        record(departure=a, arrival=b, flight=f"DEMO{i}")
        for i, (a, b) in enumerate(
            [
                ("PKX", "CAN"),
                ("SHA", "PVG"),
                ("HND", "NRT"),
                ("CTU", "TFU"),
                ("SZX", "HET"),
            ]
        )
    ]
    rows = plan(history(tmp_path, records))["rows"]
    by_route = {(r["a"], r["b"]): r["map_labels"] for r in rows}
    assert by_route == {
        ("PKX", "CAN"): ["北京大兴", "广州"],
        ("SHA", "PVG"): ["上海虹桥", "上海浦东"],
        ("HND", "NRT"): ["东京羽田", "东京成田"],
        ("CTU", "TFU"): ["成都双流", "成都天府"],
        ("SZX", "HET"): ["深圳", "呼和浩特白塔"],
    }
    assert all(not r["special"] for r in rows)


def test_xiamen_transfer_dates(tmp_path):
    records = [
        record(date="2027-01-20", departure_time="18:30"),
        record(date="2027-01-21", departure_time="10:00", flight="DEMO2"),
        record(date="2027-01-22", departure_time="11:30", departure="HET", flight="DEMO3"),
    ]
    a = plan(history(tmp_path, records, "--year", "2027"))
    old, new, later = a["rows"]
    assert old["map_labels"] == ["北京首都", "厦门高崎"]
    assert new["map_labels"] == ["北京首都", "厦门翔安"]
    assert later["map_labels"] == ["呼和浩特盛乐", "厦门翔安"]
    assert old["special"] == ["再见高崎👋"] and new["special"] == ["启航翔安🛫"] and not later["special"]
    assert a["loc"]["XMN-close"] != a["loc"]["XMN-open"]
    assert any("计划转场" in w["reason"] for w in a["audit"]["warnings"])


@pytest.mark.parametrize(
    "day,dep,arr,start,end,arrival,minutes,display",
    [
        ("2025-12-31", "JFK", "LHR", "20:00", "08:00", "2026-01-01", 420, "08:00 +1"),
        ("2025-02-01", "HND", "LAX", "00:30", "16:30", "2025-01-31", 540, "16:30 -1"),
        ("2025-02-01", "LAX", "HND", "23:30", "04:30", "2025-02-03", 720, "04:30 +2"),
        ("2025-06-15", "LHR", "PEK", "17:30", "10:30", "2025-06-16", 600, "10:30 +1"),
    ],
)
def test_international_arrival_dates(tmp_path, day, dep, arr, start, end, arrival, minutes, display):
    r = record(
        date=day, departure=dep, arrival=arr, departure_time=start, arrival_time=end, minutes=minutes
    )
    for mode in ("clocks", "report"):
        a = plan(history(tmp_path, [r], "--duration-source", mode))
        row = a["rows"][0]
        assert (row["landing"], row["arrival_date"], row["minutes"]) == (display, arrival, minutes)
        assert progress(row, row["landing_frame"], a["events"][0]) == 1
        assert not a["audit"]["warnings"]


def test_international_delay_at_midnight(tmp_path):
    r = record(
        departure="ICN",
        arrival="PEK",
        departure_time="22:30",
        arrival_time="00:30",
        scheduled_departure="21:30",
        scheduled_arrival="23:20",
        arrival_date="2025-03-01",
    )
    a = plan(history(tmp_path, [r], "--duration-source", "clocks"))
    row = a["rows"][0]
    assert row["arrival_local"] == "2025-03-01T00:30:00+08:00"
    assert row["minutes"] == 180 and row["arrival_delay_minutes"] == 70
    assert row["arrival_delay_verifiable"] is True
    assert row["special"] == ["晚到 70 分钟"]
    r["minutes"] = 180 + 1440
    assert any("日期" in w["reason"] for w in plan(history(tmp_path, [r]))["audit"]["warnings"])


@pytest.mark.parametrize(
    "km,expected",
    [
        (100118, "相当于绕地球 2.5 圈"),
        (40075, "相当于绕地球 1 圈"),
        (40074, "相当于乘坐京沪高铁全程 30.4 次"),
        (13350, "相当于乘坐京沪高铁全程 10.1 次"),
        (1318, "相当于乘坐京沪高铁全程 1 次"),
    ],
)
def test_recap_comparison(km, expected):
    assert distance_comparison(km)["text"] == expected


def test_recap_cities_and_airport_names(tmp_path):
    rows = [record(arrival="CAN"), record(departure="PKX", arrival="CAN", flight="DEMO2")]
    audit = plan(history(tmp_path, rows))["audit"]
    assert (audit["countries"], audit["cities"], audit["airports"]) == (1, 2, 3)
    assert audit["segments"][0]["arr"] == "广州白云"
    assert audit["segments"][0]["map_labels"] == ["北京首都", "广州"]


def test_qatar_full_year(tmp_path):
    rows = [
        record(date=day, flight="QR893", departure="PKX", arrival="DOH", carrier="卡塔尔航空")
        for day in ("2026-01-19", "2026-07-06", "2026-12-01")
    ]
    audit = plan(history(tmp_path, rows, "--year", "2026"))["audit"]
    assert audit["alliance"]["counts"] == {"寰宇一家": 3}


def test_legacy_toggles_match_original_timeline(tmp_path):
    a_off = args(
        tmp_path, "--birthday", "02-02", "--no-seasons", "--no-calendar", "--no-extra-events"
    )
    a_off.output = tmp_path / "off"
    res_off = run(a_off)
    assert res_off["audit"]["seasons"]["count"] == 0
    assert res_off["timeline"]["outro"]["calendar"]["enabled"] is False
    assert res_off["audit"]["frames"] == res_off["starts"][-1] + 396
    assert res_off["audit"]["extra_events"]["selected"] == []
    assert [e["segment"] for e in res_off["audit"]["events"]] == [1, 2, 10]


def test_single_segment_and_same_day_dedup(tmp_path):
    single = plan(history(tmp_path, [record(registration=None)]))
    assert single["audit"]["seasons"]["count"] == 0
    assert single["audit"]["extra_events"]["selected"] == []
    assert single["audit"]["calendar"]["flight_days"] == 1
    assert single["audit"]["calendar"]["summary_text"] == ""

    same_day = [
        record(flight="DEMO1", departure_time="08:00"),
        record(flight="DEMO2", departure_time="15:00", arrival="CAN"),
    ]
    res = plan(history(tmp_path, same_day))
    assert res["audit"]["calendar"]["flight_days"] == 1
    assert res["audit"]["calendar"]["active_months"] == 1
    assert res["audit"]["calendar"]["summary_text"] == "2 月最繁忙 · 2 次飞行"


def test_cross_year_arrival_and_skipped_seasons(tmp_path):
    records = [
        record(date="2025-01-10", flight="DEMO1"),
        record(date="2025-10-05", flight="DEMO2"),
        record(
            date="2025-12-31",
            flight="DEMO3",
            departure="JFK",
            arrival="LHR",
            departure_time="20:00",
            arrival_time="08:00",
            minutes=420,
        ),
    ]
    res = plan(history(tmp_path, records))
    # Spring and summer are empty so they are skipped; late winter keeps 12-31.
    season_trs = [t for t in res["timeline"]["transitions"] if t["kind"] == "season"]
    assert [(t["label"], t["months"]) for t in season_trs] == [("秋季", "9—11 月"), ("冬季", "12 月")]
    assert res["audit"]["calendar"]["months"]["12"] == [31]
    assert res["rows"][-1]["arrival_date"] == "2026-01-01"


def test_southern_hemisphere_uses_months_mode(tmp_path):
    records = [
        record(date="2025-01-15", departure="SYD", arrival="MEL", flight="DEMO1", carrier="示例航空"),
        record(date="2025-04-20", departure="MEL", arrival="SYD", flight="DEMO2", carrier="示例航空"),
    ]
    res = plan(history(tmp_path, records))
    assert res["audit"]["seasons"]["mode"] == "months"
    season_trs = [t for t in res["timeline"]["transitions"] if t["kind"] == "season"]
    assert season_trs[0]["label"] == "4 月"


def test_extra_events_tie_missing_reg_and_yield(tmp_path):
    records = [
        record(date="2025-01-05", flight="DEMO1", distance=1000, registration="B-1234"),  # seg 1: original
        record(date="2025-02-05", flight="DEMO2", distance=2000, registration="B-1234"),  # seg 2: reunion + longest
        record(date="2025-03-05", flight="DEMO3", distance=1000, registration=None),      # seg 3: tied shortest
        record(date="2025-04-05", flight="DEMO4", distance=2000, registration="B-1234"),  # seg 4: 3rd sighting (no reunion)
    ]
    res = plan(history(tmp_path, records))
    selected = res["audit"]["extra_events"]["selected"]
    assert len(selected) == 1
    assert selected[0]["segment"] == 2 and selected[0]["kind"] == "reunion"
    assert "同机重逢 · B-1234" in res["rows"][1]["extra_special"]
    # Longest & shortest are both tied -> never selected
    assert not any(e["kind"] in ("longest", "shortest") for e in selected)
    # Yield test: when reunion lands on birthday segment it yields to original
    res_bday = plan(history(tmp_path, records, "--birthday", "02-05"))
    assert res_bday["audit"]["extra_events"]["selected"] == []
    assert any(y["reason"] == "yielded_to_original" for y in res_bday["audit"]["extra_events"]["yielded"])


def test_aircraft_awards_keep_variant_and_carrier_ties_in_order():
    rows = [dict(model=m, airline=c) for m, c in [
        ("B739", "KE"), ("B738", "CA"), ("B739", "KE"), ("B738", "MF"),
        ("A333", "HU"), ("A333", "CX"), ("A333", "HU"), ("未记录", "CA"), ("?", "MF"),
    ]]
    narrow, wide = aircraft_awards(rows)
    assert (narrow["category"], narrow["flights"]) == ("窄体机", 4)
    assert narrow["winners"] == [
        dict(model="B739", count=2, airlines=[("KE", 2)]),
        dict(model="B738", count=2, airlines=[("CA", 1), ("MF", 1)]),
    ]
    assert wide == dict(category="宽体机", flights=3, winners=[
        dict(model="A333", count=3, airlines=[("HU", 2)])])
    assert aircraft_awards(rows[-2:]) == []


@pytest.mark.parametrize("code,expected", [
    ("B753", "窄体机"), ("E195", "窄体机"), ("A21N", "窄体机"), ("B737MAXF", "窄体机"),
    ("A388", "宽体机"), ("B744", "宽体机"), ("A330F", "宽体机"), ("B77W", "宽体机"),
])
def test_single_aircraft_class(code, expected):
    group, = aircraft_awards([dict(model=code, airline="DEMO")])
    assert group["category"] == expected


def test_award_art_is_independent_per_model_and_logo_slot(tmp_path):
    from PIL import Image, ImageDraw

    logo = Image.new("RGBA", (500, 150))
    ImageDraw.Draw(logo).ellipse((10, 10, 489, 139), fill="black")
    logo.save(tmp_path / "MF-wide.png")
    logo.save(tmp_path / "MF.png")
    photo = tmp_path / "plane.png"
    logo.save(photo)
    recs = [record(flight="MF1"), record(flight="MF2", model="A333", date="2025-03-02")]
    options = history(tmp_path, recs, "--logo-dir", str(tmp_path), "--aircraft-photo", f"b738={photo}")
    result = plan(options)
    hud = logos(result, options)["厦门航空"][0]
    resolve_award_assets(options, result)
    assert np.array_equal(hud, logos(result, options)["厦门航空"][0])
    assert result["audit"]["award_logo"]["source"] == "MF-wide.png"
    art = result["award_logo"]
    assert art[0, 0, 3] == 0 and art[art.shape[0] // 2, 20, 3] > 0
    assert set(result["aircraft_photos"]) == {"B738"}
    assert [g["art"] for g in result["audit"]["aircraft_awards"]] == ["photo", "silhouette"]
    options.award_logo = photo
    options.aircraft_photo.append(f"A333={photo}")
    resolve_award_assets(options, result)
    assert result["audit"]["award_logo"]["source"] == photo.name
    assert set(result["aircraft_photos"]) == {"B738", "A333"}


def test_award_assets_optional_and_invalid(tmp_path):
    from PIL import Image

    options = history(tmp_path, [record()], "--no-logos")
    result = plan(options)
    resolve_award_assets(options, result)
    assert "award_logo" not in result and not result["aircraft_photos"]
    assert result["audit"]["aircraft_awards"][0]["art"] == "silhouette"
    options.aircraft_photo = ["B738=missing.png"]
    with pytest.raises(ValueError, match="B738"):
        resolve_award_assets(options, result)
    blank = tmp_path / "empty.png"
    Image.new("RGBA", (8, 8)).save(blank)
    options.aircraft_photo = [f"B738={blank}"]
    with pytest.raises(ValueError, match="完全透明"):
        resolve_award_assets(options, result)
    options.aircraft_photo *= 2
    with pytest.raises(ValueError, match="唯一"):
        resolve_award_assets(options, result)


def test_logo_dir_png_svg_and_dark_backdrop_guard(tmp_path):
    from PIL import Image

    logo_dir = tmp_path / "logos"
    logo_dir.mkdir()
    # Dark transparent PNG for MF -> should receive subtle cool aura padding
    dark_png = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    for x in range(16, 48):
        for y in range(16, 48):
            dark_png.putpixel((x, y), (10, 20, 40, 255))
    dark_png.save(logo_dir / "MF.png")
    # Bright SVG for CA -> should stay unpadded/bright
    (logo_dir / "CA.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><circle cx="32" cy="32" r="24" fill="#ffffff"/></svg>',
        encoding="utf-8",
    )
    a = args(tmp_path, "--logo-dir", str(logo_dir))
    recs = [record(carrier="厦门航空", flight="MF1"), record(carrier="中国国航", flight="CA1")]
    res = plan(history(tmp_path, recs, "--logo-dir", str(logo_dir)))
    res["config"] = res["config"]
    a_run = history(tmp_path, recs, "--logo-dir", str(logo_dir))
    sprites = logos(res, a_run)
    assert "厦门航空" in sprites and "中国国航" in sprites
    # Dark square MF scaled into (468, 193) -> 193x193, plus 10px aura pad each side -> 213x213
    assert sprites["厦门航空"][1].shape[1] == 213
    # Bright square CA SVG stays unpadded at 193x193
    assert sprites["中国国航"][1].shape[1] == 193
    # Transparent-only PNG rejected
    empty_dir = tmp_path / "empty_logos"
    empty_dir.mkdir()
    Image.new("RGBA", (32, 32), (0, 0, 0, 0)).save(empty_dir / "MF.png")
    res_empty = plan(history(tmp_path, [record(carrier="厦门航空", flight="MF1")]))
    with pytest.raises(ValueError, match="完全透明"):
        logos(res_empty, history(tmp_path, [record(carrier="厦门航空", flight="MF1")], "--logo-dir", str(empty_dir)))


def test_optional_annual_report_validation(tmp_path):
    rows = [
        dict(row=1, date="2025-03-01", f="CA100", a="PEK", b="CAN"),
        dict(row=2, date="2025-04-01", f="CA200", a="CAN", b="PEK"),
        dict(row=3, date="2025-04-01", f="CA200", a="CAN", b="PEK"),
    ]
    good = tmp_path / "good.json"
    good.write_text(
        json.dumps(
            {
                "source": "annual-2025",
                "percentile": {"year": 2025, "metric": "飞行里程", "population": "平台用户", "value": 98.2},
                "max_temp_diff": {"date": "2025-03-01", "flight": "CA100", "departure": "PEK", "arrival": "CAN", "value_c": 32},
                "waiting_record": {"date": "2025-04-01", "flight": "CA200", "text": "候机 3 小时"},
                "yoy": {"previous_year": 2024, "scope": "annual_flights", "distance_source": "tpm"},
            }
        ),
        encoding="utf-8",
    )
    accepted, cues, warns = load_optional_annual_report(good, 2025, "export", rows)
    assert accepted["percentile"]["value"] == 98.2
    assert accepted["max_temp_diff"]["display"] == "最大温差 32℃"
    assert accepted["waiting_record"] is None  # ambiguous match (2 hits)
    assert accepted["yoy"] is None  # mismatched distance_source
    assert len(warns) == 2
    assert cues == {0: [("max_temp_diff", "最大温差 32℃")]}

    bad_pct = tmp_path / "bad.json"
    bad_pct.write_text(json.dumps({"percentile": {"year": 2024, "value": 50}}), encoding="utf-8")
    acc2, cues2, warns2 = load_optional_annual_report(bad_pct, 2025, "export", rows)
    assert acc2["percentile"] is None and cues2 == {} and len(warns2) == 1

    # Numeric value_c takes priority over long multi-line marketing copy; raw text stays in audit.
    rows_km = [
        dict(row=1, date="2026-01-04", f="ZH1334", a="SZX", b="PEK", km=2077),
        dict(row=2, date="2026-01-05", f="CA1234", a="PEK", b="CAN", km=1967),
    ]
    concise = tmp_path / "concise.json"
    concise.write_text(
        json.dumps(
            {
                "max_temp_diff": {
                    "date": "2026-01-04",
                    "flight": "ZH1334",
                    "departure": "SZX",
                    "arrival": "PEK",
                    "value_c": 24.0,
                    "text": "这一年，你飞过的最大温差是24度\n深圳-北京，让你从盛夏进入了寒冬。",
                },
                "waiting_record": {"date": "2026-01-05", "flight": "CA1234", "minutes": 180, "text": "漫长等待"},
                "yoy": {"previous_year": 2025, "current_flights": 2, "current_distance_km": 4044, "text": "+1"},
            }
        ),
        encoding="utf-8",
    )
    acc3, cues3, warns3 = load_optional_annual_report(concise, 2026, "export", rows_km)
    assert warns3 == []
    assert acc3["max_temp_diff"]["display"] == "最大温差 24℃"
    assert "盛夏" in acc3["max_temp_diff"]["text"]
    assert acc3["waiting_record"]["display"] == "最长候机 3 小时"
    assert acc3["yoy"]["current_distance_km"] == 4044
    assert cues3 == {0: [("max_temp_diff", "最大温差 24℃")], 1: [("waiting_record", "最长候机 3 小时")]}

    # Mismatched total count/distance in yoy is rejected.
    bad_yoy = tmp_path / "bad_yoy.json"
    bad_yoy.write_text(
        json.dumps({"yoy": {"previous_year": 2025, "current_flights": 99, "current_distance_km": 4044}}),
        encoding="utf-8",
    )
    acc4, _, warns4 = load_optional_annual_report(bad_yoy, 2026, "export", rows_km)
    assert acc4["yoy"] is None and len(warns4) == 1

    # Non-distance percentile metric and mismatched current_distance_km are rejected.
    non_dist = tmp_path / "non_dist.json"
    non_dist.write_text(
        json.dumps({"percentile": {"year": 2026, "metric": "城市数量", "population": "用户", "value": 99.79}}),
        encoding="utf-8",
    )
    acc5, _, warns5 = load_optional_annual_report(non_dist, 2026, "export", rows_km)
    assert acc5["percentile"] is None and "总里程" in warns5[0]["reason"]

    wrong_km = tmp_path / "wrong_km.json"
    wrong_km.write_text(
        json.dumps({"percentile": {"year": 2026, "metric": "飞行总里程", "population": "用户", "value": 99.62, "current_distance_km": 9999}}),
        encoding="utf-8",
    )
    acc6, _, warns6 = load_optional_annual_report(wrong_km, 2026, "export", rows_km)
    assert acc6["percentile"] is None and "不一致" in warns6[0]["reason"]

    ok_pct = tmp_path / "ok_pct.json"
    ok_pct.write_text(
        json.dumps({"percentile": {"year": 2026, "metric": "飞行总里程", "population": "全国用户", "value": 99.62, "current_distance_km": 4044}}),
        encoding="utf-8",
    )
    acc7, _, warns7 = load_optional_annual_report(ok_pct, 2026, "export", rows_km)
    assert warns7 == [] and acc7["percentile"]["value"] == 99.62
    assert acc7["percentile"]["display"] == "超越 99.62% 全国用户"

    int_pct = tmp_path / "int_pct.json"
    int_pct.write_text(
        json.dumps({"percentile": {"year": 2026, "metric": "飞行总里程", "population": "全国用户", "value": 99.0}}),
        encoding="utf-8",
    )
    acc_int, _, warns_int = load_optional_annual_report(int_pct, 2026, "export", rows_km)
    assert warns_int == [] and acc_int["percentile"]["display"] == "超越 99% 全国用户"

    # Localized / substring-mangled keys and curly quotes from assistant export are normalized cleanly.
    mangled = tmp_path / "mangled.json"
    mangled.write_text(
        '{"年份":2026,"来源":"年终盘点",'
        '"percentile":{"年份":2026,"metric":"飞行里程","popu纬度ion":"航旅用户","选中值":99.62,"current_距离_km":4044,"页码":4,"匹配文本":"飞行里程 99.62%"},'
        '"max_temp_diff":{"日期":"2026-01-04","航班信息摘要":"ZH1334","出发机场三字码":"SZX","到达地":"PEK","选中值_c":24,"匹配文本":"温差原文：年份和距离不改值"},'
        '"waiting_record":null,'
        '"yoy":{"previous_年份":2025,"current_航班信息摘要s":2,"current_距离_km":4044,"航班信息摘要s_delta":-1,"距离_km_delta":-100,"页码":19,"匹配文本":"同比"}}',
        encoding="utf-8",
    )
    acc8, cues8, warns8 = load_optional_annual_report(mangled, 2026, "export", rows_km)
    assert warns8 == []
    assert acc8["percentile"]["population"] == "航旅用户" and acc8["percentile"]["value"] == 99.62
    assert acc8["max_temp_diff"]["display"] == "最大温差 24℃"
    assert acc8["max_temp_diff"]["text"] == "温差原文：年份和距离不改值"
    assert acc8["yoy"]["flights_delta"] == -1 and acc8["yoy"]["distance_km_delta"] == -100
    assert cues8 == {0: [("max_temp_diff", "最大温差 24℃")]}


def test_parse_frame_range():
    assert parse_frame_range(None, 100) == (0, 100)
    assert parse_frame_range("10:50", 100) == (10, 50)
    for bad in ("50:10", "-1:10", "10:101", "abc", "10"):
        with pytest.raises(ValueError, match="frame-range"):
            parse_frame_range(bad, 100)


def test_recap_auto_rotation_for_global_routes(tmp_path):
    from types import SimpleNamespace
    from generate_video import font_paths
    from video_scene import make_scene

    class _Fn:
        def __call__(self, *a): pass

    regional = plan(history(tmp_path, [record(departure="PEK", arrival="CAN")]))
    reg_recap = regional["timeline"]["outro"]["recap"]
    assert reg_recap["rotate"] is True
    assert reg_recap["rotate_mode"] == "gentle"
    assert 18.0 <= reg_recap["spin_degrees"] <= 36.0
    assert reg_recap["solar_advance_hours"] == 4.0
    rsp_s, rsp_e = reg_recap["spin"]
    assert rsp_e - rsp_s == 120
    assert regional["timeline"]["outro"]["freeze"]["start"] > rsp_e
    reg_scene = make_scene(regional, SimpleNamespace(path=_Fn(), paste=_Fn(), render=_Fn()), [], font_paths(args(tmp_path)), {})
    rc0, rl0 = reg_scene.camera_at(rsp_s)
    rc1, rl1 = reg_scene.camera_at(rsp_e)
    assert abs((rc0[0] - rc1[0]) - reg_recap["spin_degrees"]) < 1e-3
    assert np.linalg.norm(rl1 - rl0) > 0.05

    global_rows = [
        record(date="2025-01-10", flight="DEMO1", departure="PEK", arrival="LHR", distance=8160, minutes=600),
        record(date="2025-03-10", flight="DEMO2", departure="LHR", arrival="JFK", distance=5550, minutes=450),
        record(date="2025-06-10", flight="DEMO3", departure="JFK", arrival="GRU", distance=7680, minutes=590),
        record(date="2025-09-10", flight="DEMO4", departure="GRU", arrival="SYD", distance=13350, minutes=960),
    ]
    res = plan(history(tmp_path, global_rows))
    outro = res["timeline"]["outro"]
    recap_cfg = outro["recap"]
    assert recap_cfg["rotate"] is True
    assert recap_cfg["rotate_mode"] == "full"
    assert recap_cfg["spin_degrees"] == 360.0
    sp_s, sp_e = recap_cfg["spin"]
    assert sp_e - sp_s == 240
    assert recap_cfg["spin_duration_seconds"] == 8.0
    assert recap_cfg["peak_deg_per_sec"] <= 90.0
    assert outro["freeze"]["start"] > sp_e
    assert recap_cfg["hub_labels_start"] < outro["freeze"]["start"]

    # Check camera longitude and sun vector both change smoothly across the spin
    f_args = args(tmp_path)
    scene = make_scene(res, SimpleNamespace(path=_Fn(), paste=_Fn(), render=_Fn()), [], font_paths(f_args), {})
    c0, l0 = scene.camera_at(sp_s)
    cm, lm = scene.camera_at((sp_s + sp_e) // 2)
    c1, l1 = scene.camera_at(sp_e)
    assert abs((c0[0] - c1[0]) - 360.0) < 1e-6
    # Density-weighted capped spin rotates monotonically westward through the mid-point
    assert 120.0 <= (c0[0] - cm[0]) <= 240.0
    assert recap_cfg.get("spin_profile") and len(recap_cfg["spin_profile"]) == 73
    # Verify actual frame-by-frame peak angular velocity stays <= 90 deg/s
    prev_lon = c0[0]
    peak_obs = 0.0
    for ff in range(sp_s + 1, sp_e + 1):
        cf, _ = scene.camera_at(ff)
        step_deg = prev_lon - cf[0]
        assert step_deg >= -1e-6
        peak_obs = max(peak_obs, step_deg * 30.0)
        prev_lon = cf[0]
    assert peak_obs <= 90.0, f"global spin peak {peak_obs:.2f} deg/s > 90 deg/s"
    assert np.linalg.norm(l1 - l0) > 0.5
    assert np.linalg.norm(lm - l0) > 0.5


def test_cover_user_id_validation(tmp_path):
    assert plan(history(tmp_path, [record()]))["audit"]["user_id"] is None
    assert plan(history(tmp_path, [record()], "--user-id", "  @DemoFlyer  "))["audit"]["user_id"] == "@DemoFlyer"
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({"user_id": "FromCfg"}), encoding="utf-8")
    assert plan(history(tmp_path, [record()], "--config", str(cfg)))["audit"]["user_id"] == "FromCfg"
    assert plan(history(tmp_path, [record()], "--config", str(cfg), "--user-id", "FromCLI"))["audit"]["user_id"] == "FromCLI"
    with pytest.raises(ValueError, match="user_id"):
        plan(history(tmp_path, [record()], "--user-id", "a" * 41))
    with pytest.raises(ValueError, match="user_id"):
        plan(history(tmp_path, [record()], "--user-id", "bad\nid"))


def test_flight_time_timezone_labels(tmp_path):
    records = [
        record(date="2025-02-05", departure="IST", arrival="BEG", departure_time="20:07", arrival_time="19:23", minutes=76),
        record(date="2025-06-15", departure="LHR", arrival="PEK", departure_time="17:30", arrival_time="10:30", minutes=600),
        record(date="2025-02-01", departure="DEL", arrival="PEK", departure_time="02:00", arrival_time="10:00", minutes=330),
        record(date="2025-02-01", departure="HND", arrival="LAX", departure_time="00:30", arrival_time="16:30", minutes=540),
    ]
    rows = plan(history(tmp_path, records, "--duration-source", "clocks"))["rows"]
    by_dep = {(r["a"], r["b"]): (r["dep_tz"], r["arr_tz"], r["day_shift"]) for r in rows}
    assert by_dep[("IST", "BEG")] == ("UTC+3", "UTC+1", 0)
    assert by_dep[("LHR", "PEK")] == ("UTC+1", "UTC+8", 1)
    assert by_dep[("DEL", "PEK")] == ("UTC+5:30", "UTC+8", 0)
    assert by_dep[("HND", "LAX")] == ("UTC+9", "UTC-8", -1)


def test_weather_module_parsers_and_offline_cache(tmp_path):
    from datetime import datetime, timezone
    from weather import IEM_ENDPOINT, OPEN_METEO_ARCHIVE, OPEN_METEO_CREDIT, interpolate_hourly_temp, parse_iem_csv

    csv_text = (
        "station,valid,tmpc,metar\n"
        "ZBAA,2026-12-24 00:00,-5.0,ZBAA 240000Z M05/M10\n"
        "ZBAA,2026-12-24 00:30,M,\n"
        "VVTS,2026-12-23 19:30,27.0,VVTS 231930Z 27/24\n"
    )
    obs = parse_iem_csv(csv_text)
    assert len(obs) == 2 and obs[0][1] == -5.0 and obs[1][1] == 27.0

    temp, iso = interpolate_hourly_temp(
        ["2026-12-23T19:00", "2026-12-23T20:00"], [26.0, 28.0], datetime(2026, 12, 23, 19, 30, tzinfo=timezone.utc)
    )
    assert temp == 27.0 and iso.startswith("2026-12-23T19:30")

    # Offline cache with mixed METAR + Open-Meteo overrides domestic annual-report temp diff.
    records = [
        record(date="2026-01-04", flight="ZH1334", departure="SZX", arrival="PEK", departure_time="09:51", minutes=150),
        record(date="2026-12-24", flight="CA904", departure="SGN", arrival="PEK", departure_time="02:37", minutes=274),
        record(date="2026-06-01", flight="CA1301", departure="PEK", arrival="CAN", departure_time="10:00", minutes=170),
    ]
    # Compute exact cache keys via UTC conversion
    base_plan = plan(history(tmp_path, records, "--year", "2026"))
    def utc_key(site, iso_s):
        d = datetime.fromisoformat(iso_s).astimezone(timezone.utc)
        return f"{site}@{d.strftime('%Y-%m-%dT%H:%M')}Z"
    r0, r2, r1 = base_plan["rows"]  # sorted chronologically: Jan, Jun, Dec
    cache = tmp_path / "weather.json"
    cache.write_text(
        json.dumps(
            {
                "version": 1,
                "records": {
                    utc_key(r0["sites"][0], r0["start"]): {"temp_c": 22.0, "basis": "IEM METAR observation", "source": IEM_ENDPOINT, "observed_utc": r0["start"], "queried_on": "2026-12-25"},
                    utc_key(r0["sites"][1], r0["arrival_local"]): {"temp_c": -2.0, "basis": "IEM METAR observation", "source": IEM_ENDPOINT, "observed_utc": r0["arrival_local"], "queried_on": "2026-12-25"},
                    utc_key(r1["sites"][0], r1["start"]): {"temp_c": 26.5, "basis": "Open-Meteo ERA5 reanalysis", "source": OPEN_METEO_ARCHIVE, "credit": OPEN_METEO_CREDIT, "observed_utc": r1["start"], "queried_on": "2026-12-25"},
                    utc_key(r1["sites"][1], r1["arrival_local"]): {"temp_c": -4.5, "basis": "IEM METAR observation", "source": IEM_ENDPOINT, "observed_utc": r1["arrival_local"], "queried_on": "2026-12-25"},
                    utc_key(r2["sites"][0], r2["start"]): {"temp_c": 24.0, "basis": "IEM METAR observation", "source": IEM_ENDPOINT, "observed_utc": r2["start"], "queried_on": "2026-12-25"},
                    utc_key(r2["sites"][1], r2["arrival_local"]): {"temp_c": 29.0, "basis": "IEM METAR observation", "source": IEM_ENDPOINT, "observed_utc": r2["arrival_local"], "queried_on": "2026-12-25"},
                },
            }
        ),
        encoding="utf-8",
    )
    ar = tmp_path / "ar.json"
    ar.write_text(
        json.dumps({"max_temp_diff": {"date": "2026-01-04", "flight": "ZH1334", "departure": "SZX", "arrival": "PEK", "value_c": 24}}),
        encoding="utf-8",
    )
    res = plan(history(tmp_path, records, "--year", "2026", "--weather-cache", str(cache), "--annual-report", str(ar)))
    w = res["audit"]["weather"]
    assert w["measured_segments"] == 3 and w["metar_endpoints"] == 5 and w["reanalysis_endpoints"] == 1
    assert w["max_temp_diff"]["flight"] == "CA904" and w["max_temp_diff"]["display"] == "最大温差 31℃"
    assert any("Open-Meteo" in a for a in w["attribution"]) and any("IEM" in a for a in w["attribution"])
    assert any("替代" in x["reason"] for x in res["audit"]["warnings"])
    assert "最大温差 31℃" in res["rows"][2]["extra_special"]

    # Without global weather, domestic annual-report temp diff is labeled 国内最大温差 when international legs exist.
    res_dom_label = plan(history(tmp_path, records, "--year", "2026", "--annual-report", str(ar)))
    assert res_dom_label["audit"]["optional_report"]["max_temp_diff"]["display"] == "国内最大温差 24℃"
    assert res_dom_label["audit"]["optional_report"]["max_temp_diff"]["scope"] == "domestic_cn"

    # Purely domestic year keeps 最大温差 24℃.
    dom_only = [records[0], records[2]]
    res_pure_dom = plan(history(tmp_path, dom_only, "--year", "2026", "--annual-report", str(ar)))
    assert res_pure_dom["audit"]["optional_report"]["max_temp_diff"]["display"] == "最大温差 24℃"

    # Global max_temp_diff staggers alongside original events (e.g. birthday) on the same segment without overlap.
    res_bday_temp = plan(history(tmp_path, records, "--year", "2026", "--birthday", "12-24", "--weather-cache", str(cache)))
    assert "最大温差 31℃" in res_bday_temp["rows"][2]["extra_special"]
    cues_seg3 = res_bday_temp["events"][2]
    assert len(cues_seg3) >= 2
    assert any("生日" in c["title"] for c in cues_seg3) and any("最大温差 31℃" in c["title"] for c in cues_seg3)
    assert all(a["end"] <= b["trigger"] for a, b in zip(cues_seg3, cues_seg3[1:]))

    # --online-weather without --weather-cache is rejected.
    with pytest.raises(ValueError, match="weather-cache"):
        plan(history(tmp_path, dom_only, "--year", "2026", "--online-weather"))


def test_intro_and_terminator_westward_continuity(tmp_path):
    from datetime import timedelta
    from math import atan2, degrees
    from types import SimpleNamespace
    from generate_video import font_paths
    from video_scene import make_scene, sun_transition

    class _Fn:
        def __call__(self, *a): pass

    records = [
        record(date="2026-01-06", flight="DEMO1", departure="PEK", arrival="XMN", departure_time="16:45", minutes=170, distance=1733),
        record(date="2026-01-09", flight="DEMO2", departure="XMN", arrival="PEK", departure_time="11:05", minutes=170, distance=1733),
        record(date="2026-01-12", flight="DEMO3", departure="PEK", arrival="HKG", departure_time="02:00", minutes=220, distance=1991),
        record(date="2026-06-15", flight="DEMO4", departure="HKG", arrival="LHR", departure_time="14:00", minutes=780, distance=9640),
    ]
    res = plan(history(tmp_path, records, "--year", "2026"))
    tl = res["timeline"]
    total_frames = tl["total_frames"]
    scene = make_scene(res, SimpleNamespace(path=_Fn(), paste=_Fn(), render=_Fn()), [], font_paths(args(tmp_path)), {})

    # Direct endpoint and unit-norm checks for sun_transition including ~12h opposite time-of-day.
    for row_a, row_b in zip(res["rows"], res["rows"][1:]):
        t_a = datetime.fromisoformat(row_a["start"]) + timedelta(minutes=row_a["minutes"])
        t_b = datetime.fromisoformat(row_b["start"])
        assert np.linalg.norm(sun_transition(t_a, t_b, 0.0) - np.array(sun(t_a))) < 1e-9
        assert np.linalg.norm(sun_transition(t_a, t_b, 1.0) - np.array(sun(t_b))) < 1e-9
        for u in (0.0, 0.25, 0.5, 0.75, 1.0):
            assert abs(np.linalg.norm(sun_transition(t_a, t_b, u)) - 1.0) < 1e-9

    # Zero-delta / tiny negative wrap guard.
    t_same = datetime(2026, 1, 6, 11, 35, tzinfo=timezone.utc)
    assert np.linalg.norm(sun_transition(t_same, t_same, 0.5) - np.array(sun(t_same))) < 1e-9

    # Exact +24h and near-360° transitions sweep a full westward diurnal cycle.
    for delta, expected_deg in ((timedelta(hours=24), 360.0), (timedelta(hours=23, minutes=50), 357.5)):
        t_next = t_same + delta
        mid = sun_transition(t_same, t_next, 0.5)
        assert float(np.dot(mid[:2], np.array(sun(t_same))[:2])) < -0.5
        steps = [sun_transition(t_same, t_next, i / 20.0) for i in range(21)]
        swept = 0.0
        p_lon = degrees(atan2(steps[0][1], steps[0][0]))
        for vec_step in steps[1:]:
            c_lon = degrees(atan2(vec_step[1], vec_step[0]))
            step = (c_lon - p_lon + 180.0) % 360.0 - 180.0
            assert step <= 1e-6
            swept += -step
            p_lon = c_lon
        assert abs(swept - expected_deg) < 1.0, f"expected ~{expected_deg}° westward sweep, got {swept:.2f}°"

    states = [scene.camera_at(f) for f in range(total_frames)]
    cams = [c for c, _ in states]
    lights = [l for _, l in states]

    end = tl["intro"]["end"]
    assert end == res["starts"][0] == 216
    assert res["audit"]["departure_city"] == "北京"
    assert res["rows"][0]["map_labels"][0] == "北京首都"
    assert np.allclose(lights[:tl["intro"]["light_start"]], lights[0])
    assert np.allclose(lights[end], sun(datetime.fromisoformat(res["rows"][0]["start"])))
    assert np.linalg.norm(lights[end] - lights[end-1]) < .001
    assert abs(cams[0][0] - cams[30][0] - 2.4) < .001
    dcam = np.abs(cams[end] - cams[end-1])
    assert dcam[0] < 0.5 and dcam[1] < 0.5 and dcam[3] < 5.0

    # 3. Westward-only terminator sweep across every single frame in the entire timeline.
    prev_lon = degrees(atan2(lights[0][1], lights[0][0]))
    for f in range(1, total_frames):
        assert abs(np.linalg.norm(lights[f]) - 1.0) < 1e-9
        lon = degrees(atan2(lights[f][1], lights[f][0]))
        dlon = (lon - prev_lon + 180.0) % 360.0 - 180.0
        assert dlon <= 1e-6, f"terminator moved eastward at frame {f}: {prev_lon:.4f} -> {lon:.4f} (dlon={dlon:+.4f})"
        prev_lon = lon

    # 4. Seg 1 -> Seg 2 specifically sweeps westward (~232.5 deg), not eastward (~127.5 deg).
    tr0 = tl["transitions"][0]
    west_total = 0.0
    p_lon = degrees(atan2(lights[tr0["blend_start"]][1], lights[tr0["blend_start"]][0]))
    for f in range(tr0["blend_start"] + 1, tr0["blend_end"] + 1):
        c_lon = degrees(atan2(lights[f][1], lights[f][0]))
        step = (c_lon - p_lon + 180.0) % 360.0 - 180.0
        assert step <= 1e-6
        west_total += -step
        p_lon = c_lon
    assert 225.0 <= west_total <= 240.0, f"expected ~232.5 deg westward sweep, got {west_total:.2f}"


def test_follow_pacing_with_departure_story_and_late_milestone():
    from video_plan import _schedule_from_frozen

    row = {"camera": "follow", "km": 3400}
    items = [
        dict(category="story", trigger_phase="pre_takeoff", suggested_frames=74),
        dict(category="fixed_ratio", ratio=0.965),
    ]
    travel, cues, lead = _schedule_from_frozen(
        1, row, items, None, takeoff_hold=6, land_hold=10, seg_scale=0.63, cue_scale=0.74,
    )
    start = 6 + lead
    row.update(takeoff_hold=start, travel=travel)
    assert 60 <= travel <= 90
    assert cues[0]["trigger"] < start < cues[0]["end"] <= cues[1]["trigger"]
    crossing = cues[1]["trigger"]
    assert progress(row, crossing - 1, cues) < 0.965 <= progress(row, crossing, cues)
    positions = [progress(row, j, cues) for j in range(start, start + travel + 1)]
    assert positions[0] == 0 and positions[-1] == 1
    assert 0 < min(np.diff(positions)) <= max(np.diff(positions)) < 1.2 / travel


def test_pace_and_target_duration_controls(tmp_path):
    from math import atan2, degrees
    from types import SimpleNamespace
    from generate_video import font_paths
    from video_scene import make_scene

    class _Fn:
        def __call__(self, *a): pass

    pairs = [("PEK", "CAN", 1888), ("CAN", "PEK", 1888), ("PEK", "HKG", 1991), ("HKG", "LHR", 9640), ("LHR", "PEK", 8148)]
    recs = []
    for idx in range(50):
        dep, arr, km = pairs[idx % len(pairs)]
        month = (idx * 12) // 50 + 1
        day = (idx % 25) + 1
        recs.append(
            record(
                date=f"2026-{month:02d}-{day:02d}",
                flight=f"DEMO{idx + 1}",
                departure=dep,
                arrival=arr,
                distance=km,
                minutes=180 if km < 5000 else 660,
                departure_time=f"{(8 + idx * 3) % 24:02d}:15",
            )
        )

    p_compact = plan(history(tmp_path, recs, "--year", "2026", "--pace", "compact"))
    p_normal = plan(history(tmp_path, recs, "--year", "2026"))
    p_relaxed = plan(history(tmp_path, recs, "--year", "2026", "--pace", "relaxed"))
    assert p_compact["audit"]["duration_seconds"] < p_normal["audit"]["duration_seconds"] < p_relaxed["audit"]["duration_seconds"]
    assert p_normal["audit"]["min_readable_duration_seconds"] < p_compact["audit"]["duration_seconds"]
    assert p_normal["audit"]["clamped_to_min_readable"] is False

    # Compress 50 segments to <= 90s with full readability & terminator invariants
    p_90 = plan(history(tmp_path, recs, "--year", "2026", "--target-duration", "90"))
    a90 = p_90["audit"]
    assert a90["duration_seconds"] <= 90.0 and a90["frames"] <= 2700
    assert a90["clamped_to_min_readable"] is False
    segs = p_90["timeline"]["segments"]
    for idx, seg in enumerate(segs):
        seg_len = seg["end"] - seg["start"]
        has_cues = bool(p_90["events"][idx])
        assert seg_len >= (42 if has_cues else 28)
    for tr in p_90["timeline"]["transitions"]:
        prev = segs[tr["from_segment"] - 1]
        assert tr["blend_start"] > prev["landing_frame"]

    scene90 = make_scene(p_90, SimpleNamespace(path=_Fn(), paste=_Fn(), render=_Fn()), [], font_paths(args(tmp_path)), {})
    states = [scene90.camera_at(f) for f in range(a90["frames"])]
    intro_end = p_90["timeline"]["intro"]["end"]
    assert intro_end == 216
    assert np.linalg.norm(states[intro_end-1][1] - states[intro_end][1]) < .001
    assert np.allclose(states[intro_end][1], sun(datetime.fromisoformat(p_90["rows"][0]["start"])))
    prev_lon = degrees(atan2(states[0][1][1], states[0][1][0]))
    for f in range(1, a90["frames"]):
        lon = degrees(atan2(states[f][1][1], states[f][1][0]))
        dlon = (lon - prev_lon + 180.0) % 360.0 - 180.0
        assert dlon <= 1e-6, f"eastward step at {f}: {dlon}"
        prev_lon = lon

    # Extreme clamping hits min readable floor and warns about --no-calendar / --no-seasons
    p_clamp = plan(history(tmp_path, recs, "--year", "2026", "--target-duration", "20"))
    ac = p_clamp["audit"]
    assert ac["clamped_to_min_readable"] is True
    assert ac["duration_seconds"] == ac["min_readable_duration_seconds"]
    assert any("--no-calendar" in w["reason"] and "--no-seasons" in w["reason"] for w in ac["warnings"])

    # --target-duration overrides --pace and supports stretching above normal
    p_override = plan(history(tmp_path, recs, "--year", "2026", "--pace", "compact", "--target-duration", "240"))
    assert p_override["audit"]["duration_seconds"] > p_normal["audit"]["duration_seconds"]
    assert p_override["audit"]["duration_seconds"] <= 240.0

    # Config pace / target_duration & invalid values
    cfg = tmp_path / "dur_cfg.json"
    cfg.write_text(json.dumps({"pace": "compact"}), encoding="utf-8")
    p_cfg = plan(history(tmp_path, recs, "--year", "2026", "--config", str(cfg)))
    assert p_cfg["audit"]["pace"] == "compact" and p_cfg["audit"]["frames"] == p_compact["audit"]["frames"]
    with pytest.raises(ValueError, match="target_duration"):
        plan(history(tmp_path, recs, "--year", "2026", "--target-duration", "0"))
    cfg_bad = tmp_path / "bad_cfg.json"
    cfg_bad.write_text(json.dumps({"pace": "turbo"}), encoding="utf-8")
    with pytest.raises(ValueError, match="pace"):
        plan(history(tmp_path, recs, "--year", "2026", "--config", str(cfg_bad)))


def test_v4_lighting_u_table_single_step_cap():
    """Large westward solar sweeps with flat brightness plateaus stay bounded in per-step speed."""
    from datetime import datetime, timezone
    from video_plan import analyze_lighting_transition, _unit_vec

    front_pek = _unit_vec(116.6, 40.1)
    front_icn = _unit_vec(126.4, 37.5)
    # Cover ~236 deg, ~255 deg, and ~314 deg westward sweeps
    cases = [
        (datetime(2026, 4, 1, 20, 0, tzinfo=timezone.utc), datetime(2026, 4, 2, 11, 45, tzinfo=timezone.utc), front_pek, front_icn),
        (datetime(2026, 6, 1, 18, 0, tzinfo=timezone.utc), datetime(2026, 6, 2, 11, 0, tzinfo=timezone.utc), front_pek, front_pek),
        (datetime(2026, 8, 10, 10, 0, tzinfo=timezone.utc), datetime(2026, 8, 11, 6, 55, tzinfo=timezone.utc), front_pek, front_icn),
    ]
    for t_a, t_b, fa, fb in cases:
        res = analyze_lighting_transition(t_a, t_b, fa, fb, samples=32)
        tbl = res["lighting_u_table"]
        assert len(tbl) == 33
        assert tbl[0] == 0.0 and tbl[-1] == 1.0
        diffs = [tbl[k + 1] - tbl[k] for k in range(32)]
        assert all(d > 0 for d in diffs), f"non-monotone table: {tbl}"
        assert min(diffs) >= 0.35 / 32.0 - 1e-12
        assert max(diffs) <= 2.0 / 32.0 + 1e-12, f"step jump too large: {max(diffs):.4f}"


def test_v4_encode_4k_direct_yuv_and_globe_fast_paths(tmp_path, monkeypatch):
    """Verify 4K encode uses direct yuv420p pipe when rgb_to_yuv420p is available, and native paste/BT.709 match."""
    import ctypes as ct
    import os
    from types import SimpleNamespace
    import generate_video
    from generate_video import compile_globe, encode

    captured = {}

    class _FakeStdin:
        def write(self, data):
            captured.setdefault("bytes", 0)
            captured["bytes"] += len(data)
            captured.setdefault("values", []).append(data[0])

        def close(self):
            pass

    class _FakeProc:
        returncode = 0

        def __init__(self, cmd, stdin=None):
            captured["cmd"] = cmd
            self.stdin = _FakeStdin()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    with monkeypatch.context() as mp:
        mp.setattr(generate_video.shutil, "which", lambda name: f"/usr/bin/{name}")
        mp.setattr(generate_video.subprocess, "Popen", _FakeProc)
        mp.setattr(
            generate_video.subprocess,
            "check_output",
            lambda cmd: json.dumps({"streams": [{"width": 3840, "height": 2160, "nb_frames": "4", "r_frame_rate": "30/1"}]}),
        )

        class _FakeLib:
            def rgb_to_yuv420p(self, rgb, yuv):
                captured["yuv_calls"] = captured.get("yuv_calls", 0) + 1
                yuv[0] = rgb[0]

        rgb_same = ct.create_string_buffer(3840 * 2160 * 3)
        def render(i):
            rgb_same[0] = min(i, 2)
            return rgb_same

        res = {"audit": {"frames": 4}, "timeline": {"outro": {"freeze": {"start": 2}}}}
        a = SimpleNamespace(resolution="4k", encoder="h264_nvenc", frame_range=None)
        encode(a, res, render, tmp_path / "out.mp4", lib=_FakeLib())
        cmd = captured["cmd"]
        assert "-pix_fmt" in cmd and cmd[cmd.index("-pix_fmt") + 1] == "yuv420p"
        assert "-vf" not in cmd
        assert captured["yuv_calls"] == 3
        assert captured["values"] == [bytes([v]) for v in (0, 1, 2, 2)]
        assert captured["bytes"] == 4 * (3840 * 2160 * 3 // 2)

    # Compile real library and check BT.709 RGB->YUV420p & integer-aligned paste
    if generate_video.shutil.which("g++") or generate_video.shutil.which("clang++"):
        lib = compile_globe(tmp_path, want_gpu=False)
        try:
            rgb = np.zeros((2160, 3840, 3), dtype=np.uint8)
            rgb[:, :, 0] = 255  # pure red
            yuv = np.empty(3840 * 2160 * 3 // 2, dtype=np.uint8)
            lib.rgb_to_yuv420p(rgb.ctypes.data, yuv.ctypes.data)
            # BT.709 limited-range pure red: Y~=63, U~=102, V~=240
            assert 61 <= int(yuv[0]) <= 65
            assert 100 <= int(yuv[3840 * 2160]) <= 104
            assert 238 <= int(yuv[3840 * 2160 + 1920 * 1080]) <= 240

            canvas = np.full((2160, 3840, 3), 20, dtype=np.uint8)
            sprite = np.full((120, 120, 4), (200, 100, 50, 128), dtype=np.uint8)
            lib.paste.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_int, ct.c_int, ct.c_float, ct.c_float, ct.c_float]
            lib.paste(canvas.ctypes.data, sprite.ctypes.data, 120, 120, 100.0, 200.0, 1.0)
            px = canvas[210, 110].tolist()
            assert all(abs(a - b) <= 1 for a, b in zip(px, [110, 60, 35]))
        finally:
            if os.name == "nt":
                import _ctypes

                _ctypes.FreeLibrary(lib._handle)


@pytest.mark.parametrize("options, expected", [
    ([], 1.0), (["--dark-mode"], 0.55), (["--globe-brightness", "0"], 0.0),
    (["--dark-mode", "--globe-brightness", "0.72"], 0.72),
    (["--globe-brightness", "1", "--dark-mode"], 1.0),
])
def test_daylight_settings(tmp_path, options, expected):
    assert plan(args(tmp_path, *options))["audit"]["globe_brightness"] == expected


@pytest.mark.parametrize("camera", ["overview", "auto", "follow"])
def test_camera_never_grades_globe_during_replay(tmp_path, camera):
    from types import SimpleNamespace
    from generate_video import font_paths
    from video_scene import make_scene

    class RenderCaptured(Exception):
        pass

    class Capture:
        def __call__(self, buf, cam, *textures):
            self.settings = tuple(cam[15:18])
            raise RenderCaptured

    capture = Capture()
    records = [
        record(date="2026-01-01", departure="HKG", arrival="LHR", distance=9640, minutes=780),
        record(date="2026-01-03", departure="LHR", arrival="CDG", distance=344, minutes=70),
    ]
    result = plan(history(tmp_path, records, "--year", "2026", "--camera", camera, "--dark-mode"))
    scene = make_scene(result, SimpleNamespace(path=Capture(), paste=Capture(), render=capture),
                       [], font_paths(args(tmp_path)), {})
    tl = result["timeline"]
    tr = tl["transitions"][0]
    frames = [s["start"] + 5 for s in tl["segments"]]
    frames += [(tr["blend_start"] + tr["blend_end"]) // 2, tl["outro"]["start"]]
    for f in [0, *frames]:
        with pytest.raises(RenderCaptured):
            scene(f)
        assert capture.settings == pytest.approx((0, int(f == 0), 0.45))


@pytest.mark.parametrize("value", ["-0.1", "1.01", "nan", "inf"])
def test_invalid_daylight(tmp_path, value):
    with pytest.raises(ValueError, match="globe-brightness"):
        plan(args(tmp_path, "--globe-brightness", value))


def test_embedded_title_frame(tmp_path):
    import shutil
    import subprocess
    from generate_video import attach_cover, COVER_FRAME

    if not all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe")):
        pytest.skip("FFmpeg unavailable")
    path = tmp_path / "portrait.mp4"
    # Only the expected title frame is white. The rest of the silent clip is black.
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "gray",
        "-s", "36x64", "-r", "30", "-i", "-", "-c:v", "mpeg4", str(path),
    ], input=b"".join(bytes([255 if i == COVER_FRAME else 0]) * (36 * 64) for i in range(30)), check=True)
    attach_cover(path)
    cover = subprocess.check_output([
        "ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:1",
        "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-",
    ])
    assert len(cover) == 36 * 64 and min(cover) > 240


def test_portrait_native_clipping(tmp_path):
    import ctypes as ct
    import os
    import shutil
    from generate_video import compile_globe

    if not (shutil.which("g++") or shutil.which("clang++")):
        pytest.skip("No C++ compiler")
    lib = compile_globe(tmp_path, want_gpu=False, portrait=True)
    try:
        canvas = np.zeros((3840, 2160, 3), dtype=np.uint8)
        sprite = np.full((80, 80, 4), 255, dtype=np.uint8)
        lib.paste.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_int, ct.c_int, ct.c_float, ct.c_float, ct.c_float]
        lib.paste(canvas.ctypes.data, sprite.ctypes.data, 80, 80, 2140, 3800, 1)
        assert canvas[3830, 2150].min() == 255
        assert not canvas[:, :2140].any()

        # An offscreen globe leaves every pixel in space, so no textures are sampled.
        cam = (ct.c_double * 18)(-2000, -2000, 100)
        lib.render(canvas.ctypes.data, cam, None, None)
        sky = canvas[:600].copy()
        assert np.count_nonzero(sky[:, :, 1] > 110) > 100
        cam[16] = 1
        lib.render(canvas.ctypes.data, cam, None, None)
        assert np.array_equal(canvas[:600], sky)
        # Sun on the right. Compare both hemispheres, including the terminator.
        cam = (ct.c_double * 18)(360, 640, 100, 1, 0, 0, 0, 1, 0, 0, 0, 1, 1, 0, 0)
        day = np.zeros((2700, 5400, 3), dtype=np.uint8)
        night = np.zeros((6750, 13500, 3), dtype=np.uint8)
        night[:3376, 13498:, 0] = 40
        lib.render(canvas.ctypes.data, cam, day.ctypes.data, night.ctypes.data)
        normal = canvas[1920].copy()
        # The former follow-strength slot must not affect either hemisphere.
        cam[15] = 1
        lib.render(canvas.ctypes.data, cam, day.ctypes.data, night.ctypes.data)
        assert np.array_equal(normal, canvas[1920])
        cam[17] = 0.45
        lib.render(canvas.ctypes.data, cam, day.ctypes.data, night.ctypes.data)
        assert np.array_equal(normal[:1081], canvas[1920, :1081])
        # Subtract the unchanged atmospheric contribution before measuring sunlight.
        dim = int(canvas[1920, 1230, 2])
        cam[17] = 1
        lib.render(canvas.ctypes.data, cam, day.ctypes.data, night.ctypes.data)
        base = int(canvas[1920, 1230, 2])
        assert np.array_equal(normal[:1081], canvas[1920, :1081])
        assert dim > base
        assert dim - base == pytest.approx(0.55 * (int(normal[1230, 2]) - base), abs=1)

        # The same overlay must preserve stars while shading terrain at full strength.
        canvas[:80, :80] = 200
        sprite[:, :, :3] = 0
        lib.shade_overlay(canvas.ctypes.data, sprite.ctypes.data, 80, 80, 0, 1, 0, 0, 10)
        assert canvas[1, 1, 0] == 0
        assert canvas[79, 79, 0] >= 150
    finally:
        if os.name == "nt":
            import _ctypes
            _ctypes.FreeLibrary(lib._handle)


def test_delayed_takeoff_after_midnight(tmp_path):
    flight = record(date="2025-01-01", departure="SGN", arrival="HAN",
                    scheduled_departure="22:45", scheduled_arrival="00:55",
                    departure_time="00:12", arrival_time="01:48", minutes=None)
    row = plan(history(tmp_path, [flight], "--duration-source", "clocks"))["rows"][0]
    assert row["scheduled_date"] == "2025-01-01"
    assert row["date"] == row["arrival_date"] == "2025-01-02"
    assert row["start"] == "2025-01-01T17:12:00+00:00"
    assert row["minutes"] == 96 and row["arrival_delay_minutes"] == 53


@pytest.mark.parametrize("planned,actual,expected", [
    ("00:15", "23:55", (-1, -20)), ("00:15", "23:15", (-1, -60)),
    ("10:00", "09:00", (0, -60)), ("10:00", "08:59", (1, 1379)),
    ("22:45", "00:12", (1, 87)), ("08:00", "01:00", (1, 1020)),
])
def test_departure_window(planned, actual, expected):
    from data import departure_timing
    assert departure_timing(dict(scheduled_departure=planned, departure_time=actual)) == expected


@pytest.mark.parametrize("fixed,day,delay", [(None, "2024-12-31", -20), ("2025-01-01", "2025-01-01", 1420)])
def test_early_departure_across_year(tmp_path, fixed, day, delay):
    flight = record(date="2025-01-01", scheduled_departure="00:15", departure_time="23:55",
                    actual_departure_date=fixed, scheduled_arrival="02:15", arrival_time="01:55", minutes=None)
    result = plan(history(tmp_path, [flight], "--duration-source", "clocks"))
    row = result["rows"][0]
    assert row["scheduled_date"] == "2025-01-01" and row["date"] == day
    assert row["departure_delay_minutes"] == delay and row["minutes"] == 120
    assert any("起飞延误超过12小时" in w["reason"] for w in result["audit"]["warnings"]) == bool(fixed)


def test_bgm_resolution_precedence_and_validation(tmp_path):
    from types import SimpleNamespace
    from generate_video import DEFAULT_BGM, resolve_bgm

    custom = tmp_path / "my_track.flac"
    custom.write_bytes(b"fLaC")
    cfg_track = tmp_path / "cfg_track.ogg"
    cfg_track.write_bytes(b"OggS")

    def make_res(cfg=None):
        return {"config": cfg or {}, "base": tmp_path, "audit": {}}

    # 1. Default -> built-in PD track
    r = make_res()
    info = resolve_bgm(SimpleNamespace(bgm=None, no_bgm=False, bgm_fade_in=None, bgm_fade_out=None), r)
    assert info["enabled"] is True and info["mode"] == "builtin" and info["path"] == DEFAULT_BGM
    assert r["audit"]["bgm"] == {
        "enabled": True,
        "mode": "builtin",
        "source": "default_bgm.ogg",
        "fade_in_seconds": 2.0,
        "fade_out_seconds": 3.5,
    }

    # 2. --bgm overrides config.bgm and records only basename (no private path)
    r = make_res({"bgm": str(cfg_track), "bgm_fade_in": 1.0, "bgm_fade_out": 2.5})
    info = resolve_bgm(SimpleNamespace(bgm=custom, no_bgm=False, bgm_fade_in=1.5, bgm_fade_out=None), r)
    assert info["enabled"] is True and info["mode"] == "custom" and info["path"] == custom
    assert r["audit"]["bgm"]["source"] == "my_track.flac"
    assert r["audit"]["bgm"]["fade_in_seconds"] == 1.5 and r["audit"]["bgm"]["fade_out_seconds"] == 2.5
    assert str(tmp_path) not in json.dumps(r["audit"]["bgm"])

    # 3. --no-bgm disables even when config specifies a track
    r = make_res({"bgm": str(cfg_track)})
    info = resolve_bgm(SimpleNamespace(bgm=None, no_bgm=True, bgm_fade_in=None, bgm_fade_out=None), r)
    assert info["enabled"] is False and info["path"] is None
    assert r["audit"]["bgm"] == {"enabled": False, "mode": "none"}

    # 4. config.bgm = False disables; config.bgm string loads relative/local asset
    r = make_res({"bgm": False})
    assert resolve_bgm(SimpleNamespace(bgm=None, no_bgm=False, bgm_fade_in=None, bgm_fade_out=None), r)["enabled"] is False
    r = make_res({"bgm": cfg_track.name})
    info = resolve_bgm(SimpleNamespace(bgm=None, no_bgm=False, bgm_fade_in=None, bgm_fade_out=None), r)
    assert info["enabled"] is True and info["mode"] == "custom" and info["path"].resolve() == cfg_track.resolve()

    # 5. Missing file & negative fades raise ValueError
    with pytest.raises(ValueError, match="找不到背景音乐"):
        resolve_bgm(SimpleNamespace(bgm=tmp_path / "missing.mp3", no_bgm=False, bgm_fade_in=None, bgm_fade_out=None), make_res())
    with pytest.raises(ValueError, match="fade-in"):
        resolve_bgm(SimpleNamespace(bgm=None, no_bgm=False, bgm_fade_in=-1.0, bgm_fade_out=None), make_res())
    with pytest.raises(ValueError, match="fade-out"):
        resolve_bgm(SimpleNamespace(bgm=None, no_bgm=False, bgm_fade_in=None, bgm_fade_out=-0.5), make_res())


def test_encode_bgm_command_and_no_bgm(tmp_path, monkeypatch):
    import ctypes as ct
    from types import SimpleNamespace
    import generate_video
    from generate_video import encode

    captured = {}

    class _FakeStdin:
        def write(self, data):
            pass

        def close(self):
            pass

    class _FakeProc:
        returncode = 0

        def __init__(self, cmd, stdin=None):
            captured["cmd"] = cmd
            self.stdin = _FakeStdin()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    with monkeypatch.context() as mp:
        mp.setattr(generate_video.shutil, "which", lambda name: f"/usr/bin/{name}")
        mp.setattr(generate_video.subprocess, "Popen", _FakeProc)
        mp.setattr(
            generate_video.subprocess,
            "check_output",
            lambda cmd: json.dumps({"streams": [{"width": 1920, "height": 1080, "nb_frames": "120", "r_frame_rate": "30/1"}]}),
        )
        rgb = ct.create_string_buffer(3840 * 2160 * 3)
        res = {"audit": {"frames": 120}}
        a = SimpleNamespace(resolution="1080p", encoder="libx264", frame_range=None)

        # Enabled BGM on 4.0s clip: fades clamp safely to <= 45% (1.8s)
        bgm = {"enabled": True, "mode": "builtin", "path": tmp_path / "bgm.ogg", "fade_in": 2.0, "fade_out": 3.5}
        encode(a, res, lambda i: rgb, tmp_path / "with_bgm.mp4", bgm=bgm)
        cmd = captured["cmd"]
        assert "-stream_loop" in cmd and "-1" in cmd
        assert "-map" in cmd and "0:v:0" in cmd and "1:a:0" in cmd
        assert "-c:a" in cmd and cmd[cmd.index("-c:a") + 1] == "aac"
        assert "-shortest" in cmd
        af = cmd[cmd.index("-af") + 1]
        assert "atrim=0:4.000000" in af and "afade=t=in:st=0:d=1.8000" in af and "afade=t=out:st=2.200000:d=1.8000" in af

        # Disabled / None BGM emits no audio flags
        encode(a, res, lambda i: rgb, tmp_path / "silent.mp4", bgm=None)
        cmd_silent = captured["cmd"]
        assert "-c:a" not in cmd_silent and "-af" not in cmd_silent and "-stream_loop" not in cmd_silent


@pytest.mark.parametrize("portrait", [False, True])
@pytest.mark.parametrize("count", [2, 128])
def test_route_callout_ink_alignment(tmp_path, portrait, count):
    from PIL import Image
    from generate_video import font_paths
    from video_fonts import make_label
    from video_scene import route_callout_parts, ink_bounds

    label = make_label(font_paths(args(tmp_path)), 2026)

    def fit(text, size, color, bold, shadow, width):
        sprite = label(text, size, color, bold, False, shadow)
        if sprite.shape[1] > width * 3:
            height = round(sprite.shape[0] * width * 3 / sprite.shape[1])
            sprite = np.asarray(Image.fromarray(sprite).resize((width * 3, height)))
        return sprite

    parts = route_callout_parts(fit, "最常飞航线 · 并列", "HKG → PEK", count, "香港国际 → 北京首都", portrait)
    boxes = []
    for sprite, x, y in parts:
        left, right, bottom = ink_bounds(sprite)
        boxes.append((round(x * 3) + left, round(x * 3) + right, round(y * 3) + bottom))
    title, *items, airports = boxes
    route, digits, unit = sorted(items)
    assert route[2] == digits[2] == unit[2]
    assert route[1] < digits[0] and digits[1] < unit[0]
    if portrait:
        assert title[1] < route[0] and title[2] == route[2]
        assert abs(sum(route[:2]) - sum(airports[:2])) <= 2
    else:
        assert title[1] == unit[1] == airports[1]


def test_awards_top_airports_and_airport_photo(tmp_path):
    from types import SimpleNamespace
    from PIL import Image
    from acquire_report_asset import acquire
    from generate_video import build_airport_photo_card, resolve_airport_photo

    # Verify top_airports counts both departures & arrivals (and preserves ties + top_routes)
    rows = [
        record(date="2026-01-10", flight="DEMO1", departure="PEK", arrival="CAN", distance=1888, minutes=180, departure_time="08:00"),
        record(date="2026-02-10", flight="DEMO2", departure="CAN", arrival="PEK", distance=1888, minutes=180, departure_time="09:00"),
        record(date="2026-03-10", flight="DEMO3", departure="PEK", arrival="SZX", distance=1970, minutes=185, departure_time="10:00"),
    ]
    res = plan(history(tmp_path, rows, "--year", "2026"))
    assert res["audit"]["top_airports"] == [("PEK", 3)]
    assert res["audit"]["top_routes"] == [(("PEK", "CAN"), 1), (("CAN", "PEK"), 1), (("PEK", "SZX"), 1)]

    # Fallback mode (no photo)
    assert resolve_airport_photo(SimpleNamespace(airport_photo=None, no_airport_photo=False), res) is None
    assert res["audit"]["airport_photo"] == {"enabled": False, "airport": "PEK", "mode": "iata_badge"}

    # Reuse flight-report acquire_report_asset(kind="airport_photo")
    src_photo = tmp_path / "src_pek.jpg"
    Image.new("RGB", (800, 500), (40, 120, 200)).save(src_photo)
    base_cand = {
        "kind": "airport_photo",
        "id": "pek",
        "source": "https://commons.wikimedia.org/wiki/File:Example.jpg",
        "credit": "Example Author",
        "license": "CC BY-SA 4.0",
        "local_file": str(src_photo),
        "extension": ".jpg",
    }
    with pytest.raises(ValueError, match="采纳候选并确认使用权利"):
        acquire(base_cand, tmp_path / "assets_bad")
    acquired = acquire({**base_cand, "accepted_by_user": True, "rights_confirmed": True}, tmp_path / "assets_ok")
    frag = json.loads(Path(acquired["config_fragment"]).read_text(encoding="utf-8"))
    assert "PEK" in frag["airport_photos"] and "PEK" in frag["airport_photo_evidence"]
    assert frag["airport_photo_evidence"]["PEK"]["sha256"] == acquired["sha256"]

    # Config airport_photos without evidence is rejected (same gate as airline logos)
    res["config"] = {"airport_photos": frag["airport_photos"]}
    res["base"] = tmp_path
    with pytest.raises(ValueError, match="缺少已确认授权记录"):
        resolve_airport_photo(SimpleNamespace(airport_photo=None, no_airport_photo=False), res)

    # Config airport_photos WITH verified evidence passes and records proof (no private path)
    res["config"] = frag
    resolved = resolve_airport_photo(SimpleNamespace(airport_photo=None, no_airport_photo=False), res)
    assert resolved == Path(frag["airport_photos"]["PEK"]).resolve()
    assert res["audit"]["airport_photo"]["enabled"] is True
    assert res["audit"]["airport_photo"]["airport"] == "PEK"
    assert res["audit"]["airport_photo"]["source"] == "PEK.jpg"
    assert res["audit"]["airport_photo"]["evidence"]["sha256"] == acquired["sha256"]
    assert str(tmp_path) not in json.dumps(res["audit"]["airport_photo"])

    # --no-airport-photo overrides config
    assert resolve_airport_photo(SimpleNamespace(airport_photo=None, no_airport_photo=True), res) is None
    assert res["audit"]["airport_photo"] == {"enabled": False, "airport": "PEK", "mode": "iata_badge"}

    # Card sprite dimensions (456+36 x 204+36 RGBA)
    card = build_airport_photo_card(resolved)
    assert card is not None and card.shape == (240, 492, 4)

    # Explicit CLI override, focus parsing, & missing file validation
    cli_photo = tmp_path / "cli_ap.jpg"
    Image.new("RGB", (640, 480), (180, 140, 80)).save(cli_photo)
    assert resolve_airport_photo(SimpleNamespace(airport_photo=cli_photo, no_airport_photo=False, airport_photo_focus="0.5,0.1"), res) == cli_photo
    assert res["audit"]["airport_photo"]["source"] == "cli_ap.jpg"
    assert res["audit"]["airport_photo"]["focus"] == [0.5, 0.1]
    assert build_airport_photo_card(cli_photo, focus=(0.5, 0.1)).shape == (240, 492, 4)
    with pytest.raises(ValueError, match="找不到机场照片"):
        resolve_airport_photo(SimpleNamespace(airport_photo=tmp_path / "missing.jpg", no_airport_photo=False), res)
    with pytest.raises(ValueError, match="airport-photo-focus"):
        resolve_airport_photo(SimpleNamespace(airport_photo=cli_photo, no_airport_photo=False, airport_photo_focus="0.5,1.8"), res)


def test_long_haul_camera_and_city_defaults(tmp_path):
    legs = [record(distance=750), record(date="2025-03-02", departure="HKG", arrival="MEL", distance=7408, minutes=535)]
    auto = plan(history(tmp_path, legs))
    assert auto["audit"]["follow_segments"] == [2]
    assert auto["audit"]["city_label_segments"] == [2]
    overview = plan(history(tmp_path, legs, "--camera", "overview", "--city-labels"))
    assert overview["audit"]["follow_segments"] == []
    assert overview["audit"]["city_label_segments"] == [1, 2]
    follow = plan(history(tmp_path, legs, "--camera", "follow", "--no-city-labels"))
    assert follow["audit"]["follow_segments"] == [1, 2]
    assert [r["follow_strength"] for r in follow["rows"]] == [1, 1]
    assert follow["audit"]["city_label_segments"] == []
    for key in ("distance_km", "flights", "minutes", "cities"):
        assert auto["audit"][key] == overview["audit"][key] == follow["audit"][key]


@pytest.mark.parametrize("km,expected", [(799, "overview"), (800, "follow"), (1500, "follow"), (2999, "follow"), (3000, "follow")])
def test_auto_follow_uses_displayed_distance(tmp_path, km, expected):
    flight = record(departure="SGN", arrival="PEK", distance=km, minutes=274)
    result = plan(history(tmp_path, [flight]))
    assert result["rows"][0]["camera"] == expected
    assert result["audit"]["follow_segments"] == ([1] if expected == "follow" else [])


def test_auto_follow_zoom_increases_with_distance():
    from video_plan import auto_follow_strength, segment_camera_state
    loc = {"AAA": (174, 20), "BBB": (-174, 20)}
    zooms = []
    for km in (799, 800, 1499, 1500, 2200, 2999, 3000, 3500):
        row = dict(a="AAA", b="BBB", follow_strength=auto_follow_strength(km))
        start, mid, end = (segment_camera_state(row, loc, 0, p)[0] for p in (0, 0.5, 1))
        assert all(abs(cam[0]) > 165 for cam in (start, mid, end))
        assert start[3] == pytest.approx(end[3])
        zooms.append(start[3] / mid[3])
    assert zooms[0] == 1
    assert zooms[3] == pytest.approx((1180 / 640) ** auto_follow_strength(1500))
    assert 1.39 < zooms[4] < 1.41  # 2200 km, formerly 1.52

    assert all(a < b for a, b in zip(zooms[:-2], zooms[1:]))
    assert zooms[-1] == zooms[-2] == pytest.approx(1180 / 640)


def test_follow_crosses_dateline_at_short_arc():
    from video_plan import follow_camera
    a, b = (170, 0), (-170, 0)
    start, middle, end = (follow_camera(a, b, t) for t in (0, 0.5, 1))
    assert start[:2] == pytest.approx(a)
    assert end[:2] == pytest.approx(b)
    assert abs(middle[0]) == pytest.approx(180)
    assert middle[3] < start[3] == end[3]


def test_city_labels_use_place_coordinates():
    places = json.loads((BASE / "assets/data/video_cities.json").read_text("utf8"))
    assert all(-180 <= lon <= 180 and -90 <= lat <= 90 for _, lon, lat, _ in places)
    assert any(name == "悉尼" and abs(lon - 151.21) < .02 and abs(lat + 33.87) < .02
               for name, lon, lat, _ in places)
    assert not any(name == "阿加尼亚" for name, *_ in places)

@pytest.mark.parametrize("name", ["北京", "新加坡", "胡志明市", "伊斯坦布尔", "圣弗朗西斯科", "布宜诺斯艾利斯", "圣克鲁斯德特内里费"])
def test_intro_reels(name):
    from video_reels import sequences, roll, MOTION
    from PIL import ImageFont

    cities = sequences(2026, name)
    assert cities == sequences(2026, name)
    for words, row in zip(cities, MOTION[0]):
        assert len("".join(words)) == round(abs(row) / 126) - 1
        assert all(2 <= len(word) <= 4 for word in words)
    for width in (720, 1280):
        def font(size, bold):
            return ImageFont.load_default()
        def paste(tile, x, y, opacity):
            assert 0 <= x and x + tile.shape[1] / 3 <= width
        for t in (0.7, 1.3, 2.7, 4.7):
            roll(font, paste, 2026, name, width, t, 200, 1)


def test_video_typefaces(tmp_path, monkeypatch):
    import video_fonts
    from generate_video import font_paths

    for key in ("FLIGHT_ATLAS_FONT", "FLIGHT_ATLAS_FONT_BOLD"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(video_fonts, "misans_path", lambda bold: "bold.ttf" if bold else "body.ttf")
    assert font_paths(args(tmp_path))[:2] == ("body.ttf", "bold.ttf")
    custom = args(tmp_path, "--font", "a.ttf", "--bold-font", "b.ttf", "--iata-font", "c.ttf")
    assert font_paths(custom) == ("a.ttf", "b.ttf", "c.ttf")
    monkeypatch.setattr(video_fonts, "misans_path", lambda bold: None)
    fonts = font_paths(args(tmp_path))
    label = video_fonts.make_label(fonts, 2026)
    for text, size in (("2026", 26), ("年度飞行回顾", 46), ("SGN → PEK", 57),
                       ("CA904", 18), ("PEK", 30), ("100,118", 108)):
        pixels = label(text, size, "#ffffff", 2)
        assert pixels.shape[2] == 4 and pixels[:, :, 3].max() > 200
    assert video_fonts.face("orbitron", 90).getlength("0") < 1.14 * 0.94 * 90 / 1.12

@pytest.mark.parametrize("size", [17, 18])
def test_event_icons_render_without_emoji_font(size):
    from video_fonts import ASSETS, make_label

    # Use a Latin-only font so a missing glyph cannot pass as an icon.
    label = make_label((str(ASSETS / "spacegrotesk.ttf"),) * 3, 2026)
    icons = []
    for suffix in ("👋", "🛫", "🎂"):
        image = label("ABC" + suffix, size, "white", True)
        assert np.array_equal(image, label("ABC" + suffix + "\ufe0f", size, "white", True))
        icon = image[:, -size * 3 - 12:-12].astype(int)
        assert np.count_nonzero((icon[..., 0] - icon[..., 2] > 50) & (icon[..., 3] > 200)) > 100
        icons.append(icon.tobytes())
    assert len(set(icons)) == 3
