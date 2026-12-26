"""Opt-in global historical airport temperature lookup with offline provenance cache.

Priority:
1. Iowa Environmental Mesonet (IEM) ASOS/METAR observations (actual airport reports, no API key).
2. Open-Meteo Historical Weather API (ERA5 reanalysis) / recent forecast fallback (CC BY 4.0, free non-commercial tier).
"""
import csv
import datetime as dt
import io
import json
import math
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

IEM_ENDPOINT = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"
OPEN_METEO_ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"
OPEN_METEO_FORECAST = "https://api.open-meteo.com/v1/forecast"
OPEN_METEO_CREDIT = "Weather data by Open-Meteo.com (CC BY 4.0, non-commercial free tier)"
UA = "FlightAtlas/0.1 (personal flight recap weather lookup)"


def _cache_key(site, utc_dt):
    return f"{site}@{utc_dt.astimezone(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M')}Z"


def _parse_iso_utc(text):
    value = dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(dt.timezone.utc)


def _save_cache(cache_path, records):
    if not cache_path:
        return
    cache = Path(cache_path)
    cache.parent.mkdir(parents=True, exist_ok=True)
    temp = cache.with_suffix(cache.suffix + ".tmp")
    temp.write_text(
        json.dumps({"version": 1, "records": records}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temp.replace(cache)


def validate_entry(record):
    """Validate one cached weather record; return True if usable observation/analysis, False if unavailable."""
    if not isinstance(record, dict):
        raise ValueError("历史气温缓存记录必须为 JSON 对象")
    if not record.get("queried_on"):
        raise ValueError("历史气温缓存记录缺少 queried_on")
    if record.get("basis") == "unavailable" and record.get("temp_c") is None:
        return False
    temp = record.get("temp_c")
    if isinstance(temp, bool) or not isinstance(temp, (int, float)) or not math.isfinite(temp):
        raise ValueError("历史气温 temp_c 无效")
    if not (-90.0 <= float(temp) <= 65.0):
        raise ValueError("历史气温 temp_c 超出合理范围 (-90..65)")
    if not record.get("basis") or not record.get("source") or not record.get("observed_utc"):
        raise ValueError("历史气温缓存记录缺少 basis / source / observed_utc")
    return True


def _cluster_times(items, max_gap_days):
    """Group (key, utc_dt, meta) entries sorted by time when adjacent items are within max_gap_days."""
    if not items:
        return []
    ordered = sorted(items, key=lambda x: x[1])
    clusters = [[ordered[0]]]
    for item in ordered[1:]:
        if (item[1] - clusters[-1][-1][1]).total_seconds() <= max_gap_days * 86400:
            clusters[-1].append(item)
        else:
            clusters.append([item])
    return clusters


def parse_iem_csv(raw_text):
    """Parse IEM ASOS/METAR CSV rows into [(utc_dt, temp_c, metar, station)]."""
    obs = []
    reader = csv.DictReader(io.StringIO(raw_text))
    for row in reader:
        valid = (row.get("valid") or "").strip()
        tmp = (row.get("tmpc") or "").strip()
        if not valid or not tmp or tmp.upper() == "M":
            continue
        try:
            ts = dt.datetime.strptime(valid[:16], "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc)
            temp_c = float(tmp)
        except ValueError:
            continue
        if not (-90.0 <= temp_c <= 65.0):
            continue
        obs.append((ts, round(temp_c, 1), (row.get("metar") or "").strip(), (row.get("station") or "").strip()))
    return obs


def fetch_iem_metar(icao, targets, timeout=20, max_delta_minutes=90):
    """Fetch nearest IEM METAR temperatures for one ICAO station across target UTC datetimes.

    Returns dict[cache_key, record] for matched targets only. Network failures degrade gracefully.
    """
    if not re.fullmatch(r"[A-Z]{4}", str(icao or "")):
        return {}
    today = dt.date.today().isoformat()
    matched = {}
    for cluster in _cluster_times(targets, max_gap_days=14):
        start_dt = cluster[0][1] - dt.timedelta(hours=3)
        end_dt = cluster[-1][1] + dt.timedelta(hours=3)
        params = [
            ("station", icao),
            ("data", "tmpc"),
            ("data", "metar"),
            ("year1", str(start_dt.year)),
            ("month1", str(start_dt.month)),
            ("day1", str(start_dt.day)),
            ("hour1", str(start_dt.hour)),
            ("year2", str(end_dt.year)),
            ("month2", str(end_dt.month)),
            ("day2", str(end_dt.day)),
            ("hour2", str(end_dt.hour)),
            ("tz", "UTC"),
            ("format", "onlycomma"),
            ("missing", "empty"),
            ("trace", "empty"),
            ("direct", "no"),
        ]
        url = IEM_ENDPOINT + "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read(8 * 1024 * 1024).decode("utf-8", errors="replace")
            observations = parse_iem_csv(raw)
        except Exception:
            observations = []
        if observations:
            for key, target_dt in [(c[0], c[1]) for c in cluster]:
                best = min(observations, key=lambda o: abs((o[0] - target_dt).total_seconds()))
                delta_min = abs((best[0] - target_dt).total_seconds()) / 60.0
                if delta_min <= max_delta_minutes:
                    matched[key] = {
                        "temp_c": best[1],
                        "basis": "IEM METAR observation",
                        "source": IEM_ENDPOINT,
                        "station": best[3] or icao,
                        "observed_utc": best[0].isoformat(),
                        "delta_minutes": round(delta_min, 1),
                        "metar": best[2] or None,
                        "queried_on": today,
                    }
        time.sleep(0.15)
    return matched


def interpolate_hourly_temp(hourly_times, hourly_temps, target_dt):
    """Linearly interpolate temperature_2m at target_dt from UTC hourly arrays."""
    if not hourly_times or not hourly_temps:
        return None
    points = []
    for t_str, val in zip(hourly_times, hourly_temps):
        if val is None or isinstance(val, bool):
            continue
        try:
            ts = _parse_iso_utc(t_str)
            fv = float(val)
        except (ValueError, TypeError):
            continue
        if math.isfinite(fv) and -90.0 <= fv <= 65.0:
            points.append((ts, fv))
    if not points:
        return None
    before = [p for p in points if p[0] <= target_dt]
    after = [p for p in points if p[0] >= target_dt]
    if before and after:
        t0, v0 = before[-1]
        t1, v1 = after[0]
        if t0 == t1:
            return round(v0, 1), t0.isoformat()
        span = (t1 - t0).total_seconds()
        if span <= 7200:
            frac = (target_dt - t0).total_seconds() / span
            return round(v0 + (v1 - v0) * frac, 1), target_dt.isoformat()
    nearest = min(points, key=lambda p: abs((p[0] - target_dt).total_seconds()))
    if abs((nearest[0] - target_dt).total_seconds()) <= 3600:
        return round(nearest[1], 1), nearest[0].isoformat()
    return None


def _query_open_meteo_endpoint(endpoint, lat, lon, start_date, end_date, timeout=20):
    params = urllib.parse.urlencode(
        {
            "latitude": f"{lat:.4f}",
            "longitude": f"{lon:.4f}",
            "start_date": start_date,
            "end_date": end_date,
            "hourly": "temperature_2m",
            "timezone": "UTC",
        }
    )
    url = f"{endpoint}?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read(4 * 1024 * 1024).decode("utf-8"))
    hourly = payload.get("hourly") or {}
    return hourly.get("time") or [], hourly.get("temperature_2m") or []


def fetch_open_meteo(lat, lon, targets, timeout=20):
    """Fetch Open-Meteo ERA5 reanalysis (with recent forecast fallback) for target UTC datetimes."""
    today = dt.date.today().isoformat()
    matched = {}
    for cluster in _cluster_times(targets, max_gap_days=30):
        start_d = (cluster[0][1] - dt.timedelta(hours=2)).date().isoformat()
        end_d = (cluster[-1][1] + dt.timedelta(hours=2)).date().isoformat()
        try:
            times, temps = _query_open_meteo_endpoint(OPEN_METEO_ARCHIVE, lat, lon, start_d, end_d, timeout)
        except Exception:
            times, temps = [], []
        missing_in_cluster = []
        for key, target_dt in [(c[0], c[1]) for c in cluster]:
            hit = interpolate_hourly_temp(times, temps, target_dt)
            if hit is not None:
                temp_c, obs_iso = hit
                matched[key] = {
                    "temp_c": temp_c,
                    "basis": "Open-Meteo ERA5 reanalysis",
                    "source": OPEN_METEO_ARCHIVE,
                    "credit": OPEN_METEO_CREDIT,
                    "lat": round(lat, 4),
                    "lon": round(lon, 4),
                    "observed_utc": obs_iso,
                    "queried_on": today,
                }
            else:
                missing_in_cluster.append((key, target_dt))
        if missing_in_cluster:
            fb_start = (missing_in_cluster[0][1] - dt.timedelta(hours=2)).date().isoformat()
            fb_end = (missing_in_cluster[-1][1] + dt.timedelta(hours=2)).date().isoformat()
            try:
                fb_times, fb_temps = _query_open_meteo_endpoint(
                    OPEN_METEO_FORECAST, lat, lon, fb_start, fb_end, timeout
                )
            except Exception:
                fb_times, fb_temps = [], []
            for key, target_dt in missing_in_cluster:
                hit = interpolate_hourly_temp(fb_times, fb_temps, target_dt)
                if hit is not None:
                    temp_c, obs_iso = hit
                    matched[key] = {
                        "temp_c": temp_c,
                        "basis": "Open-Meteo recent hourly analysis",
                        "source": OPEN_METEO_FORECAST,
                        "credit": OPEN_METEO_CREDIT,
                        "lat": round(lat, 4),
                        "lon": round(lon, 4),
                        "observed_utc": obs_iso,
                        "queried_on": today,
                    }
        time.sleep(0.15)
    return matched


def _format_temp_c(val):
    return f"{val:.1f}".removesuffix(".0")


def apply_weather(rows, ap, loc, cache_path=None, online=False):
    """Attach segment temperatures and return (weather_audit, weather_cues, warnings)."""
    if not cache_path and not online:
        return None, {}, []
    cache = Path(cache_path) if cache_path else None
    records = {}
    if cache and cache.exists():
        loaded = json.loads(cache.read_text(encoding="utf-8-sig"))
        records = loaded.get("records", {}) if isinstance(loaded, dict) else {}
        if not isinstance(records, dict):
            raise ValueError("历史气温缓存 records 必须为对象")

    # Collect required endpoints (departure & arrival UTC for each segment)
    endpoints = []
    missing_by_icao = {}
    missing_items = {}
    for i, r in enumerate(rows):
        sites = r.get("sites") or [r["a"], r["b"]]
        dep_dt = _parse_iso_utc(r["start"])
        arr_dt = _parse_iso_utc(r["arrival_local"])
        for side_idx, (code, site, utc_dt) in enumerate(((r["a"], sites[0], dep_dt), (r["b"], sites[1], arr_dt))):
            key = _cache_key(site, utc_dt)
            endpoints.append((i, side_idx, key, code, site, utc_dt))
            if key not in records and key not in missing_items:
                icao = (ap.get(code) or {}).get("icao") or ""
                latlon = loc.get(site) or [ap[code]["lon"], ap[code]["lat"]]
                missing_items[key] = (key, utc_dt, icao, float(latlon[1]), float(latlon[0]))
                if re.fullmatch(r"[A-Z]{4}", str(icao)):
                    missing_by_icao.setdefault(icao, []).append((key, utc_dt))

    if online and missing_items:
        # 1. IEM METAR observations first (actual airport reports)
        for icao in sorted(missing_by_icao):
            hits = fetch_iem_metar(icao, missing_by_icao[icao])
            if hits:
                records.update(hits)
                _save_cache(cache, records)

        # 2. Open-Meteo reanalysis fallback for anything still missing
        still_missing_by_coord = {}
        for key, item in missing_items.items():
            if key not in records:
                _, utc_dt, _, lat, lon = item
                coord = (round(lat, 4), round(lon, 4))
                still_missing_by_coord.setdefault(coord, []).append((key, utc_dt))
        for (lat, lon) in sorted(still_missing_by_coord):
            hits = fetch_open_meteo(lat, lon, still_missing_by_coord[(lat, lon)])
            if hits:
                records.update(hits)
                _save_cache(cache, records)

        # 3. Record negative cache entries for unresolved endpoints so repeated runs stay deterministic
        today = dt.date.today().isoformat()
        added_neg = False
        for key in missing_items:
            if key not in records:
                records[key] = {"temp_c": None, "basis": "unavailable", "queried_on": today}
                added_neg = True
        if added_neg:
            _save_cache(cache, records)

    # Evaluate coverage and per-segment temperature differences
    warnings = []
    metar_count = reanalysis_count = missing_count = 0
    used_sources = set()
    seg_results = {}
    ep_seen = {}
    for i, side_idx, key, code, site, utc_dt in endpoints:
        rec = records.get(key)
        usable = False
        if rec is not None:
            usable = validate_entry(rec)
        if key not in ep_seen:
            ep_seen[key] = usable
            if not usable:
                missing_count += 1
            elif rec["basis"].startswith("IEM METAR"):
                metar_count += 1
                used_sources.add(IEM_ENDPOINT)
            else:
                reanalysis_count += 1
                used_sources.add(rec["source"])
        if usable:
            seg_results.setdefault(i, {})[side_idx] = rec

    measured_diffs = []
    for i, r in enumerate(rows):
        pair = seg_results.get(i, {})
        if 0 in pair and 1 in pair:
            dep_r, arr_r = pair[0], pair[1]
            diff = round(abs(float(arr_r["temp_c"]) - float(dep_r["temp_c"])), 1)
            r["weather"] = {
                "dep_temp_c": dep_r["temp_c"],
                "arr_temp_c": arr_r["temp_c"],
                "temp_diff_c": diff,
                "dep_basis": dep_r["basis"],
                "arr_basis": arr_r["basis"],
            }
            measured_diffs.append((i, diff, dep_r, arr_r))

    if missing_count and not online:
        warnings.append(
            {
                "row": None,
                "reason": f"历史气温缓存缺少 {missing_count} 个机场时刻（覆盖 {len(measured_diffs)}/{len(rows)} 段），可使用 --online-weather 联网补全。",
            }
        )
    elif missing_count:
        warnings.append(
            {
                "row": None,
                "reason": f"有 {missing_count} 个机场时刻未获取到有效历史气温（覆盖 {len(measured_diffs)}/{len(rows)} 段）。",
            }
        )

    cues = {}
    max_info = None
    if len(measured_diffs) >= 2:
        diffs = [x[1] for x in measured_diffs]
        hi, lo = max(diffs), min(diffs)
        hi_hits = [x for x in measured_diffs if x[1] == hi]
        if hi >= 10.0 and hi > lo and len(hi_hits) == 1:
            idx, diff, dep_r, arr_r = hi_hits[0]
            r = rows[idx]
            display = f"最大温差 {_format_temp_c(diff)}℃"
            max_info = {
                "segment": idx + 1,
                "date": r["date"],
                "flight": r["f"],
                "departure": r["a"],
                "arrival": r["b"],
                "dep_temp_c": dep_r["temp_c"],
                "arr_temp_c": arr_r["temp_c"],
                "temp_diff_c": diff,
                "dep_basis": dep_r["basis"],
                "arr_basis": arr_r["basis"],
                "display": display,
            }
            cues[idx] = [("max_temp_diff", display)]

    attribution = []
    if any(s == IEM_ENDPOINT for s in used_sources):
        attribution.append("Iowa Environmental Mesonet (IEM) ASOS/METAR observations")
    if any(s in (OPEN_METEO_ARCHIVE, OPEN_METEO_FORECAST) for s in used_sources):
        attribution.append(OPEN_METEO_CREDIT)

    audit = {
        "mode": "online" if online else "cache-only",
        "scope": "global",
        "measured_segments": len(measured_diffs),
        "total_segments": len(rows),
        "metar_endpoints": metar_count,
        "reanalysis_endpoints": reanalysis_count,
        "missing_endpoints": missing_count,
        "max_temp_diff": max_info,
        "attribution": attribution,
    }
    return audit, cues, warnings
