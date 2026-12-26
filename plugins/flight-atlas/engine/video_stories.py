"""Single entry point for structured flight events, short eggs, and annual stories.

Pure Python (no numpy/PIL). video_plan.py supplies prepared rows, read-only history
index, weather/optional cues, and timeline frame estimates; video_scene.py only renders
the finalized plan.
"""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
import re

from mileage import CITIES
from models import CODE_FAMILY, GENERIC_FAMILY

# ── Centralized thresholds ───────────────────────────────────────────────────
STORY_SCORE_THRESHOLD = 70
STORY_MIN_SPACING_FRAMES = 450  # 15s @ 30 fps
DENSITY_WINDOW_FRAMES = 300     # 10s @ 30 fps
DENSITY_MAX_CUES = 3

FIRST_LAST_MIN_DAYS = 90
RETURN_ORIGIN_SHORT_DAYS = 30
REUNION_MIN_DAYS = 30
ROUNDTRIP_MAX_HOURS = 48.0
FLIGHT_REUNION_MIN_DAYS = 90
FLIGHT_REUNION_MAX_FREQ = 3
REVISIT_MIN_DAYS = 180
REVISIT_MAX_ANNUAL_ARRIVALS = 2
CONTINUOUS_MIN_LEGS = 3
CONTINUOUS_MAX_LAYOVER_HOURS = 12.0
CONTINUOUS_MAX_TOTAL_HOURS = 48.0
FREQUENT_ROUTE_NODES = (5, 10, 20, 30, 50)
HISTORY_KM_MILESTONES = (100000, 200000, 300000, 500000, 1000000)
HISTORY_FLIGHT_MILESTONES = (100, 200, 300, 500, 1000)

LONG_STORY_DEFAULT_FRAMES = 66   # 2.2s @ 30 fps
RELIGHT_STORY_DEFAULT_FRAMES = 74  # 13f enter + 48f full read + 13f exit @ 30 fps
SHORT_STORY_DEFAULT_FRAMES = 42  # 1.4s @ 30 fps
FREQUENT_BOOST_FRAMES = 18       # 0.6s @ 30 fps

# Display priority order (lower number = higher priority when competing)
# 10: birthday & airport/airline farewells
# 20: longest / shortest & high-score annual stories
# 30: weather temp diff, waiting record, delay, new/museum aircraft
# 40: fixed-ratio cumulative distance/hour milestones (reserved window, immovable)
# 50: every 10th segment count (yields freely; corner counter stays visible)
PRIORITY_ORDER = {
    "birthday": 10,
    "airport_open": 10,
    "airport_close": 10,
    "farewell": 10,
    "new_year_takeoff": 15,
    "longest": 20,
    "shortest": 20,
    "first_last_same_dep": 18,
    "return_to_origin": 19,
    "same_aircraft_roundtrip": 20,
    "aircraft_reunion": 20,
    "flight_reunion": 24,
    "revisit_place": 24,
    "continuous_journey": 23,
    "frequent_route": 26,
    "history_milestone": 22,
    "first_aircraft_family": 22,
    "annual_first": 25,
    "max_temp_diff": 30,
    "waiting_record": 30,
    "aircraft_new": 30,
    "aircraft_museum": 30,
    "delay": 30,
    "milestone_hours": 40,
    "milestone_km": 40,
    "every_10": 50,
}

STORY_KINDS = {
    "new_year_takeoff",
    "first_last_same_dep",
    "return_to_origin",
    "aircraft_reunion",
    "same_aircraft_roundtrip",
    "flight_reunion",
    "revisit_place",
    "frequent_route",
    "continuous_journey",
    "history_milestone",
    "first_aircraft_family",
}

LEGACY_EXTRA_KINDS = {"reunion", "longest", "shortest", "max_temp_diff", "waiting_record"}


def story_quota(n_flights):
    """Maximum number of long stories allowed for an annual flight count."""
    if n_flights <= 0:
        return 0
    if n_flights <= 5:
        return 1
    if n_flights <= 20:
        return 2
    if n_flights <= 50:
        return 3
    if n_flights <= 100:
        return 4
    return 5


def _route_sites(r):
    return tuple(r.get("sites", (r["a"], r["b"])))


def _parse_date(s):
    try:
        return date.fromisoformat(str(s))
    except (TypeError, ValueError):
        return None


def _norm_flight_exact(value):
    """Uppercase without whitespace, preserving leading zeros (e.g. CA009 -> CA009)."""
    return re.sub(r"\s+", "", str(value or "").upper())


def _model_family(code):
    if not code or code == "未记录":
        return None
    if code in GENERIC_FAMILY:
        return GENERIC_FAMILY[code]
    fam = CODE_FAMILY.get(code)
    return fam[0] if fam else None


def _family_display(code):
    fam = _model_family(code)
    if not fam:
        return None
    return f"{fam} 家族"


def _place_short(r, idx):
    labels = r.get("map_labels")
    if labels and len(labels) == 2 and labels[idx]:
        return labels[idx]
    return r["dep"] if idx == 0 else r["arr"]


def _conflicting_msns(rows, history_index):
    """Return set of registrations that map to more than one distinct non-empty MSN."""
    msns_by_reg = defaultdict(set)
    for r in rows:
        reg = r.get("registration")
        msn = str(r.get("msn") or "").strip()
        if reg and msn:
            msns_by_reg[reg].add(msn)
    for h in history_index or ():
        reg = h.get("registration")
        msn = str(h.get("msn") or "").strip()
        if reg and msn:
            msns_by_reg[reg].add(msn)
    return {reg for reg, msns in msns_by_reg.items() if len(msns) > 1}


def _score_dict(rarity=0, time_relation=0, year_endpoints=0, link_strength=0, map_readability=0):
    bd = {
        "rarity": int(rarity),
        "time_relation": int(time_relation),
        "year_endpoints": int(year_endpoints),
        "link_strength": int(link_strength),
        "map_readability": int(map_readability),
    }
    return sum(bd.values()), bd


def _make_candidate(
    cid,
    kind,
    group,
    category,
    seg_idx,
    rows,
    title,
    subtitle="",
    *,
    related_indices=None,
    trigger_phase="in_flight",
    ratio=None,
    evidence=None,
    score=0,
    score_breakdown=None,
    evidence_completeness=1.0,
    suggested_frames=SHORT_STORY_DEFAULT_FRAMES,
    display_mode="badge",
    map_highlight=None,
    cross_year=False,
    replaces_kind=None,
):
    rel = list(related_indices) if related_indices is not None else [seg_idx]
    if seg_idx not in rel:
        rel.append(seg_idx)
    rel = sorted(set(rel))
    return {
        "id": cid,
        "kind": kind,
        "group": group,
        "category": category,
        "segment": seg_idx + 1,
        "segment_index": seg_idx,
        "related_segments": [k + 1 for k in rel],
        "related_indices": rel,
        "source_rows": [rows[k]["row"] for k in rel if 0 <= k < len(rows)],
        "flight": rows[seg_idx]["f"],
        "trigger_phase": trigger_phase,
        "ratio": ratio,
        "evidence": evidence or {},
        "title": title,
        "subtitle": subtitle,
        "priority": PRIORITY_ORDER.get(kind, 35),
        "score": int(score),
        "score_breakdown": score_breakdown or {},
        "evidence_completeness": round(float(evidence_completeness), 2),
        "suggested_frames": int(suggested_frames),
        "display_mode": display_mode,
        "map_highlight": map_highlight or {"mode": "none"},
        "cross_year": bool(cross_year),
        "replaces_kind": replaces_kind,
    }


def _collect_story_candidates(rows, history_index, history_complete, year, birth, registration_coverage):
    """Detect all Group A and Group B story candidates with strict fact verification."""
    candidates = []
    skipped = []
    n = len(rows)
    if n == 0:
        return candidates, skipped

    conflict_regs = _conflicting_msns(rows, history_index)
    for reg in sorted(conflict_regs):
        skipped.append(
            {
                "id": f"msn-conflict:{reg}",
                "kind": "aircraft_reunion",
                "group": "A",
                "segment": None,
                "title": f"同机重逢 · {reg}",
                "reason": "msn_conflict",
                "detail": f"注册号 {reg} 存在多个冲突 MSN，已禁用同机故事",
            }
        )

    dep_site_counts = Counter(_route_sites(r)[0] for r in rows)
    arr_site_counts = Counter(_route_sites(r)[1] for r in rows)
    partial_reg = registration_coverage.get("missing_or_unverifiable", 0) > 0

    # ── A5: New Year early-morning takeoff ────────────────────────────────────
    r0 = rows[0]
    if r0["date"] == f"{year}-01-01":
        if not r0.get("scheduled_start"):
            hh, mm = map(int, r0["takeoff"].split(":"))
            if 0 <= hh < 6:
                mins_after = hh * 60 + mm
                if hh == 0:
                    title = f"新年第 {mins_after} 分钟，你已起飞" if mins_after > 0 else "新年零点，你已起飞"
                    score, bd = _score_dict(rarity=26, time_relation=24, year_endpoints=20, link_strength=15, map_readability=5)
                else:
                    title = "新年首日，凌晨启程"
                    score, bd = _score_dict(rarity=20, time_relation=21, year_endpoints=20, link_strength=15, map_readability=5)
                candidates.append(
                    _make_candidate(
                        "A:new_year_takeoff:1",
                        "new_year_takeoff",
                        "A",
                        "story",
                        0,
                        rows,
                        title,
                        f"{year}.01.01  {r0['takeoff']}  {r0['f']}",
                        trigger_phase="in_flight",
                        evidence={"date": r0["date"], "takeoff": r0["takeoff"], "scheduled_start": False},
                        score=score,
                        score_breakdown=bd,
                        suggested_frames=SHORT_STORY_DEFAULT_FRAMES,
                        display_mode="short_badge",
                        map_highlight={"mode": "none"},
                        replaces_kind="annual_first",
                    )
                )
        else:
            skipped.append(
                {
                    "id": "A:new_year_takeoff:1",
                    "kind": "new_year_takeoff",
                    "group": "A",
                    "segment": 1,
                    "title": "新年凌晨起飞",
                    "reason": "scheduled_time_only",
                    "detail": "首段仅具备表定起飞时间，禁用分钟级新年文案",
                }
            )

    # ── A1: First & last departing from the same rare site (>= 90 days) ──────
    if n >= 2:
        first_dep = _route_sites(rows[0])[0]
        last_dep = _route_sites(rows[-1])[0]
        d0, d_last = _parse_date(rows[0]["date"]), _parse_date(rows[-1]["date"])
        if first_dep == last_dep and d0 and d_last:
            span_days = (d_last - d0).days
            cnt = dep_site_counts[first_dep]
            if cnt == 2 and span_days >= FIRST_LAST_MIN_DAYS:
                # Never say "重返" because intermediate arrival may exist.
                place = _place_short(rows[0], 0)
                score, bd = _score_dict(rarity=30, time_relation=25, year_endpoints=20, link_strength=15, map_readability=10)
                candidates.append(
                    _make_candidate(
                        f"A:first_last_same_dep:{n}",
                        "first_last_same_dep",
                        "A",
                        "story",
                        n - 1,
                        rows,
                        f"{span_days} 天后，再次从这里起飞",
                        f"年初 {rows[0]['date']} · {rows[0]['f']} 自{place}出发",
                        related_indices=[0, n - 1],
                        trigger_phase="pre_takeoff",
                        evidence={
                            "site": first_dep,
                            "departure_count": cnt,
                            "span_days": span_days,
                            "first_date": rows[0]["date"],
                            "last_date": rows[-1]["date"],
                        },
                        score=score,
                        score_breakdown=bd,
                        suggested_frames=RELIGHT_STORY_DEFAULT_FRAMES,
                        display_mode="story_route_relight",
                        map_highlight={
                            "mode": "relight_route",
                            "target_segment": 0,
                            "shared_site": first_dep,
                        },
                    )
                )
            elif cnt > 2:
                skipped.append(
                    {
                        "id": f"A:first_last_same_dep:{n}",
                        "kind": "first_last_same_dep",
                        "group": "A",
                        "segment": n,
                        "title": "首尾同地出发",
                        "reason": "frequent_departure_site",
                        "detail": f"{first_dep} 全年出发 {cnt} 次，不满足低频且仅首尾两次条件",
                    }
                )
            elif span_days < FIRST_LAST_MIN_DAYS:
                skipped.append(
                    {
                        "id": f"A:first_last_same_dep:{n}",
                        "kind": "first_last_same_dep",
                        "group": "A",
                        "segment": n,
                        "title": "首尾同地出发",
                        "reason": "span_too_short",
                        "detail": f"首末出发跨度 {span_days} 天 < {FIRST_LAST_MIN_DAYS} 天",
                    }
                )

    # ── A2: Return to origin / reverse route at final segment ────────────────
    if n >= 2:
        first_pair = _route_sites(rows[0])
        last_pair = _route_sites(rows[-1])
        d0, d_last = _parse_date(rows[0]["date"]), _parse_date(rows[-1]["date"])
        if last_pair[1] == first_pair[0]:
            span_days = (d_last - d0).days if d0 and d_last else 0
            exact_reverse = last_pair[0] == first_pair[1]
            short_two_leg = n == 2 and span_days < RETURN_ORIGIN_SHORT_DAYS
            rarity = 0 if short_two_leg else (30 if arr_site_counts[last_pair[1]] <= 2 else 15)
            time_rel = 5 if short_two_leg else (25 if span_days >= 180 else 18 if span_days >= 90 else 10)
            link = 15 if exact_reverse else 12
            score, bd = _score_dict(
                rarity=rarity,
                time_relation=time_rel,
                year_endpoints=20,
                link_strength=link,
                map_readability=10,
            )
            title = "最后一段，沿原路飞回年初起点" if exact_reverse and not short_two_leg else "最后一段，飞回年初出发的地方"
            candidates.append(
                _make_candidate(
                    f"A:return_to_origin:{n}",
                    "return_to_origin",
                    "A",
                    "story",
                    n - 1,
                    rows,
                    title,
                    f"年初 {rows[0]['date']} 自{_place_short(rows[0], 0)}出发",
                    related_indices=[0, n - 1],
                    trigger_phase="pre_takeoff",
                    evidence={
                        "origin_site": first_pair[0],
                        "exact_reverse": exact_reverse,
                        "span_days": span_days,
                        "short_two_leg": short_two_leg,
                    },
                    score=score,
                    score_breakdown=bd,
                    suggested_frames=LONG_STORY_DEFAULT_FRAMES,
                    display_mode="story_route_relight",
                    map_highlight={
                        "mode": "relight_route",
                        "target_segment": 0,
                        "shared_site": first_pair[0],
                    },
                )
            )

    # ── A4: Same-aircraft adjacent reverse roundtrip (<= 48h) ────────────────
    roundtrip_regs = set()
    for i in range(1, n):
        prev, cur = rows[i - 1], rows[i]
        reg_p, reg_c = prev.get("registration"), cur.get("registration")
        if not reg_p or reg_p != reg_c or reg_p in conflict_regs:
            continue
        p_sites, c_sites = _route_sites(prev), _route_sites(cur)
        if p_sites != (c_sites[1], c_sites[0]):
            continue
        try:
            prev_arr_utc = datetime.fromisoformat(prev["start"]) + timedelta(minutes=prev["minutes"])
            cur_dep_utc = datetime.fromisoformat(cur["start"])
            gap_h = (cur_dep_utc - prev_arr_utc).total_seconds() / 3600.0
        except (ValueError, TypeError, KeyError):
            continue
        if not (0.0 <= gap_h <= ROUNDTRIP_MAX_HOURS):
            continue
        roundtrip_regs.add(reg_p)
        dp, dc = _parse_date(prev["date"]), _parse_date(cur["date"])
        adj_day = bool(dp and dc and (dc - dp).days == 1)
        sub = f"昨天去程同机 · {prev['f']}" if adj_day else f"去程同机 · {prev['f']}"
        time_rel = 25 if gap_h <= 24.0 else 18
        year_ep = 10 if (i - 1 == 0 or i == n - 1) else 0
        # Same-aircraft back-to-back reverse flight is rare within a year.
        score, bd = _score_dict(rarity=30, time_relation=time_rel, year_endpoints=year_ep, link_strength=15, map_readability=10)
        candidates.append(
            _make_candidate(
                f"A:same_aircraft_roundtrip:{i + 1}:{reg_p}",
                "same_aircraft_roundtrip",
                "A",
                "story",
                i,
                rows,
                f"返程又坐上了 {reg_p}",
                sub,
                related_indices=[i - 1, i],
                trigger_phase="in_flight",
                evidence={
                    "registration": reg_p,
                    "msn": cur.get("msn") or prev.get("msn"),
                    "gap_hours": round(gap_h, 2),
                    "adjacent_local_day": adj_day,
                    "prev_flight": prev["f"],
                    "prev_date": prev["date"],
                },
                score=score,
                score_breakdown=bd,
                suggested_frames=LONG_STORY_DEFAULT_FRAMES,
                display_mode="story_reunion",
                map_highlight={
                    "mode": "relight_route",
                    "target_segment": i - 1,
                    "shared_site": p_sites[1],
                },
            )
        )

    # ── A3: Aircraft reunion (>= 30 days, once per tail, nearest prior) ──────
    # Build lookup of verified prior sightings from read-only history + current year.
    seen_reg_events = defaultdict(list)
    for h in history_index or ():
        reg = h.get("registration")
        if reg and reg not in conflict_regs and _parse_date(h.get("date")):
            seen_reg_events[reg].append(
                {
                    "date": h["date"],
                    "flight": h["flight"],
                    "a": h["a"],
                    "b": h["b"],
                    "seg_idx": None,
                    "cross_year": True,
                }
            )
    reunion_used_regs = set()
    reg_total_2026 = Counter(r["registration"] for r in rows if r.get("registration"))
    for i, r in enumerate(rows):
        reg = r.get("registration")
        if not reg or reg in conflict_regs:
            continue
        cur_d = _parse_date(r["date"])
        prior_list = [e for e in seen_reg_events[reg] if _parse_date(e["date"]) and _parse_date(e["date"]) < cur_d]
        if prior_list and reg not in reunion_used_regs and reg not in roundtrip_regs:
            nearest = max(prior_list, key=lambda e: e["date"])
            gap_days = (cur_d - _parse_date(nearest["date"])).days
            if gap_days >= REUNION_MIN_DAYS:
                reunion_used_regs.add(reg)
                cnt = reg_total_2026[reg]
                rarity = 30 if cnt <= 2 else (15 if cnt <= 4 else 0)
                time_rel = 25 if gap_days >= 180 else (18 if gap_days >= 90 else 10)
                year_ep = 10 if (i == n - 1 or nearest.get("seg_idx") == 0) else 0
                cross_yr = bool(nearest["cross_year"])
                map_read = 5 if cross_yr else 10
                score, bd = _score_dict(rarity=rarity, time_relation=time_rel, year_endpoints=year_ep, link_strength=15, map_readability=map_read)
                # Never claim "隔了多少次" or "首次乘坐" when registrations may be partial
                sub = f"相隔 {gap_days} 天 · 上次 {nearest['date']} {nearest['flight']}"
                rel = [i] if cross_yr or nearest["seg_idx"] is None else [nearest["seg_idx"], i]
                candidates.append(
                    _make_candidate(
                        f"A:aircraft_reunion:{i + 1}:{reg}",
                        "aircraft_reunion",
                        "A",
                        "story",
                        i,
                        rows,
                        f"同机重逢 · {reg}",
                        sub,
                        related_indices=rel,
                        trigger_phase="in_flight",
                        evidence={
                            "registration": reg,
                            "msn": r.get("msn"),
                            "gap_days": gap_days,
                            "prev_date": nearest["date"],
                            "prev_flight": nearest["flight"],
                            "cross_year": cross_yr,
                            "partial_coverage": partial_reg,
                        },
                        score=score,
                        score_breakdown=bd,
                        suggested_frames=LONG_STORY_DEFAULT_FRAMES,
                        display_mode="story_reunion",
                        map_highlight=(
                            {"mode": "none"}
                            if cross_yr or nearest["seg_idx"] is None
                            else {
                                "mode": "relight_route",
                                "target_segment": nearest["seg_idx"],
                                "shared_site": _route_sites(r)[1]
                                if _route_sites(r)[1] in _route_sites(rows[nearest["seg_idx"]])
                                else _route_sites(r)[0],
                            }
                        ),
                        cross_year=cross_yr,
                    )
                )
        seen_reg_events[reg].append(
            {
                "date": r["date"],
                "flight": r["f"],
                "a": r["a"],
                "b": r["b"],
                "seg_idx": i,
                "cross_year": False,
            }
        )

    # ── B1: Flight-number reunion (same operating flight, same sites, >=90d) ─
    flight_routes = defaultdict(set)
    for r in rows:
        fn = _norm_flight_exact(r.get("raw_flight") or r["f"])
        if fn:
            flight_routes[fn].add(_route_sites(r))
    flight_seen = defaultdict(list)
    flight_counts = Counter(
        (_norm_flight_exact(r.get("raw_flight") or r["f"]), _route_sites(r)) for r in rows
    )
    for i, r in enumerate(rows):
        fn = _norm_flight_exact(r.get("raw_flight") or r["f"])
        sites = _route_sites(r)
        if not fn or r.get("codeshare_unverified"):
            continue
        if len(flight_routes[fn]) > 1:
            continue
        if flight_counts[(fn, sites)] > FLIGHT_REUNION_MAX_FREQ:
            continue
        cur_d = _parse_date(r["date"])
        prevs = flight_seen[(fn, sites)]
        if prevs and cur_d:
            prev_i = prevs[-1]
            prev_d = _parse_date(rows[prev_i]["date"])
            gap_days = (cur_d - prev_d).days if prev_d else 0
            if gap_days >= FLIGHT_REUNION_MIN_DAYS:
                cnt = flight_counts[(fn, sites)]
                rarity = 30 if cnt == 2 else 15
                time_rel = 25 if gap_days >= 180 else 18
                year_ep = 10 if (prev_i == 0 or i == n - 1) else 0
                score, bd = _score_dict(rarity=rarity, time_relation=time_rel, year_endpoints=year_ep, link_strength=15, map_readability=10)
                candidates.append(
                    _make_candidate(
                        f"B:flight_reunion:{i + 1}:{fn}",
                        "flight_reunion",
                        "B",
                        "story",
                        i,
                        rows,
                        f"再搭同一班 · {fn}",
                        f"相隔 {gap_days} 天 · 上次 {rows[prev_i]['date']}",
                        related_indices=[prev_i, i],
                        trigger_phase="pre_takeoff",
                        evidence={
                            "flight_exact": fn,
                            "sites": list(sites),
                            "gap_days": gap_days,
                            "prev_date": rows[prev_i]["date"],
                            "count": cnt,
                        },
                        score=score,
                        score_breakdown=bd,
                        suggested_frames=RELIGHT_STORY_DEFAULT_FRAMES,
                        display_mode="story_route_relight",
                        map_highlight={"mode": "relight_route", "target_segment": prev_i, "shared_site": sites[0]},
                    )
                )
        flight_seen[(fn, sites)].append(i)

    # ── B2: Revisit rare exact arrival site (>= 180 days) ────────────────────
    arr_seen = defaultdict(list)
    for h in history_index or ():
        arr_site = h.get("b_site") or h.get("b")
        if arr_site and _parse_date(h.get("date")):
            arr_seen[arr_site].append((h["date"], None, True))
    site_total_appearances = Counter()
    for r in rows:
        rs = _route_sites(r)
        site_total_appearances[rs[0]] += 1
        site_total_appearances[rs[1]] += 1

    for i, r in enumerate(rows):
        site = _route_sites(r)[1]
        cur_city = CITIES.get(r["b"], r["b"])
        cur_d = _parse_date(r["date"])
        prevs = [item for item in arr_seen[site] if _parse_date(item[0]) and _parse_date(item[0]) < cur_d]
        if prevs and arr_site_counts[site] <= REVISIT_MAX_ANNUAL_ARRIVALS:
            prev_date, prev_idx, cross_yr = max(prevs, key=lambda x: x[0])
            gap_days = (cur_d - _parse_date(prev_date)).days
            if gap_days >= REVISIT_MIN_DAYS:
                place = _place_short(r, 1)
                mid_dep_count = 0
                mid_same_city_count = 0
                if prev_idx is not None:
                    for k in range(prev_idx + 1, i):
                        ks = _route_sites(rows[k])
                        if ks[0] == site:
                            mid_dep_count += 1
                        if (ks[0] != site and CITIES.get(rows[k]["a"], rows[k]["a"]) == cur_city) or (
                            ks[1] != site and CITIES.get(rows[k]["b"], rows[k]["b"]) == cur_city
                        ):
                            mid_same_city_count += 1
                total_app = site_total_appearances[site]
                # Penalize airports frequently used in between so revisit stories stay meaningful
                if mid_dep_count >= 2 or total_app >= 4:
                    rarity = 5
                elif mid_dep_count == 1 or mid_same_city_count > 0:
                    rarity = 15
                else:
                    rarity = 30
                year_ep = 10 if (prev_idx == 0 or i == n - 1) else 0
                score, bd = _score_dict(
                    rarity=rarity,
                    time_relation=25,
                    year_endpoints=year_ep,
                    link_strength=15,
                    map_readability=5 if cross_yr else 10,
                )
                candidates.append(
                    _make_candidate(
                        f"B:revisit_place:{i + 1}:{site}",
                        "revisit_place",
                        "B",
                        "story",
                        i,
                        rows,
                        f"时隔 {gap_days} 天，再次飞抵{place}",
                        f"上次飞抵 {prev_date}",
                        related_indices=[i] if cross_yr or prev_idx is None else [prev_idx, i],
                        trigger_phase="landing",
                        evidence={
                            "site": site,
                            "gap_days": gap_days,
                            "prev_date": prev_date,
                            "cross_year": cross_yr,
                            "mid_dep_count": mid_dep_count,
                            "mid_same_city_count": mid_same_city_count,
                            "site_total_appearances": total_app,
                        },
                        score=score,
                        score_breakdown=bd,
                        suggested_frames=RELIGHT_STORY_DEFAULT_FRAMES,
                        display_mode="story_route_relight",
                        map_highlight=(
                            {"mode": "none"}
                            if cross_yr or prev_idx is None
                            else {"mode": "relight_route", "target_segment": prev_idx, "shared_site": site}
                        ),
                        cross_year=cross_yr,
                    )
                )
        arr_seen[site].append((r["date"], i, False))

    # ── B3: Frequent undirected route milestone (5, 10, 20, ...) ─────────────
    undir_counts = Counter()
    undir_members = defaultdict(list)
    freq_cands = []
    for i, r in enumerate(rows):
        pair = tuple(sorted((r["a"], r["b"])))
        undir_counts[pair] += 1
        undir_members[pair].append(i)
        cnt = undir_counts[pair]
        if cnt in FREQUENT_ROUTE_NODES:
            ratio_share = cnt / max(1, n)
            rarity = 30 if ratio_share >= 0.20 else (22 if ratio_share >= 0.12 else 14)
            time_rel = 18 if cnt >= 10 else 12
            score, bd = _score_dict(rarity=rarity, time_relation=time_rel, year_endpoints=0, link_strength=15, map_readability=10)
            c0, c1 = _place_short(r, 0), _place_short(r, 1)
            # Keep deterministic pair label ordering
            if (r["a"], r["b"]) != pair:
                c0, c1 = c1, c0
            freq_cands.append(
                _make_candidate(
                    f"B:frequent_route:{i + 1}:{pair[0]}-{pair[1]}:{cnt}",
                    "frequent_route",
                    "B",
                    "story",
                    i,
                    rows,
                    f"{c0}—{c1}，第 {cnt} 次飞行",
                    "双向航段累计",
                    related_indices=list(undir_members[pair]),
                    trigger_phase="in_flight",
                    evidence={"pair": list(pair), "undirected_count": cnt, "share": round(ratio_share, 3)},
                    score=score,
                    score_breakdown=bd,
                    suggested_frames=SHORT_STORY_DEFAULT_FRAMES,
                    display_mode="story_frequent_route",
                    map_highlight={"mode": "pulse_undirected", "pair": list(pair), "frames": FREQUENT_BOOST_FRAMES},
                )
            )
    if freq_cands:
        # Pick the single most meaningful milestone across the whole year
        best_freq = max(freq_cands, key=lambda c: (c["evidence"]["undirected_count"], c["evidence"]["share"], c["score"], -c["segment"]))
        candidates.append(best_freq)

    # ── B4: Continuous multi-leg journey (>= 3 legs, layover 0..12h, <= 48h) ─
    run_indices = []
    def _flush_run(idxs):
        if len(idxs) < CONTINUOUS_MIN_LEGS:
            return
        start_r, end_r = rows[idxs[0]], rows[idxs[-1]]
        try:
            t_start = datetime.fromisoformat(start_r["start"])
            t_end = datetime.fromisoformat(end_r["start"]) + timedelta(minutes=end_r["minutes"])
            total_h = (t_end - t_start).total_seconds() / 3600.0
        except (ValueError, TypeError, KeyError):
            return
        if not (0.0 < total_h <= CONTINUOUS_MAX_TOTAL_HOURS):
            return
        # Trim suffix if total duration exceeds 48h? No, skip invalid whole run.
        hrs_text = f"{total_h:.1f}".removesuffix(".0")
        rarity = 28 if len(idxs) >= 4 else 22
        time_rel = 25 if len(idxs) >= 4 else 18
        year_ep = 10 if (idxs[0] == 0 or idxs[-1] == n - 1) else 0
        score, bd = _score_dict(rarity=rarity, time_relation=time_rel, year_endpoints=year_ep, link_strength=15, map_readability=10)
        candidates.append(
            _make_candidate(
                f"B:continuous_journey:{idxs[-1] + 1}:{len(idxs)}",
                "continuous_journey",
                "B",
                "story",
                idxs[-1],
                rows,
                f"连飞 {len(idxs)} 段 · 全程含候机 {hrs_text} 小时",
                f"{start_r['a']} → {end_r['b']}",
                related_indices=list(idxs),
                trigger_phase="landing",
                evidence={
                    "legs": len(idxs),
                    "total_elapsed_hours": round(total_h, 2),
                    "flight_minutes_sum": sum(rows[k]["minutes"] for k in idxs),
                },
                score=score,
                score_breakdown=bd,
                suggested_frames=LONG_STORY_DEFAULT_FRAMES,
                display_mode="story_route_relight",
                map_highlight={"mode": "relight_route", "target_segment": idxs[0], "shared_site": _route_sites(end_r)[0]},
            )
        )

    for i, r in enumerate(rows):
        if r.get("estimated") or r.get("scheduled_start") or not r.get("start"):
            _flush_run(run_indices)
            run_indices = []
            continue
        if not run_indices:
            run_indices = [i]
            continue
        prev = rows[run_indices[-1]]
        same_site = _route_sites(prev)[1] == _route_sites(r)[0]
        try:
            prev_end = datetime.fromisoformat(prev["start"]) + timedelta(minutes=prev["minutes"])
            cur_start = datetime.fromisoformat(r["start"])
            layover_h = (cur_start - prev_end).total_seconds() / 3600.0
        except (ValueError, TypeError, KeyError):
            layover_h = -1.0
        if same_site and 0.0 <= layover_h <= CONTINUOUS_MAX_LAYOVER_HOURS:
            run_indices.append(i)
        else:
            _flush_run(run_indices)
            run_indices = [i]
    _flush_run(run_indices)

    # ── B5: Complete-history milestones & first aircraft family ──────────────
    if history_complete and history_index:
        prior_hist = [h for h in history_index if str(h.get("date") or "")[:4].isdigit() and int(str(h["date"])[:4]) < year]
        if prior_hist:
            prior_km = sum(int(h.get("km") or 0) for h in prior_hist)
            prior_flights = len(prior_hist)
            prior_families = {_model_family(h.get("model")) for h in prior_hist} - {None}

            acc_km = prior_km
            acc_n = prior_flights
            seen_fams = set(prior_families)
            hit_milestone = False
            hit_family = False
            for i, r in enumerate(rows):
                prev_km, prev_n = acc_km, acc_n
                acc_km += r["km"]
                acc_n += 1
                if not hit_milestone:
                    for step in HISTORY_KM_MILESTONES:
                        if prev_km < step <= acc_km:
                            score, bd = _score_dict(rarity=26, time_relation=20, year_endpoints=10 if i == n - 1 else 0, link_strength=15, map_readability=5)
                            candidates.append(
                                _make_candidate(
                                    f"B:history_milestone:{i + 1}:km:{step}",
                                    "history_milestone",
                                    "B",
                                    "story",
                                    i,
                                    rows,
                                    f"历史累计突破 {step:,} 公里",
                                    f"含 {year} 年前完整记录",
                                    trigger_phase="ratio",
                                    ratio=(step - prev_km) / max(1, r["km"]),
                                    evidence={"metric": "history_km", "threshold": step, "prior_km": prior_km},
                                    score=score,
                                    score_breakdown=bd,
                                    suggested_frames=SHORT_STORY_DEFAULT_FRAMES,
                                    display_mode="short_badge",
                                    cross_year=True,
                                )
                            )
                            hit_milestone = True
                            break
                if not hit_milestone:
                    for step in HISTORY_FLIGHT_MILESTONES:
                        if prev_n < step <= acc_n:
                            score, bd = _score_dict(rarity=24, time_relation=18, year_endpoints=10 if i == n - 1 else 0, link_strength=15, map_readability=5)
                            candidates.append(
                                _make_candidate(
                                    f"B:history_milestone:{i + 1}:flights:{step}",
                                    "history_milestone",
                                    "B",
                                    "story",
                                    i,
                                    rows,
                                    f"历史第 {step} 次飞行",
                                    f"含 {year} 年前完整记录",
                                    trigger_phase="in_flight",
                                    evidence={"metric": "history_flights", "threshold": step, "prior_flights": prior_flights},
                                    score=score,
                                    score_breakdown=bd,
                                    suggested_frames=SHORT_STORY_DEFAULT_FRAMES,
                                    display_mode="short_badge",
                                    cross_year=True,
                                )
                            )
                            hit_milestone = True
                            break
                if not hit_family:
                    fam = _model_family(r.get("model"))
                    if fam and fam not in seen_fams:
                        seen_fams.add(fam)
                        score, bd = _score_dict(rarity=28, time_relation=15, year_endpoints=0, link_strength=15, map_readability=5)
                        candidates.append(
                            _make_candidate(
                                f"B:first_aircraft_family:{i + 1}:{fam}",
                                "first_aircraft_family",
                                "B",
                                "story",
                                i,
                                rows,
                                f"首次搭乘 {fam} 家族",
                                r.get("name") or r.get("model") or "",
                                trigger_phase="in_flight",
                                evidence={"family": fam, "model": r.get("model")},
                                score=score,
                                score_breakdown=bd,
                                suggested_frames=SHORT_STORY_DEFAULT_FRAMES,
                                display_mode="short_badge",
                                cross_year=True,
                            )
                        )
                        hit_family = True
    return candidates, skipped


def _collect_core_and_egg_events(rows, birth, optional_cues, *, enable_extra_events=True, enable_stories=True):
    """Collect original events, deduplicated daily birthday, and optional short eggs."""
    items = []
    optional_cues = optional_cues or {}

    # Track unique longest / shortest distance
    longest_idx = shortest_idx = None
    if enable_extra_events and len(rows) >= 2 and all(r["km"] > 0 for r in rows):
        kms = [r["km"] for r in rows]
        hi, lo = max(kms), min(kms)
        if hi > lo:
            hi_hits = [idx for idx, v in enumerate(kms) if v == hi]
            lo_hits = [idx for idx, v in enumerate(kms) if v == lo]
            if len(hi_hits) == 1:
                longest_idx = hi_hits[0]
            if len(lo_hits) == 1:
                shortest_idx = lo_hits[0]

    birthday_dates_used = set()
    km_acc = min_acc = 0

    for i, r in enumerate(rows):
        if i == 0:
            items.append(
                _make_candidate(
                    "core:annual_first:1",
                    "annual_first",
                    "core",
                    "core",
                    i,
                    rows,
                    "年度首飞",
                    suggested_frames=SHORT_STORY_DEFAULT_FRAMES,
                    display_mode="badge",
                )
            )
        if (i + 1) % 10 == 0:
            items.append(
                _make_candidate(
                    f"core:every_10:{i + 1}",
                    "every_10",
                    "core",
                    "core",
                    i,
                    rows,
                    f"第 {i + 1} 次飞行",
                    suggested_frames=SHORT_STORY_DEFAULT_FRAMES,
                    display_mode="badge",
                )
            )
        if birth and r["date"][5:] == birth and r["date"] not in birthday_dates_used:
            birthday_dates_used.add(r["date"])
            items.append(
                _make_candidate(
                    f"core:birthday:{i + 1}",
                    "birthday",
                    "core",
                    "core",
                    i,
                    rows,
                    "生日快乐🎂",
                    suggested_frames=SHORT_STORY_DEFAULT_FRAMES,
                    display_mode="badge",
                )
            )
        # Structured specials produced by airport_cues / special_events
        structured = r.get("special_items")
        if structured is None:
            structured = [{"kind": "delay" if ("延误" in s or "晚到" in s) else "farewell", "title": s} for s in r.get("special", [])]
        for k_idx, sp in enumerate(structured):
            items.append(
                _make_candidate(
                    f"core:{sp['kind']}:{i + 1}:{k_idx}",
                    sp["kind"],
                    "core",
                    "core",
                    i,
                    rows,
                    sp["title"],
                    suggested_frames=SHORT_STORY_DEFAULT_FRAMES,
                    display_mode="badge",
                )
            )
        # Fixed-ratio cumulative milestones (immovable windows)
        for prev, delta, step, mkind in (
            (min_acc, r["minutes"], 6000, "milestone_hours"),
            (km_acc, r["km"], 100000, "milestone_km"),
        ):
            for value in range((prev // step + 1) * step, prev + delta + 1, step):
                title = f"累计飞行 {value // 60} 小时" if mkind == "milestone_hours" else f"飞越 {value:,} 公里"
                items.append(
                    _make_candidate(
                        f"fixed:{mkind}:{i + 1}:{value}",
                        mkind,
                        "core",
                        "fixed_ratio",
                        i,
                        rows,
                        title,
                        trigger_phase="ratio",
                        ratio=(value - prev) / delta,
                        suggested_frames=SHORT_STORY_DEFAULT_FRAMES,
                        display_mode="badge",
                    )
                )
        # Short extra eggs
        if enable_extra_events:
            if i == longest_idx:
                items.append(
                    _make_candidate(
                        f"egg:longest:{i + 1}",
                        "longest",
                        "egg",
                        "egg",
                        i,
                        rows,
                        f"年度最长 · {r['km']:,} km",
                        suggested_frames=SHORT_STORY_DEFAULT_FRAMES,
                        display_mode="badge",
                    )
                )
            if i == shortest_idx:
                items.append(
                    _make_candidate(
                        f"egg:shortest:{i + 1}",
                        "shortest",
                        "egg",
                        "egg",
                        i,
                        rows,
                        f"年度最短 · {r['km']:,} km",
                        suggested_frames=SHORT_STORY_DEFAULT_FRAMES,
                        display_mode="badge",
                    )
                )
            for opt_idx, (okind, otitle) in enumerate(optional_cues.get(i, [])):
                items.append(
                    _make_candidate(
                        f"egg:{okind}:{i + 1}:{opt_idx}",
                        okind,
                        "egg",
                        "egg",
                        i,
                        rows,
                        otitle,
                        suggested_frames=SHORT_STORY_DEFAULT_FRAMES,
                        display_mode="badge",
                    )
                )
        km_acc += r["km"]
        min_acc += r["minutes"]

    # Legacy aircraft reunion short egg when --no-stories is active (but --no-extra-events is off)
    if enable_extra_events and not enable_stories:
        reg_seen = Counter()
        for i, r in enumerate(rows):
            reg = r.get("registration")
            if reg:
                reg_seen[reg] += 1
                if reg_seen[reg] == 2:
                    items.append(
                        _make_candidate(
                            f"egg:reunion:{i + 1}:{reg}",
                            "reunion",
                            "egg",
                            "egg",
                            i,
                            rows,
                            f"同机重逢 · {reg}",
                            suggested_frames=SHORT_STORY_DEFAULT_FRAMES,
                            display_mode="badge",
                        )
                    )
    return items


def select_plan_events(
    rows,
    *,
    birth,
    year,
    optional_cues=None,
    history_index=None,
    history_complete=False,
    registration_coverage=None,
    enable_extra_events=True,
    enable_stories=True,
    approx_starts=None,
    fps=30,
):
    """Unified event & story selection returning frozen per-segment plan + audit structures.

    Called once before scaled timeline / target-duration binary search so the story set
    never oscillates during scaling.
    """
    registration_coverage = registration_coverage or {
        "total": len(rows),
        "available": sum(1 for r in rows if r.get("registration")),
        "missing_or_unverifiable": sum(1 for r in rows if not r.get("registration")),
        "normalization_failed": 0,
        "notice": None,
    }
    n = len(rows)
    if approx_starts is None:
        approx_starts = [84 + i * 75 for i in range(n + 1)]
    quota = story_quota(n) if (enable_extra_events and enable_stories) else 0

    core_items = _collect_core_and_egg_events(
        rows,
        birth,
        optional_cues,
        enable_extra_events=enable_extra_events,
        enable_stories=enable_stories,
    )

    story_cands = []
    story_skipped = []
    if enable_extra_events and enable_stories:
        story_cands, story_skipped = _collect_story_candidates(
            rows,
            history_index or [],
            history_complete,
            year,
            birth,
            registration_coverage,
        )

    # Filter stories by threshold, quota, 1 per kind, 1 long per segment, and 15s spacing
    qualified = []
    for c in story_cands:
        if c["score"] < STORY_SCORE_THRESHOLD:
            story_skipped.append(
                {
                    "id": c["id"],
                    "kind": c["kind"],
                    "group": c["group"],
                    "segment": c["segment"],
                    "title": c["title"],
                    "score": c["score"],
                    "score_breakdown": c["score_breakdown"],
                    "reason": "below_score_threshold",
                    "detail": f"评分 {c['score']} < 门槛 {STORY_SCORE_THRESHOLD}",
                }
            )
        else:
            qualified.append(c)

    # Deterministic tie-breaking: Group A first (when above threshold), then score -> evidence -> duration -> segment -> id
    qualified.sort(
        key=lambda c: (
            0 if c["group"] == "A" else 1,
            -c["score"],
            -c["evidence_completeness"],
            c["suggested_frames"],
            c["segment_index"],
            c["id"],
        )
    )

    selected_stories = []
    used_kinds = set()
    long_story_segs = set()
    long_story_starts = []
    quota_used = 0
    for c in qualified:
        is_long = c["display_mode"] in ("story_route_relight", "story_reunion")
        consumes_quota = c["kind"] != "new_year_takeoff"
        if c["kind"] in used_kinds:
            story_skipped.append({**c, "reason": "duplicate_kind"})
            continue
        if consumes_quota and quota_used >= quota:
            story_skipped.append({**c, "reason": "quota_exceeded"})
            continue
        if is_long and c["segment_index"] in long_story_segs:
            story_skipped.append({**c, "reason": "one_long_story_per_segment"})
            continue
        est_start = approx_starts[c["segment_index"]]
        if is_long and any(abs(est_start - s) < STORY_MIN_SPACING_FRAMES for s in long_story_starts):
            # Demote lower-scored conflicting story to a short badge if segment is free; else skip
            if c["kind"] in ("same_aircraft_roundtrip", "aircraft_reunion", "flight_reunion"):
                demoted = dict(c)
                demoted["display_mode"] = "short_badge"
                demoted["suggested_frames"] = SHORT_STORY_DEFAULT_FRAMES
                demoted["demoted_from"] = c["display_mode"]
                demoted["demote_reason"] = "story_spacing_conflict"
                selected_stories.append(demoted)
                used_kinds.add(c["kind"])
                if consumes_quota:
                    quota_used += 1
                story_skipped.append(
                    {
                        "id": c["id"],
                        "kind": c["kind"],
                        "group": c["group"],
                        "segment": c["segment"],
                        "title": c["title"],
                        "score": c["score"],
                        "reason": "demoted_for_spacing",
                        "detail": "距另一高分长故事不足 15 秒，已降级为短提示",
                    }
                )
            else:
                story_skipped.append({**c, "reason": "story_spacing_conflict"})
            continue
        selected_stories.append(c)
        used_kinds.add(c["kind"])
        if consumes_quota:
            quota_used += 1
        if is_long:
            long_story_segs.add(c["segment_index"])
            long_story_starts.append(est_start)

    # Preserve legacy short-egg fallback for 2nd sighting of a registration when no aircraft story was selected for that tail
    if enable_extra_events and enable_stories:
        story_regs_used = {
            (s.get("evidence") or {}).get("registration")
            for s in selected_stories
            if s["kind"] in ("aircraft_reunion", "same_aircraft_roundtrip")
        }
        conflict_regs = _conflicting_msns(rows, history_index)
        reg_seen_fb = Counter()
        for i, r in enumerate(rows):
            reg = r.get("registration")
            if not reg or reg in conflict_regs or reg in story_regs_used:
                continue
            reg_seen_fb[reg] += 1
            if reg_seen_fb[reg] == 2:
                core_items.append(
                    _make_candidate(
                        f"egg:reunion:{i + 1}:{reg}",
                        "reunion",
                        "egg",
                        "egg",
                        i,
                        rows,
                        f"同机重逢 · {reg}",
                        suggested_frames=SHORT_STORY_DEFAULT_FRAMES,
                        display_mode="badge",
                    )
                )

    # Merge selected stories with core & egg events
    all_items = list(core_items) + list(selected_stories)
    by_seg = defaultdict(list)
    for item in all_items:
        by_seg[item["segment_index"]].append(item)

    extra_selected = []
    extra_yielded = []
    decisions = []
    final_by_seg = {}

    for i in range(n):
        seg_items = by_seg.get(i, [])
        if not seg_items:
            final_by_seg[i] = []
            continue

        # Handle replacements (e.g., new_year_takeoff replaces annual_first)
        replaced_kinds = {c["replaces_kind"] for c in seg_items if c.get("replaces_kind")}
        active = []
        for c in seg_items:
            if c["kind"] in replaced_kinds:
                replacer = next(x for x in seg_items if x.get("replaces_kind") == c["kind"])
                decisions.append(
                    {
                        "id": c["id"],
                        "segment": i + 1,
                        "kind": c["kind"],
                        "title": c["title"],
                        "status": "replaced",
                        "replaced_by": replacer["id"],
                        "reason": "upgraded_to_story",
                    }
                )
            else:
                active.append(c)

        # Merge birthday + annual_first on same segment? Only if annual_first survived
        fixed_items = [c for c in active if c["category"] == "fixed_ratio"]
        bday_items = [c for c in active if c["kind"] == "birthday"]
        farewell_items = [c for c in active if c["kind"] in ("airport_open", "airport_close", "farewell")]
        first_items = [c for c in active if c["kind"] == "annual_first"]
        every10_items = [c for c in active if c["kind"] == "every_10"]
        other_core = [c for c in active if c["kind"] in ("aircraft_new", "aircraft_museum", "delay")]
        story_items = [c for c in active if c["category"] == "story"]
        egg_items = [c for c in active if c["category"] == "egg"]

        kept = []
        # 1. Fixed cumulative milestones are immovable
        kept.extend(fixed_items)

        # 2. Check if there are high-priority original events (excluding every_10)
        has_major_orig = bool(bday_items or farewell_items or first_items or other_core)
        has_egg_priority = any(e["kind"] in ("longest", "shortest") for e in egg_items)
        has_story = bool(story_items)

        # Combine core note (annual_first / every_10 / birthday) cleanly without duplicates
        if first_items and bday_items:
            merged = dict(first_items[0])
            merged["title"] = f"{first_items[0]['title']}  ·  生日航班🎂"
            kept.append(merged)
        elif every10_items and bday_items and not (has_story or has_egg_priority or farewell_items or other_core):
            merged = dict(every10_items[0])
            merged["title"] = f"{every10_items[0]['title']}  ·  生日航班🎂"
            kept.append(merged)
        else:
            if first_items:
                kept.append(first_items[0])
            if bday_items:
                kept.append(bday_items[0])
            if every10_items:
                if has_story or has_egg_priority or farewell_items or other_core:
                    decisions.append(
                        {
                            "id": every10_items[0]["id"],
                            "segment": i + 1,
                            "kind": "every_10",
                            "title": every10_items[0]["title"],
                            "status": "yielded",
                            "reason": "every_10_yielded_to_higher_priority",
                        }
                    )
                else:
                    kept.append(every10_items[0])

        kept.extend(farewell_items)
        kept.extend(other_core)

        # 3. Stories (at most 1 long story per segment; pre_takeoff stories coexist cleanly with fixed ratios)
        story_items.sort(key=lambda c: (-c["score"], c["priority"], c["id"]))
        for st in story_items:
            kept.append(st)

        # 4. Short eggs (longest, shortest, reunion legacy, weather temp diff, waiting record)
        egg_items.sort(key=lambda c: (c["priority"], c["id"]))
        temp_eggs = [e for e in egg_items if e["kind"] == "max_temp_diff"]
        other_eggs = [e for e in egg_items if e["kind"] != "max_temp_diff"]

        # Compatibility rule for legacy extra_events (non-story mode):
        # reunion/longest/shortest yield to original events; max_temp_diff stands independently
        if not enable_stories:
            chosen_egg = None
            if temp_eggs:
                chosen_egg = temp_eggs[0]
                for drop in temp_eggs[1:] + other_eggs:
                    extra_yielded.append(
                        {"segment": i + 1, "flight": rows[i]["f"], "kind": drop["kind"], "title": drop["title"], "reason": "one_extra_per_segment"}
                    )
            elif has_major_orig or every10_items or fixed_items:
                for drop in other_eggs:
                    extra_yielded.append(
                        {"segment": i + 1, "flight": rows[i]["f"], "kind": drop["kind"], "title": drop["title"], "reason": "yielded_to_original"}
                    )
            elif other_eggs:
                chosen_egg = other_eggs[0]
                for drop in other_eggs[1:]:
                    extra_yielded.append(
                        {"segment": i + 1, "flight": rows[i]["f"], "kind": drop["kind"], "title": drop["title"], "reason": "one_extra_per_segment"}
                    )
            if chosen_egg:
                kept.append(chosen_egg)
                extra_selected.append(
                    {"segment": i + 1, "flight": rows[i]["f"], "kind": chosen_egg["kind"], "title": chosen_egg["title"]}
                )
        else:
            # V3 unified priority order:
            # - longest/shortest beat every_10 (and stay on-screen unless a higher-priority long story occupies the same non-pre_takeoff slot)
            # - temp diff yields if the segment already has >=2 cues (keep audit['weather'] intact)
            chosen_non_temp = None
            if other_eggs:
                cand_e = other_eggs[0]
                if cand_e["kind"] == "reunion" and (has_major_orig or fixed_items):
                    extra_yielded.append(
                        {"segment": i + 1, "flight": rows[i]["f"], "kind": cand_e["kind"], "title": cand_e["title"], "reason": "yielded_to_original"}
                    )
                elif cand_e["kind"] in ("longest", "shortest") and (has_major_orig or fixed_items or any(s["display_mode"] != "story_route_relight" for s in story_items)):
                    extra_yielded.append(
                        {"segment": i + 1, "flight": rows[i]["f"], "kind": cand_e["kind"], "title": cand_e["title"], "reason": "yielded_to_original"}
                    )
                else:
                    chosen_non_temp = cand_e
                for drop in other_eggs[1:]:
                    extra_yielded.append(
                        {"segment": i + 1, "flight": rows[i]["f"], "kind": drop["kind"], "title": drop["title"], "reason": "one_extra_per_segment"}
                    )
            if chosen_non_temp:
                kept.append(chosen_non_temp)
                extra_selected.append(
                    {"segment": i + 1, "flight": rows[i]["f"], "kind": chosen_non_temp["kind"], "title": chosen_non_temp["title"]}
                )

            if temp_eggs:
                te = temp_eggs[0]
                # Keep temp diff when it has a clean staggered slot; yield if segment holds both a story and a fixed milestone, or another egg, or >=3 cues
                non_pre_count = sum(1 for c in kept if c["trigger_phase"] != "pre_takeoff")
                if (chosen_non_temp is not None) or (non_pre_count >= 3) or (story_items and fixed_items):
                    extra_yielded.append(
                        {"segment": i + 1, "flight": rows[i]["f"], "kind": te["kind"], "title": te["title"], "reason": "no_uncluttered_window"}
                    )
                    story_skipped.append(
                        {
                            "id": te["id"],
                            "kind": te["kind"],
                            "group": "egg",
                            "segment": i + 1,
                            "title": te["title"],
                            "reason": "no_uncluttered_window",
                            "detail": "本段已有高优回忆与里程碑，温差保留于核验文件避免拥挤",
                        }
                    )
                else:
                    kept.append(te)
                    extra_selected.append(
                        {"segment": i + 1, "flight": rows[i]["f"], "kind": te["kind"], "title": te["title"]}
                    )
                for drop in temp_eggs[1:]:
                    extra_yielded.append(
                        {"segment": i + 1, "flight": rows[i]["f"], "kind": drop["kind"], "title": drop["title"], "reason": "one_extra_per_segment"}
                    )

        # Sort segment items: pre_takeoff first, then priority order, then ratio
        kept.sort(key=lambda c: (0 if c["trigger_phase"] == "pre_takeoff" else 1, c["priority"], c["id"]))
        final_by_seg[i] = kept

        # Populate legacy row["extra_special"] for audit compatibility
        rows[i]["extra_special"] = [c["title"] for c in kept if c["category"] == "egg"]

    # Sync selected_stories list with what actually survived
    surviving_story_ids = {c["id"] for cs in final_by_seg.values() for c in cs if c["category"] == "story"}
    final_stories = [s for s in selected_stories if s["id"] in surviving_story_ids]

    return {
        "by_segment": final_by_seg,
        "extra_events": {"selected": extra_selected, "yielded": extra_yielded},
        "stories": {
            "enabled": bool(enable_extra_events and enable_stories),
            "quota": quota,
            "score_threshold": STORY_SCORE_THRESHOLD,
            "min_spacing_frames": STORY_MIN_SPACING_FRAMES,
            "selected": final_stories,
            "skipped": story_skipped,
            "decisions": decisions,
            "density_notes": [],
        },
    }


def postcheck_schedule(events_by_seg, starts, stories_audit, *, fps=30):
    """Attach final frame ranges to stories and audit 15s spacing & 10s cue density.

    Returns (drop_story_id_or_None) so caller can re-solve once per conflict if needed.
    """
    all_cues = []
    for seg_idx, cues in events_by_seg.items():
        seg_start = starts[seg_idx]
        for cue in cues:
            abs_s = seg_start + cue["trigger"]
            abs_e = seg_start + cue["end"]
            all_cues.append((abs_s, abs_e, seg_idx, cue))
    all_cues.sort(key=lambda x: (x[0], x[2]))

    # Annotate final frame ranges on stories_audit["selected"]
    cue_by_id = {c["id"]: (s, e) for s, e, _, c in all_cues if c.get("id")}
    for st in stories_audit["selected"]:
        fr = cue_by_id.get(st["id"])
        if fr:
            st["frame_range"] = [fr[0], fr[1]]
            st["second_range"] = [round(fr[0] / fps, 3), round(fr[1] / fps, 3)]

    # Check 15s spacing among long stories using final frame numbers
    long_cues = [
        (s, e, seg_idx, c)
        for s, e, seg_idx, c in all_cues
        if c.get("category") == "story" and c.get("display_mode") in ("story_route_relight", "story_reunion")
    ]
    for a, b in zip(long_cues, long_cues[1:]):
        if b[0] - a[0] < STORY_MIN_SPACING_FRAMES:
            # Drop the lower-scoring one
            loser = b[3] if b[3].get("score", 0) <= a[3].get("score", 0) else a[3]
            return loser.get("id"), "story_spacing_conflict_final"

    # Audit 10-second sliding window cue density
    notes = []
    for idx_a, (sa, ea, sega, ca) in enumerate(all_cues):
        in_win = [item for item in all_cues[idx_a:] if item[0] < sa + DENSITY_WINDOW_FRAMES]
        if len(in_win) > DENSITY_MAX_CUES:
            notes.append(
                {
                    "start_frame": sa,
                    "second": round(sa / fps, 2),
                    "count": len(in_win),
                    "segments": sorted({x[2] + 1 for x in in_win}),
                    "titles": [x[3]["title"] for x in in_win],
                }
            )
    stories_audit["density_notes"] = notes
    return None, None
