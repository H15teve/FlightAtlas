"""Build the flight replay independently of any graphics or encoder."""
from pathlib import Path
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from math import pi, acos, asin, atan2, cos, degrees, isfinite, log2, radians, sin
from zoneinfo import ZoneInfo
import json, re
from alliances import alliance_stats
from carriers import apply_carriers, flight_number
from data import departure_timing, adapt, catalog, elapsed, resolve_airport
from history import comparable, present
from mileage import CITIES, apply_mileage
from models import CODE_FAMILY, SHORT
from reader import read_flights
from report_assets import apply_aircraft_details
from video_stories import postcheck_schedule, select_plan_events
from weather import apply_weather

FPS = 30
# Keep the reel legible even when the user requests a compact cut.
INTRO_SECONDS = 7.2
INTRO_FRAMES = round(INTRO_SECONDS * FPS)


def intro_timeline():
    return {"start": 0, "end": INTRO_FRAMES, "title_end": round(5.64 * FPS),
            "cam_blend_start": round(3.65 * FPS), "light_start": round(4.48 * FPS)}

LAND = 16
AUTO_FOLLOW_KM = 800
FULL_FOLLOW_KM = 3000
CRUISE_RADIUS, TERMINAL_RADIUS = 640, 1180
PACE_SCALES = {"compact": 0.55, "normal": 1.0, "relaxed": 1.25}
FULL = {"中国国航": "中国国际航空", "南方航空": "中国南方航空", "东方航空": "中国东方航空", "越捷航空": "越南越捷航空", "全日空航空": "全日本空输"}
SIZES = {"720p": (1280, 720), "1080p": (1920, 1080), "4k": (3840, 2160)}


def video_size(args, preset=None):
    size = SIZES[preset or args.resolution]
    return size[::-1] if getattr(args, "orientation", "landscape") == "portrait" else size




EQUATOR_KM = 40075
BEIJING_SHANGHAI_KM = 1318


def distance_comparison(km):
    globe = km >= EQUATOR_KM
    unit = EQUATOR_KM if globe else BEIJING_SHANGHAI_KM
    value = km / unit
    number = f"{value:.1f}".removesuffix(".0") if value >= 0.1 else f"{value:.1g}"
    text = f"相当于绕地球 {number} 圈" if globe else f"相当于乘坐京沪高铁全程 {number} 次"
    return dict(unit_km=unit, text=text)


def birthday(value):
    if not re.fullmatch(r"(?:\d{4}-)?\d{2}-\d{2}", value):
        raise ValueError("生日格式为 MM-DD 或 YYYY-MM-DD")
    date.fromisoformat("2000-" + value if len(value) == 5 else value)
    return value


def ease(t):
    t = min(1, max(0, t))
    return t * t * (3 - 2 * t)


def _unit_vec(lon, lat):
    a, b = radians(lon), radians(lat)
    return (cos(a) * cos(b), sin(a) * cos(b), sin(b))


def recap_rotation_info(loc):
    """Return (should_rotate, focus_lon, min_dot) for the overview globe camera."""
    pts = [_unit_vec(*v) for v in loc.values()]
    if not pts:
        return False, 0.0, 1.0
    cx = sum(p[0] for p in pts) / len(pts)
    cy = sum(p[1] for p in pts) / len(pts)
    focus_lon = degrees(atan2(cy, cx)) if (cx * cx + cy * cy) > 1e-12 else 0.0
    front = _unit_vec(focus_lon, 25.0)
    min_dot = min(p[0] * front[0] + p[1] * front[1] + p[2] * front[2] for p in pts)
    return (min_dot < 0.20), focus_lon, min_dot


def recap_gentle_spin(loc, focus_lon):
    """Pick a slow westward rotation arc verified degree-by-degree to keep all airports visible."""
    pts = [_unit_vec(*v) for v in loc.values()]
    if not pts:
        return focus_lon, 24.0, 1.0, True

    def min_dot_at(lon):
        front = _unit_vec(lon, 25.0)
        return min(p[0] * front[0] + p[1] * front[1] + p[2] * front[2] for p in pts)

    for deg in (30.0, 24.0, 18.0, 12.0, 6.0):
        best = None
        for off in range(0, int(deg) + 1):
            s_lon = focus_lon + off
            e_lon = s_lon - deg
            # Verify every 1-degree sample along the entire arc (plus endpoints)
            steps = int(deg)
            arc_min = min(min_dot_at(s_lon - k) for k in range(steps + 1))
            if arc_min >= 0.20:
                score = (arc_min, -abs((s_lon - deg * 0.5) - focus_lon))
                if best is None or score > best[0]:
                    best = (score, s_lon, deg, arc_min)
        if best is not None:
            return best[1], best[2], best[3], True
    # No safe gentle arc keeps all regional airports visible -> hold static
    return focus_lon, 0.0, min_dot_at(focus_lon), False


def spin_ease(u, ramp=0.18):
    """C1-smooth trapezoid easing: soft accel (ramp), steady cruise, soft decel (ramp).

    Peak slope is 1 / (1 - ramp) ~= 1.22x for ramp=0.18 (vs 1.50x for cubic smoothstep).
    """
    u = min(1.0, max(0.0, float(u)))
    ramp = min(0.45, max(0.05, float(ramp)))
    scale = 1.0 / (1.0 - ramp)
    if u < ramp:
        t = u / ramp
        # Integral of smoothstep(t) is t^3 - 0.5*t^4
        return scale * ramp * (t * t * t - 0.5 * t * t * t * t)
    if u > 1.0 - ramp:
        t = (1.0 - u) / ramp
        return 1.0 - scale * ramp * (t * t * t - 0.5 * t * t * t * t)
    return scale * (u - 0.5 * ramp)


def _surface_brightness(front_vec, sun_vec):
    """Pure-stdlib visible hemisphere illumination estimate matching video_globe.cpp."""
    mu = max(-1.0, min(1.0, front_vec[0] * sun_vec[0] + front_vec[1] * sun_vec[1] + front_vec[2] * sun_vec[2]))
    direct = 0.5 * (mu + (mu * mu + 0.0025) ** 0.5)
    t = min(1.0, max(0.0, (mu + 0.24) / 0.52))
    sky = t * t * (3.0 - 2.0 * t)
    return 0.79 * (direct ** 0.5) + 0.39 * sky


def analyze_lighting_transition(t_a, t_b, front_a, front_b, samples=32):
    """Analyze visible-hemisphere brightness change along a westward solar sweep.

    Returns dict with solar_west_deg, brightness_span, brightness_tv, and a strictly
    monotone 33-point lighting_u_table mapping linear t_raw -> solar sweep u in [0, 1].
    """
    lon_a, dec_a = _solar_lon_lat_simple(t_a)
    lon_b, dec_b = _solar_lon_lat_simple(t_b)
    west_deg = (lon_a - lon_b) % 360.0
    elapsed_h = (t_b - t_a).total_seconds() / 3600.0
    if west_deg > 360.0 - 1e-6 or west_deg < 1e-6:
        west_deg = 360.0 if elapsed_h >= 12.0 else 0.0

    # Sample visible-hemisphere brightness along the transition
    b_vals = []
    for k in range(samples + 1):
        u = k / samples
        slon = lon_a - west_deg * u
        sdec = max(-89.9, min(89.9, dec_a + (dec_b - dec_a) * u))
        sv = _unit_vec(slon, sdec)
        uc = ease(u)
        fx = front_a[0] + (front_b[0] - front_a[0]) * uc
        fy = front_a[1] + (front_b[1] - front_a[1]) * uc
        fz = front_a[2] + (front_b[2] - front_a[2]) * uc
        fn = (fx * fx + fy * fy + fz * fz) ** 0.5
        cf = (fx / fn, fy / fn, fz / fn) if fn > 1e-9 else front_a
        b_vals.append(_surface_brightness(cf, sv))

    b_span = max(b_vals) - min(b_vals)
    diffs = [abs(b_vals[k + 1] - b_vals[k]) for k in range(samples)]
    b_tv = sum(diffs)

    # Equalize perceived brightness rate: slow down where terminator sweeps visible globe
    if b_tv < 0.08 or west_deg < 1e-3:
        u_table = [round(k / samples, 5) for k in range(samples + 1)]
    else:
        raw_w = [0.30 + 2.2 * d * samples for d in diffs]
        w = list(raw_w)
        for _ in range(2):
            nxt = [w[0]]
            for k in range(1, samples - 1):
                nxt.append((w[k - 1] + 2.0 * w[k] + w[k + 1]) / 4.0)
            nxt.append(w[-1])
            w = nxt
        total_w = sum(w)
        cum_t = [0.0]
        for wi in w:
            cum_t.append(cum_t[-1] + wi / total_w)
        cum_t[-1] = 1.0
        u_raw = []
        for k in range(samples + 1):
            if k == 0:
                u_val = 0.0
            elif k == samples:
                u_val = 1.0
            else:
                t_target = k / samples
                j = 0
                while j < samples - 1 and cum_t[j + 1] < t_target:
                    j += 1
                span_c = max(1e-9, cum_t[j + 1] - cum_t[j])
                frac = min(1.0, max(0.0, (t_target - cum_t[j]) / span_c))
                u_val = (j + frac) / samples
            u_raw.append(u_val)

        # Enforce single-step solar sweep rate cap (water-filling) to prevent abrupt terminator jumps
        min_du = 0.35 / samples
        max_du = 2.0 / samples
        du = [max(min_du, u_raw[k + 1] - u_raw[k]) for k in range(samples)]
        total_du = sum(du)
        du = [d / total_du for d in du]
        for _ in range(16):
            excess = 0.0
            free_sum = 0.0
            for k in range(samples):
                if du[k] > max_du:
                    excess += du[k] - max_du
                    du[k] = max_du
                else:
                    free_sum += du[k]
            if excess <= 1e-9 or free_sum <= 1e-9:
                break
            factor = excess / free_sum
            for k in range(samples):
                if du[k] < max_du:
                    du[k] = min(max_du, du[k] * (1.0 + factor))
            total_du = sum(du)
            du = [d / total_du for d in du]
            if max(du) <= max_du + 1e-6:
                break
        # Light interior smoothing pass to keep solar velocity continuous
        sm_du = list(du)
        for k in range(1, samples - 1):
            sm_du[k] = 0.25 * du[k - 1] + 0.50 * du[k] + 0.25 * du[k + 1]
        total_du = sum(sm_du)
        sm_du = [d / total_du for d in sm_du]

        # Enforce bounds after smoothing and rounding, reserving enough
        # progress for the remaining steps to end at exactly one.
        units = 100000
        low = (35000 + samples - 1) // samples
        high = 2 * units // samples
        u_table = [0.0]
        acc = 0.0
        prev = 0
        for k, delta in enumerate(sm_du):
            acc += delta
            remaining = samples - k - 1
            lower = max(prev + low, units - remaining * high)
            upper = min(prev + high, units - remaining * low)
            prev = min(upper, max(lower, round(acc * units)))
            u_table.append(prev / units)

    return {
        "solar_west_deg": round(west_deg, 2),
        "brightness_span": round(b_span, 3),
        "brightness_tv": round(b_tv, 3),
        "lighting_u_table": u_table,
    }


def lighting_transition_seconds(brightness_span, brightness_tv, west_deg):
    """Minimum transition duration (normal pace) for visible day/night switches.

    Returns 0.0 when lighting change is small (same day / same night) so no extra time is added.
    """
    if brightness_span < 0.28 and brightness_tv < 0.30:
        return 0.0
    if brightness_tv <= 1.30:
        t = min(1.0, max(0.0, (brightness_span - 0.28) / (1.05 - 0.28)))
        return 1.00 + 0.22 * t
    t = min(1.0, max(0.0, (brightness_tv - 1.30) / 0.90))
    return min(1.35, 1.18 + 0.17 * t)


def build_global_spin_profile(loc, rows, start_lon, spin_frames, fps=FPS, max_dps=85.0):
    """Sample 360 deg at 5 deg steps; weight dwell by airport/route density & cap peak deg/s."""
    step = 5
    n_bins = 360 // step
    site_weights = Counter()
    for r in rows:
        a, b = route(r)
        site_weights[a] += 1.0
        site_weights[b] += 1.0
    pts = [(k, _unit_vec(*v), 1.0 + 0.35 * site_weights.get(k, 0.0)) for k, v in loc.items()]
    dur_s = max(1e-6, spin_frames / fps)
    if not pts:
        profile = [[round(k / n_bins, 5), round(360.0 * spin_ease(k / n_bins), 4)] for k in range(n_bins + 1)]
        peak_dps = max(
            abs(profile[k + 1][1] - profile[k][1]) * n_bins / dur_s for k in range(n_bins)
        )
        return profile, round(peak_dps, 2)

    raw = []
    for k in range(n_bins):
        lon = start_lon - k * step
        front = _unit_vec(lon, 25.0)
        density = 0.0
        for _, vec_p, wt in pts:
            d = vec_p[0] * front[0] + vec_p[1] * front[1] + vec_p[2] * front[2]
            if d > 0.05:
                density += wt * (d ** 0.7)
        raw.append(density)
    mean_d = sum(raw) / len(raw) if raw else 1.0
    if mean_d <= 1e-9:
        clamped = [1.0] * n_bins
    else:
        clamped = [min(1.32, max(0.78, v / mean_d)) for v in raw]

    # Two rounds of circular [1,2,3,2,1]/9 smoothing
    smoothed = list(clamped)
    for _ in range(2):
        nxt = []
        for k in range(n_bins):
            val = (
                smoothed[(k - 2) % n_bins]
                + 2.0 * smoothed[(k - 1) % n_bins]
                + 3.0 * smoothed[k]
                + 2.0 * smoothed[(k + 1) % n_bins]
                + smoothed[(k + 2) % n_bins]
            ) / 9.0
            nxt.append(val)
        smoothed = nxt

    total_w = sum(smoothed)
    cum_t = [0.0]
    for w in smoothed:
        cum_t.append(cum_t[-1] + w / total_w)
    cum_t[-1] = 1.0

    # Combine spatial density warp with C1 trapezoid spin_ease directly into time_u -> spun_deg
    raw_angles = []
    for k in range(n_bins + 1):
        u_target = spin_ease(k / n_bins)
        if k == 0:
            deg = 0.0
        elif k == n_bins:
            deg = 360.0
        else:
            j = 0
            while j < n_bins - 1 and cum_t[j + 1] < u_target:
                j += 1
            span = max(1e-9, cum_t[j + 1] - cum_t[j])
            frac = min(1.0, max(0.0, (u_target - cum_t[j]) / span))
            deg = (j + frac) * step
        raw_angles.append(deg)

    # Smoothly cap per-interval angular velocity at max_dps while preserving 360 deg total
    dt_bin = dur_s / n_bins
    speeds = [max(0.0, (raw_angles[k + 1] - raw_angles[k]) / dt_bin) for k in range(n_bins)]
    # Only enforce cap when mathematically feasible (>= 1.15 * mean speed)
    cap_target = max(float(max_dps), (360.0 / dur_s) * 1.15)
    for _ in range(12):
        excess = 0.0
        free_sum = 0.0
        for k in range(n_bins):
            if speeds[k] > cap_target:
                excess += speeds[k] - cap_target
                speeds[k] = cap_target
            else:
                free_sum += speeds[k]
        if excess <= 1e-6 or free_sum <= 1e-6:
            break
        # Redistribute excess proportionally to slower non-zero intervals
        factor = excess / free_sum
        for k in range(n_bins):
            if speeds[k] < cap_target:
                speeds[k] = min(cap_target, speeds[k] * (1.0 + factor))
        # Normalize to exact 360 deg
        total_deg = sum(speeds) * dt_bin
        if total_deg > 1e-9:
            norm_k = 360.0 / total_deg
            speeds = [s * norm_k for s in speeds]
        if max(speeds) <= cap_target + 0.05:
            break

    # One light interior smoothing pass to keep angular velocity continuous
    sm_sp = list(speeds)
    for k in range(1, n_bins - 1):
        sm_sp[k] = 0.25 * speeds[k - 1] + 0.50 * speeds[k] + 0.25 * speeds[k + 1]
    norm_k = 360.0 / max(1e-9, sum(sm_sp) * dt_bin)
    sm_sp = [s * norm_k for s in sm_sp]

    profile = [[0.0, 0.0]]
    acc_deg = 0.0
    for k in range(n_bins):
        acc_deg += sm_sp[k] * dt_bin
        profile.append([round((k + 1) / n_bins, 5), round(360.0 if k == n_bins - 1 else acc_deg, 4)])

    # Measure actual frame-by-frame peak deg/s across spin_frames
    def eval_deg(u):
        u = min(1.0, max(0.0, u))
        pos = u * n_bins
        idx = min(n_bins - 1, int(pos))
        frac = pos - idx
        return profile[idx][1] + (profile[idx + 1][1] - profile[idx][1]) * frac
    peak_dps = 0.0
    samples = max(60, spin_frames)
    for s in range(samples):
        d = abs(eval_deg((s + 1) / samples) - eval_deg(s / samples)) * samples / dur_s
        if d > peak_dps:
            peak_dps = d
    return profile, round(peak_dps, 2)


def _solar_lon_lat_simple(dt):
    """Pure-stdlib solar subpoint approximation for planning lighting evaluations."""
    import calendar as _cal
    h = dt.hour + dt.minute / 60.0 + dt.second / 3600.0
    g = 2.0 * 3.141592653589793 / (366 if _cal.isleap(dt.year) else 365) * (dt.timetuple().tm_yday - 1 + (h - 12.0) / 24.0)
    e = 229.18 * (0.000075 + 0.001868 * cos(g) - 0.032077 * sin(g) - 0.014615 * cos(2 * g) - 0.040849 * sin(2 * g))
    dec = (
        0.006918
        - 0.399912 * cos(g)
        + 0.070257 * sin(g)
        - 0.006758 * cos(2 * g)
        + 0.000907 * sin(2 * g)
        - 0.002697 * cos(3 * g)
        + 0.00148 * sin(3 * g)
    )
    return 180.0 - 15.0 * h - e / 4.0, degrees(dec)


def evaluate_recap_lighting(loc, end_utc, final_lon, planned_advance_hours):
    """Compare static vs westward-advancing solar lighting on visible airports at final frame."""
    pts = [_unit_vec(*v) for v in loc.values()]
    front = _unit_vec(final_lon, 25.0)
    vis = [p for p in pts if (p[0] * front[0] + p[1] * front[1] + p[2] * front[2]) > 0.15]
    if not vis:
        return {"selected": "advance", "advance_hours": planned_advance_hours, "reason": "no_front_points"}

    def mean_mu(hours):
        slon, slat = _solar_lon_lat_simple(end_utc + timedelta(hours=hours))
        sv = _unit_vec(slon, slat)
        mus = [p[0] * sv[0] + p[1] * sv[1] + p[2] * sv[2] for p in vis]
        return sum(mus) / len(mus), sum(1 for m in mus if m > -0.1) / len(mus)

    stat_mu, stat_lit = mean_mu(0.0)
    adv_mu, adv_lit = mean_mu(planned_advance_hours)
    # Prefer advancing terminator when routes remain clearly legible (lit fraction >= 0.35 or not worse than static)
    chosen_hours = planned_advance_hours if (adv_lit >= 0.30 or adv_mu >= stat_mu - 0.15) else 0.0
    return {
        "selected": "advance" if chosen_hours > 0 else "static",
        "advance_hours": chosen_hours,
        "static_mean_mu": round(stat_mu, 3),
        "static_lit_ratio": round(stat_lit, 3),
        "advance_mean_mu": round(adv_mu, 3),
        "advance_lit_ratio": round(adv_lit, 3),
        "reason": "westward_sweep_legible" if chosen_hours > 0 else "static_better_route_visibility",
    }


def segment_camera_base(row, loc, seg_index):
    """Pure-stdlib base camera tuple [lon, lat, tilt, radius, roll, cx, cy] shared by plan & scene."""
    sites = route(row)
    a = _unit_vec(*loc[sites[0]])
    b = _unit_vec(*loc[sites[1]])
    dot_ab = max(-1.0, min(1.0, a[0] * b[0] + a[1] * b[1] + a[2] * b[2]))
    theta = acos(dot_ab)
    s = sin(theta)
    if abs(s) < 1e-7:
        raise ValueError("机场坐标重合或正好对跖，无法确定航线")
    w = sin(theta * 0.5) / s
    m = (w * (a[0] + b[0]), w * (a[1] + b[1]), w * (a[2] + b[2]))
    lon = degrees(atan2(m[1], m[0]))
    lat = degrees(acos(max(-1.0, min(1.0, (m[0] * m[0] + m[1] * m[1]) ** 0.5)))) * (1.0 if m[2] >= 0 else -1.0)
    radius = min(2190.0, 490.0 / theta)
    tilt = min(54.0, 9.0 + radius * 0.032, max(0.0, 80.0 - degrees(theta) / 2.0))
    return [lon, lat, tilt, radius, 4.0 * sin(seg_index * 1.7), 675.0, 320.0]


def follow_camera(a, b, p):
    """Point at the elevated route, including its lateral bend."""
    u, v = _unit_vec(*a), _unit_vec(*b)
    theta = acos(max(-1.0, min(1.0, sum(x*y for x, y in zip(u, v)))))
    scale = sin(theta)
    if abs(scale) < 1e-7:
        raise ValueError("机场坐标重合或正好对跖，无法确定航线")
    wave = sin(pi * p)
    height = 1 + min(0.105, theta * 0.13) * wave
    x, y, z = [
        height * (sin(theta * (1-p)) * u[k] + sin(theta * p) * v[k]) / scale
        + (u[k-2] * v[k-1] - u[k-1] * v[k-2]) * 0.15 * wave
        for k in range(3)
    ]
    lon, lat = degrees(atan2(y, x)), degrees(atan2(z, (x*x+y*y)**0.5))
    zoom = 1 - wave * wave
    tilt = min(26 + 9 * zoom, max(0, lat + 85))
    return [lon, lat, tilt, CRUISE_RADIUS + (TERMINAL_RADIUS - CRUISE_RADIUS) * zoom, 0, 675 - 50 * sin(2*pi*p), 320 + 44 * wave]


def auto_follow_strength(km):
    """Fraction of full camera motion, based on the selected mileage source."""
    if km < AUTO_FOLLOW_KM:
        return 0.0
    if km >= FULL_FOLLOW_KM:
        return 1.0
    return 0.12 + 0.88 * (km - AUTO_FOLLOW_KM) / (FULL_FOLLOW_KM - AUTO_FOLLOW_KM)


def segment_camera_state(row, loc, seg_index, p):
    """Pure-stdlib camera state and unit view direction at normalized segment progress p."""
    sites = route(row)
    weight = row.get("follow_strength", 1.0 if row.get("camera") == "follow" else 0.0)
    if weight == 1.0:
        cam = follow_camera(loc[sites[0]], loc[sites[1]], p)
        return cam, _unit_vec(cam[0], cam[1] - cam[2])
    cam = segment_camera_base(row, loc, seg_index)
    dlon = (loc[sites[1]][0] - loc[sites[0]][0] + 180.0) % 360.0 - 180.0
    dlat = loc[sites[1]][1] - loc[sites[0]][1]
    cam[0] += dlon * (p - 0.5) * 0.23
    cam[1] += dlat * (p - 0.5) * 0.23
    cam[4] += 5.0 * (p - 0.5)
    if weight > 0:
        target = follow_camera(loc[sites[0]], loc[sites[1]], p)
        # Take the short arc at the dateline. Interpolate magnification in
        # log space so the relative zoom varies smoothly across distances.
        target[0] = cam[0] + (target[0] - cam[0] + 180) % 360 - 180
        radius = cam[3] * (target[3] / cam[3]) ** weight
        # Compress the zoom range around its geometric midpoint without
        # changing pan, tilt, or timing. Taper to zero at 1500 and 3000 km.
        medium = auto_follow_strength(1500)
        if weight > medium:
            t = (weight - medium) / (1 - medium)
            reduction = 0.13 * 4 * t * (1 - t)
            radius *= ((CRUISE_RADIUS * TERMINAL_RADIUS) ** 0.5 / target[3]) ** reduction
        cam = [a + (b - a) * weight for a, b in zip(cam, target)]
        cam[3] = radius
    front = _unit_vec(cam[0], cam[1] - cam[2])
    return cam, front


def view_direction_angle_deg(front_a, front_b):
    d = max(-1.0, min(1.0, front_a[0] * front_b[0] + front_a[1] * front_b[1] + front_a[2] * front_b[2]))
    return degrees(acos(d))


def camera_transition_seconds(angle_deg):
    """Piecewise-linear transition duration (normal pace) from real view-direction angle."""
    table = [
        (0.0, 0.65),
        (10.0, 0.70),
        (30.0, 0.90),
        (60.0, 1.20),
        (90.0, 1.60),
        (180.0, 2.20),
    ]
    a = min(180.0, max(0.0, float(angle_deg)))
    for (x0, y0), (x1, y1) in zip(table, table[1:]):
        if a <= x1:
            t = (a - x0) / max(1e-9, x1 - x0)
            return y0 + (y1 - y0) * t
    return 2.20


def _great_circle_deg(lon1, lat1, lon2, lat2):
    a1, b1, a2, b2 = map(radians, (lon1, lat1, lon2, lat2))
    cos_theta = sin(b1) * sin(b2) + cos(b1) * cos(b2) * cos(a2 - a1)
    return degrees(acos(min(1.0, max(-1.0, cos_theta))))


def _midpoint_lon_lat(lon1, lat1, lon2, lat2):
    a1, b1, a2, b2 = map(radians, (lon1, lat1, lon2, lat2))
    x = cos(b1) * cos(a1) + cos(b2) * cos(a2)
    y = cos(b1) * sin(a1) + cos(b2) * sin(a2)
    z = sin(b1) + sin(b2)
    norm = (x * x + y * y + z * z) ** 0.5
    if norm < 1e-9:
        return lon1, lat1
    x, y, z = x / norm, y / norm, z / norm
    return degrees(acos(min(1.0, max(-1.0, x / max(1e-9, (x * x + y * y) ** 0.5))))) * (1 if y >= 0 else -1), degrees(
        acos(min(1.0, max(-1.0, (x * x + y * y) ** 0.5)))
    ) * (1 if z >= 0 else -1)


def compute_seasons(rows, ap, config, year):
    """Assign each row to a northern-hemisphere season bucket (year-clipped) or calendar month."""
    requested = config.get("season_mode", "auto")
    if requested not in ("auto", "seasons", "months", "off"):
        raise ValueError("season_mode 需为 auto / seasons / months / off")
    if requested == "off":
        return {"mode": "off", "enabled": False, "buckets": [], "by_index": [], "transitions": {}}
    if requested == "auto":
        south = sum(1 for r in rows if ap[r["a"]]["lat"] < 0)
        mode = "months" if south / len(rows) >= 0.30 else "seasons"
    else:
        mode = requested

    def bucket_of(day_str):
        m = int(day_str[5:7])
        if mode == "months":
            return (m, f"m{m:02d}", f"{m} 月", f"{year}.{m:02d}")
        if m <= 2:
            return (0, "early_winter", "冬季", "1—2 月")
        if m <= 5:
            return (1, "spring", "春季", "3—5 月")
        if m <= 8:
            return (2, "summer", "夏季", "6—8 月")
        if m <= 11:
            return (3, "autumn", "秋季", "9—11 月")
        return (4, "late_winter", "冬季", "12 月")

    by_index = []
    buckets_seen = {}
    transitions = {}
    max_order = None
    for i, r in enumerate(rows):
        order, key, label, months_label = bucket_of(r["date"])
        by_index.append({"order": order, "key": key, "label": label, "months": months_label})
        buckets_seen.setdefault(key, {"order": order, "key": key, "label": label, "months": months_label, "count": 0})
        buckets_seen[key]["count"] += 1
        if max_order is None:
            max_order = order
        elif order > max_order:
            transitions[i] = {"order": order, "key": key, "label": label, "months": months_label}
            max_order = order

    buckets = sorted(buckets_seen.values(), key=lambda x: x["order"])
    if len(buckets) <= 1:
        transitions = {}
    return {
        "mode": mode,
        "enabled": bool(transitions),
        "buckets": buckets,
        "by_index": by_index,
        "transitions": transitions,
    }


def calendar_summary(rows, year):
    """Deduplicated flight days per month and first-seen month per airport site."""
    month_days = {m: set() for m in range(1, 13)}
    month_flights = Counter()
    first_month_by_site = {}
    for r in rows:
        m = int(r["date"][5:7])
        d = int(r["date"][8:10])
        month_days[m].add(d)
        month_flights[m] += 1
        for site in route(r):
            prev = first_month_by_site.get(site)
            if prev is None or m < prev:
                first_month_by_site[site] = m
    flight_days = sum(len(v) for v in month_days.values())
    active_months = sum(1 for v in month_days.values() if v)
    if active_months == 12:
        scan_summary_text = "12 个月都有飞行记录"
    elif active_months >= 6:
        scan_summary_text = f"{active_months} 个月有飞行记录"
    else:
        scan_summary_text = ""

    max_count = max(month_flights.values()) if month_flights else 0
    min_nonzero = min((c for c in month_flights.values() if c > 0), default=0)
    busiest = sorted(m for m, c in month_flights.items() if c == max_count and c > 0)
    all_equal = active_months > 1 and max_count == min_nonzero
    busiest_days = {str(m): len(month_days[m]) for m in busiest}

    if len(rows) > 1 and not all_equal and len(busiest) == 1:
        m = busiest[0]
        peak_summary_text = f"{m} 月最繁忙 · {max_count} 次飞行"
        highlight_months = [m]
    elif len(rows) > 2 and not all_equal and len(busiest) == 2:
        m1, m2 = busiest
        peak_summary_text = f"{m1} 月、{m2} 月并列最繁忙 · 各 {max_count} 次飞行"
        highlight_months = [m1, m2]
    else:
        peak_summary_text = scan_summary_text
        highlight_months = []

    if active_months >= 6:
        summary_text = peak_summary_text or scan_summary_text
    elif len(busiest) == 1 and len(rows) > 1:
        summary_text = f"{busiest[0]} 月最繁忙 · {max_count} 次飞行"
    elif len(busiest) == 2 and len(rows) > 2 and not all_equal:
        summary_text = peak_summary_text
    else:
        summary_text = ""

    return {
        "year": year,
        "flight_days": flight_days,
        "active_months": active_months,
        "months": {str(m): sorted(month_days[m]) for m in range(1, 13)},
        "month_flights": {str(m): int(month_flights.get(m, 0)) for m in range(1, 13)},
        "first_month_by_site": first_month_by_site,
        "busiest_months": highlight_months,
        "busiest_flights": int(max_count) if highlight_months else None,
        "busiest_days": busiest_days if highlight_months else {},
        "scan_summary_text": scan_summary_text,
        "peak_summary_text": peak_summary_text,
        "summary_text": summary_text,
    }


def _schedule_segment_cues(i, r, birth, minutes, km, travel, *, takeoff_hold=10, land_hold=LAND, seg_scale=1.0, cue_scale=1.0):
    note = []
    crossings = []
    if not i:
        note.append("年度首飞")
    if (i + 1) % 10 == 0:
        note.append(f"第 {i+1} 次飞行")
    if r["date"][5:] == birth:
        note.append("生日航班🎂" if note else "生日快乐🎂")
    if note:
        crossings.append(("  ·  ".join(note), None))
    for prev, delta, step in [(minutes, r["minutes"], 6000), (km, r["km"], 100000)]:
        for value in range((prev // step + 1) * step, prev + delta + 1, step):
            title = f"累计飞行 {value//60} 小时" if step == 6000 else f"飞越 {value:,} 公里"
            crossings.append((title, (value - prev) / delta))
    notes = [t for t, ratio in crossings if ratio is None] + r.get("special", []) + r.get("extra_special", [])
    ratio_crossings = [(t, ratio) for t, ratio in crossings if ratio is not None]
    total_cues = len(notes) + len(ratio_crossings)
    raw_base = 105 if r["km"] > 5000 else 75 if r["km"] > 2300 else 63
    base_total = raw_base if seg_scale == 1.0 else max(28, round(raw_base * seg_scale))
    cue_dur = 42 if cue_scale == 1.0 else max(24, round(42 * cue_scale))
    cue_gap = cue_dur + (4 if cue_scale == 1.0 else max(2, round(4 * cue_scale)))
    cue_offset = takeoff_hold + (6 if seg_scale == 1.0 else max(3, round(6 * seg_scale)))
    cue_bonus = 25 if cue_scale == 1.0 else max(14, round(25 * cue_scale))
    base_travel = max(14, base_total - takeoff_hold - land_hold)
    if total_cues:
        base_travel += cue_bonus + cue_gap * (total_cues - 1)
    seg_min = 42 if total_cues else 28
    if takeoff_hold + base_travel + land_hold < seg_min:
        base_travel = seg_min - takeoff_hold - land_hold
    if travel is not None:
        base_travel = travel
    schedule = [(cue_offset + cue_gap * k, t, None) for k, t in enumerate(notes)]
    for title, ratio in ratio_crossings:
        at = takeoff_hold + next(j for j in range(base_travel + 1) if _flight_fraction(r, j / base_travel) >= ratio)
        schedule.append((at, title, ratio))
    cues = []
    for at, title, ratio in sorted(schedule, key=lambda item: item[0]):
        trigger = max(at, cues[-1]["end"]) if cues else at
        cues.append(dict(title=title, ratio=ratio, trigger=trigger, end=trigger + cue_dur, pause=0))
    return base_travel, cues, 0


def _has_original_event(i, r, birth, minutes, km):
    if not i or (i + 1) % 10 == 0 or r["date"][5:] == birth or r.get("special"):
        return True
    for prev, delta, step in [(minutes, r["minutes"], 6000), (km, r["km"], 100000)]:
        if any(True for _ in range((prev // step + 1) * step, prev + delta + 1, step)):
            return True
    return False


def apply_extra_events(rows, birth, optional_cues=None):
    """Attach at most one low-priority extra cue per segment, yielding to all original events."""
    optional_cues = optional_cues or {}
    for r in rows:
        r["extra_special"] = []
    # Precompute unique longest/shortest distance
    longest_idx = shortest_idx = None
    if len(rows) >= 2 and all(r["km"] > 0 for r in rows):
        kms = [r["km"] for r in rows]
        hi, lo = max(kms), min(kms)
        if hi > lo:
            hi_hits = [idx for idx, v in enumerate(kms) if v == hi]
            lo_hits = [idx for idx, v in enumerate(kms) if v == lo]
            if len(hi_hits) == 1:
                longest_idx = hi_hits[0]
            if len(lo_hits) == 1:
                shortest_idx = lo_hits[0]

    # Precompute aircraft reunion (2nd sighting of a non-empty registration, once per tail)
    reg_seen = Counter()
    reunion_idx = {}
    for i, r in enumerate(rows):
        reg = r.get("registration")
        if reg:
            reg_seen[reg] += 1
            if reg_seen[reg] == 2:
                reunion_idx[i] = reg

    km_acc = min_acc = 0
    selected = []
    yielded = []
    for i, r in enumerate(rows):
        cands = []
        if i in reunion_idx:
            cands.append(("reunion", f"同机重逢 · {reunion_idx[i]}"))
        if i == longest_idx:
            cands.append(("longest", f"年度最长 · {r['km']:,} km"))
        if i == shortest_idx:
            cands.append(("shortest", f"年度最短 · {r['km']:,} km"))
        for kind, title in optional_cues.get(i, []):
            cands.append((kind, title))
        if cands:
            temp_cands = [c for c in cands if c[0] == "max_temp_diff"]
            other_cands = [c for c in cands if c[0] != "max_temp_diff"]
            if temp_cands:
                kind, title = temp_cands[0]
                r["extra_special"] = [title]
                selected.append({"segment": i + 1, "flight": r["f"], "kind": kind, "title": title})
                for extra_kind, extra_title in temp_cands[1:] + other_cands:
                    yielded.append({"segment": i + 1, "flight": r["f"], "kind": extra_kind, "title": extra_title, "reason": "one_extra_per_segment"})
            elif _has_original_event(i, r, birth, min_acc, km_acc):
                for kind, title in other_cands:
                    yielded.append({"segment": i + 1, "flight": r["f"], "kind": kind, "title": title, "reason": "yielded_to_original"})
            else:
                kind, title = other_cands[0]
                r["extra_special"] = [title]
                selected.append({"segment": i + 1, "flight": r["f"], "kind": kind, "title": title})
                for extra_kind, extra_title in other_cands[1:]:
                    yielded.append({"segment": i + 1, "flight": r["f"], "kind": extra_kind, "title": extra_title, "reason": "one_extra_per_segment"})
        km_acc += r["km"]
        min_acc += r["minutes"]
    return {"selected": selected, "yielded": yielded}


def timeline(rows, birth):
    starts = [INTRO_FRAMES]
    km = minutes = 0
    models = set()
    airlines = set()
    events = {}
    seen = {}
    history = []
    for i, r in enumerate(rows):
        if r["model"] != "未记录":
            models.add(r["model"])
        if r["airline"] != "未记录":
            airlines.add(r["airline"])
        r.update(before=km, elapsed=minutes, types=len(models), carriers=len(airlines))
        travel, cues, _ = _schedule_segment_cues(i, r, birth, minutes, km, None)
        events[i] = cues
        seg_len = max(10 + travel + LAND, cues[-1]["end"] if cues else 0)
        starts.append(starts[-1] + seg_len)
        r.update(travel=travel, landing_frame=10 + travel)
        km += r["km"]
        minutes += r["minutes"]
        key = route(r)
        seen.setdefault(key, Counter())[r["group"]] += 1
        history.append({k: dict(v) for k, v in seen.items()})
    return starts, events, history


def _flight_fraction(row, t):
    if row.get("camera") != "follow":
        return ease(t)
    # Short acceleration ramps leave most of the flight at cruising speed.
    t = min(1.0, max(0.0, t))
    ramp = 0.14
    edge = min(t, 1 - t)
    if edge < ramp:
        distance = edge * edge / (2 * ramp * (1 - ramp))
        return distance if t < 0.5 else 1 - distance
    return (t - ramp / 2) / (1 - ramp)


def _schedule_from_frozen(i, r, frozen_items, travel, *, takeoff_hold=10, land_hold=LAND, seg_scale=1.0, cue_scale=1.0):
    """Turn a frozen list of structured event/story dicts into timed segment cues."""
    raw_base = 105 if r["km"] > 5000 else 75 if r["km"] > 2300 else 63
    base_total = raw_base if seg_scale == 1.0 else max(28, round(raw_base * seg_scale))
    cue_dur = 42 if cue_scale == 1.0 else max(24, round(42 * cue_scale))
    cue_gap = cue_dur + (4 if cue_scale == 1.0 else max(2, round(4 * cue_scale)))
    cue_offset = takeoff_hold + (6 if seg_scale == 1.0 else max(3, round(6 * seg_scale)))
    cue_bonus = 25 if cue_scale == 1.0 else max(14, round(25 * cue_scale))

    pre_items = [c for c in frozen_items if c.get("trigger_phase") == "pre_takeoff" and c.get("category") == "story"]
    ratio_items = [c for c in frozen_items if c.get("ratio") is not None]
    normal_items = [c for c in frozen_items if c not in pre_items and c not in ratio_items]

    pre_lead = 0
    pre_cues = []
    for c in pre_items:
        raw_dur = int(c.get("suggested_frames", 66))
        dur = raw_dur if cue_scale == 1.0 else max(28, round(raw_dur * cue_scale))
        start_at = 2 + pre_lead
        pre_cues.append(
            dict(
                c,
                trigger=start_at,
                end=start_at + dur,
                pause=0,
                is_pre_takeoff=True,
            )
        )
        pre_lead += dur + (4 if cue_scale == 1.0 else max(2, round(4 * cue_scale)))

    eff_takeoff = takeoff_hold + pre_lead
    non_pre_count = len(normal_items) + len(ratio_items)
    base_travel = max(14, base_total - takeoff_hold - land_hold)
    if non_pre_count:
        base_travel += cue_bonus + cue_gap * (non_pre_count - 1)
    seg_min = 42 if (non_pre_count or pre_cues) else 28
    if eff_takeoff + base_travel + land_hold < seg_min:
        base_travel = seg_min - eff_takeoff - land_hold
    if r.get("camera") == "follow" and travel is None:
        # Let the departure story remain visible over takeoff. Keep its full
        # reading time and start moving earlier on longer flights.
        weight = r.get("follow_strength", 1.0)
        overlap = min(round(pre_lead * (0.5 + 0.05 * weight)), max(0, 3 * FPS - base_travel))
        pre_lead -= overlap
        eff_takeoff -= overlap
        # Scale down the floor only for extremely short target durations.
        # Reserve two seconds for full tracking. Shorter routes share the
        # remaining budget without imposing that minimum on every flight.
        floor = round((14 + (2 * FPS - 14) * weight**2) * min(1.0, seg_scale / 0.4))
        base_travel = max(base_travel + overlap, floor)
    if travel is not None:
        base_travel = travel

    schedule = []
    for k, c in enumerate(normal_items):
        raw_dur = int(c.get("suggested_frames", 42))
        dur = (42 if raw_dur <= 42 else raw_dur) if cue_scale == 1.0 else max(24, round(raw_dur * cue_scale))
        schedule.append((pre_lead + cue_offset + cue_gap * k, c, dur))
    for c in ratio_items:
        ratio = c["ratio"]
        at = eff_takeoff + next(j for j in range(base_travel + 1) if _flight_fraction(r, j / max(1, base_travel)) >= ratio)
        schedule.append((at, c, cue_dur))

    # Departure stories always start first and never overlap later cues.
    cues = list(pre_cues)
    for at, c, dur in sorted(schedule, key=lambda item: (item[0], item[1].get("priority", 50))):
        trigger = max(at, cues[-1]["end"]) if cues else at
        cues.append(
            dict(
                c,
                trigger=trigger,
                end=trigger + dur,
                pause=0,
                is_pre_takeoff=False,
            )
        )
    return base_travel, cues, pre_lead


def _build_scaled_timeline(
    rows,
    birth,
    loc,
    ap,
    config,
    year,
    *,
    enable_seasons=True,
    enable_calendar=True,
    scale=1.0,
    frozen_events=None,
):
    """Pure timeline builder parameterized by scale (1.0 == exact normal defaults, 0.0 == min readable)."""
    if scale == 1.0:
        s_seg = s_struct = s_outro = s_cue = 1.0
    elif scale < 1.0:
        s_seg = max(0.0, scale)
        s_struct = s_outro = (scale ** 0.72) if scale > 0 else 0.0
        s_cue = (scale ** 0.65) if scale > 0 else 0.0
    else:
        s_seg = scale
        s_struct = s_outro = scale ** 0.55
        s_cue = scale ** 0.50

    seasons = (
        compute_seasons(rows, ap, config, year)
        if enable_seasons
        else {"mode": "off", "enabled": False, "buckets": [], "by_index": [], "transitions": {}}
    )
    season_trans = seasons["transitions"]

    intro_end = INTRO_FRAMES
    takeoff_hold = 10 if scale == 1.0 else max(4, round(10 * s_seg))
    land_hold = LAND if scale == 1.0 else max(8, round(LAND * s_seg))
    pre_cut = 11 if scale == 1.0 else min(land_hold - 2, max(5, round(11 * s_seg)))
    normal_blend = pre_cut + takeoff_hold
    cue_dur = 42 if s_cue == 1.0 else max(24, round(42 * s_cue))

    starts = []
    seg_records = []
    transitions = []
    row_updates = []
    cursor = intro_end
    km = minutes = 0
    models = set()
    airlines = set()
    events = {}
    seen = {}
    last_completed = {}
    history = []
    route_last_completed = []
    midpoints = []
    end_cams = []
    start_cams = []
    for i, r in enumerate(rows):
        a_ll = loc[route(r)[0]]
        b_ll = loc[route(r)[1]]
        midpoints.append(_midpoint_lon_lat(a_ll[0], a_ll[1], b_ll[0], b_ll[1]))
        start_cams.append(segment_camera_state(r, loc, i, 0.0))
        end_cams.append(segment_camera_state(r, loc, i, 1.0))

    for i, r in enumerate(rows):
        gap = 0
        blend = normal_blend
        is_season = i in season_trans
        same_airport = False
        angle_deg = 0.0
        view_angle_deg = 0.0
        radius_ratio = 1.0
        extend_reason = "default"
        if i > 0:
            same_airport = route(rows[i - 1])[1] == route(r)[0]
            angle_deg = _great_circle_deg(*midpoints[i - 1], *midpoints[i])
            c_prev, f_prev = end_cams[i - 1]
            c_next, f_next = start_cams[i]
            view_angle_deg = view_direction_angle_deg(f_prev, f_next)
            r0, r1 = c_prev[3], c_next[3]
            radius_ratio = max(r0, r1) / max(1.0, min(r0, r1))

            # Motion duration from real view-direction angle + zoom delta (independent of --no-seasons)
            small_same_hub = same_airport and view_angle_deg < 10.0 and radius_ratio < 1.35
            if small_same_hub:
                motion_frames = normal_blend
            else:
                base_s = camera_transition_seconds(view_angle_deg)
                zoom_bonus_s = min(0.45, 0.15 * abs(log2(radius_ratio))) if radius_ratio > 1.01 else 0.0
                raw_motion = round((base_s + zoom_bonus_s) * FPS)
                motion_frames = raw_motion if scale == 1.0 else max(normal_blend, round(raw_motion * s_struct))

            # Lighting transition analysis (strictly westward, equalized brightness rate)
            t_a = datetime.fromisoformat(rows[i - 1]["start"]) + timedelta(minutes=rows[i - 1]["minutes"])
            t_b = datetime.fromisoformat(r["start"])
            light_info = analyze_lighting_transition(t_a, t_b, f_prev, f_next)
            light_s = lighting_transition_seconds(
                light_info["brightness_span"], light_info["brightness_tv"], light_info["solar_west_deg"]
            )
            raw_light = round(light_s * FPS) if light_s > 0.0 else normal_blend
            lighting_frames = (
                max(normal_blend, raw_light)
                if scale == 1.0
                else (normal_blend if scale == 0.0 else max(normal_blend, round(raw_light * s_struct)))
            )

            season_frames = 0
            if is_season:
                raw_season = 45
                season_frames = raw_season if scale == 1.0 else max(24, normal_blend + 10, round(raw_season * s_struct))

            # Avoid double-counting: take the max of default, motion, lighting, and season durations
            blend = max(normal_blend, motion_frames, lighting_frames, season_frames)
            reasons = []
            if is_season and season_frames >= max(motion_frames, lighting_frames) and season_frames > normal_blend:
                reasons.append("season")
            if motion_frames > normal_blend:
                reasons.append("camera_angle_and_zoom" if (radius_ratio >= 1.5 and view_angle_deg >= 20.0) else ("zoom" if radius_ratio >= 1.5 else "camera_angle"))
            if lighting_frames > normal_blend:
                reasons.append("lighting")
            if is_season and "season" not in reasons:
                reasons.append("season")
            extend_reason = "+".join(reasons) if reasons else "default"
            gap = max(0, blend - normal_blend)

            prev_end = seg_records[-1]["end"]
            blend_start = prev_end - pre_cut
            blend_end = blend_start + blend
            t_info = {
                "from_segment": i,
                "to_segment": i + 1,
                "kind": "season" if is_season else "normal",
                "blend_start": blend_start,
                "blend_end": blend_end,
                "gap_start": prev_end,
                "gap_end": prev_end + gap,
                "frames": blend,
                "gap_frames": gap,
                "angle_deg": round(angle_deg, 2),
                "view_angle_deg": round(view_angle_deg, 2),
                "radius_ratio": round(radius_ratio, 3),
                "same_airport": same_airport,
                "motion_frames": motion_frames,
                "lighting_frames": lighting_frames,
                "solar_west_deg": light_info["solar_west_deg"],
                "brightness_span": light_info["brightness_span"],
                "brightness_tv": light_info["brightness_tv"],
                "lighting_u_table": light_info["lighting_u_table"],
                "extend_reason": extend_reason,
            }
            if is_season:
                st = season_trans[i]
                t_info.update(label=st["label"], months=st["months"], season_key=st["key"])
            transitions.append(t_info)
            cursor = prev_end + gap

        starts.append(cursor)
        if r["model"] != "未记录":
            models.add(r["model"])
        if r["airline"] != "未记录":
            airlines.add(r["airline"])
        if frozen_events is not None:
            travel, cues, pre_lead = _schedule_from_frozen(
                i, r, frozen_events.get(i, []), None,
                takeoff_hold=takeoff_hold, land_hold=land_hold, seg_scale=s_seg, cue_scale=s_cue,
            )
            eff_takeoff = takeoff_hold + pre_lead
        else:
            travel, cues, _ = _schedule_segment_cues(
                i, r, birth, minutes, km, None,
                takeoff_hold=takeoff_hold, land_hold=land_hold, seg_scale=s_seg, cue_scale=s_cue,
            )
            eff_takeoff = takeoff_hold
        events[i] = cues
        seg_land = land_hold
        if r.get("camera") == "follow" and frozen_events is not None:
            seg_land = max(pre_cut + 1, min(15, max(9, land_hold)))
            if cues and cues[-1].get("category") == "fixed_ratio":
                # Keep the real crossing time. A late mileage badge must not
                # leave the camera parked for a full second after arrival.
                badge = cues[-1]
                limit = eff_takeoff + travel + 15
                badge["end"] = min(badge["end"], max(badge["trigger"] + 20, limit))
        seg_len = max(eff_takeoff + travel + seg_land, cues[-1]["end"] if cues else 0, 42 if cues else 28)
        seg_end = cursor + seg_len
        row_updates.append(
            dict(
                before=km,
                elapsed=minutes,
                types=len(models),
                carriers=len(airlines),
                travel=travel,
                landing_frame=eff_takeoff + travel,
                takeoff_hold=eff_takeoff,
                land_hold=seg_len - eff_takeoff - travel,
            )
        )
        seg_records.append(
            {
                "index": i,
                "segment": i + 1,
                "flight": r["f"],
                "start": cursor,
                "end": seg_end,
                "landing_frame": cursor + eff_takeoff + travel,
                "gap_after": 0,
            }
        )
        cursor = seg_end
        km += r["km"]
        minutes += r["minutes"]
        key = route(r)
        seen.setdefault(key, Counter())[r["group"]] += 1
        last_completed[key] = i
        history.append({k: dict(v) for k, v in seen.items()})
        route_last_completed.append({f"{k[0]}>{k[1]}": v for k, v in last_completed.items()})

    for tr in transitions:
        seg_records[tr["from_segment"] - 1]["gap_after"] = tr["gap_end"] - tr["gap_start"]

    starts.append(cursor)
    outro_start = cursor
    rotate_recap, focus_lon, min_dot = recap_rotation_info(loc)

    awards_cam_len = 46 if scale == 1.0 else max(24, round(46 * s_outro))
    dim_s = 12 if scale == 1.0 else max(6, round(12 * s_outro))
    dim_e = 36 if scale == 1.0 else max(dim_s + 12, round(36 * s_outro))
    aw_s = 28 if scale == 1.0 else max(14, round(28 * s_outro))
    aw_len = 164 if scale == 1.0 else max(96, round(164 * s_outro))
    aw_e = aw_s + aw_len
    pb_overlap = 16 if scale == 1.0 else max(8, round(16 * s_outro))
    pb_after = 36 if scale == 1.0 else max(20, round(36 * s_outro))
    pb_s = aw_e - pb_overlap
    pb_e = aw_e + pb_after
    rr_s = pb_s + (10 if scale == 1.0 else max(5, round(10 * s_outro)))
    rr_e = pb_e - (12 if scale == 1.0 else max(6, round(12 * s_outro)))

    if enable_calendar:
        cal_fi = 15 if scale == 1.0 else max(8, round(15 * s_outro))
        cal_mstep = 8 if scale == 1.0 else max(5, round(8 * s_outro))
        # Separate full-opacity reading hold (>=45f normal, >=24f compact) from fade-out (14f normal)
        cal_read_hold = 45 if scale == 1.0 else max(24, round(45 * s_outro))
        cal_fo = 14 if scale == 1.0 else max(8, round(14 * s_outro))
        cal_start = outro_start + pb_e
        cal_m_start = cal_start + cal_fi
        cal_m_end = cal_m_start + 12 * cal_mstep
        cal_hold_end = cal_m_end + cal_read_hold
        cal_end = cal_hold_end + cal_fo
        recap_start = cal_end
        recap_settled = recap_start + (34 if scale == 1.0 else max(20, round(34 * s_outro)))
        spin_delay = 24 if scale == 1.0 else max(14, round(24 * s_outro))
        spin_start = recap_start + spin_delay
        post_spin = 15 if scale == 1.0 else max(9, round(15 * s_outro))
        label_lead = 12 if scale == 1.0 else max(8, round(12 * s_outro))
        freeze_len = 90 if scale == 1.0 else max(60, round(90 * s_outro))
        cal_block = {
            "enabled": True,
            "start": cal_start,
            "end": cal_end,
            "fade_in": [cal_start, cal_m_start],
            "months": [cal_m_start, cal_m_end],
            "hold": [cal_m_end, cal_hold_end],
            "fade_out": [cal_hold_end, cal_end],
        }
        end_utc = datetime.fromisoformat(rows[-1]["start"]) + timedelta(minutes=rows[-1]["minutes"])
        if rotate_recap:
            spin_len = 240 if scale == 1.0 else max(135, round(240 * s_outro))
            rotate_mode = "full"
            spin_start_lon = focus_lon
            spin_degrees = 360.0
            planned_solar_hours = 16.0
            spin_profile, peak_dps = build_global_spin_profile(loc, rows, spin_start_lon, spin_len, FPS, max_dps=85.0)
            can_rotate = True
        else:
            spin_len = 120 if scale == 1.0 else max(66, round(120 * s_outro))
            spin_start_lon, spin_degrees, _, can_rotate = recap_gentle_spin(loc, focus_lon)
            if can_rotate:
                rotate_mode = "gentle"
                planned_solar_hours = 4.0
                spin_profile = None
                peak_dps = round(spin_degrees * 1.5 / max(1e-6, spin_len / FPS), 2)
            else:
                rotate_mode = "static"
                spin_len = 0
                planned_solar_hours = 0.0
                spin_profile = None
                peak_dps = 0.0
        final_lon = spin_start_lon - spin_degrees
        lighting_eval = evaluate_recap_lighting(loc, end_utc, final_lon, planned_solar_hours)
        solar_advance_hours = lighting_eval["advance_hours"]
        if can_rotate:
            spin_end = spin_start + spin_len
            hub_labels_start = spin_end - label_lead
            freeze_start = spin_end + post_spin
        else:
            spin_end = spin_start
            hub_labels_start = recap_start + (16 if scale == 1.0 else max(10, round(16 * s_outro)))
            freeze_start = recap_settled
        total_frames = freeze_start + freeze_len
        spin_dur_s = round(spin_len / FPS, 2) if can_rotate else 0.0
        recap_block = {
            "start": recap_start,
            "settled": recap_settled,
            "rotate": can_rotate,
            "rotate_mode": rotate_mode,
            "spin": [spin_start, spin_end],
            "spin_duration_seconds": spin_dur_s,
            "spin_start_lon": round(spin_start_lon, 4),
            "spin_degrees": round(spin_degrees, 4),
            "spin_profile": spin_profile,
            "peak_deg_per_sec": peak_dps,
            "mean_deg_per_sec": round(spin_degrees / spin_dur_s, 2) if spin_dur_s > 0 else 0.0,
            "hub_labels_start": hub_labels_start,
            "solar_advance_hours": solar_advance_hours,
            "lighting_eval": lighting_eval,
            "min_visibility_dot": round(min_dot, 4),
        }
    else:
        if scale == 1.0:
            recap_start = outro_start + 212
            recap_settled = outro_start + 246
            freeze_start = recap_settled
            total_frames = outro_start + 396
        else:
            recap_start = outro_start + pb_e - max(8, round(16 * s_outro))
            recap_settled = recap_start + max(20, round(34 * s_outro))
            freeze_start = recap_settled
            total_frames = freeze_start + max(60, round(150 * s_outro))
        cal_block = {"enabled": False, "start": recap_start, "end": recap_start}
        recap_block = {
            "start": recap_start,
            "settled": recap_settled,
            "rotate": False,
            "rotate_mode": "none",
            "hub_labels_start": recap_start + (16 if scale == 1.0 else max(10, round(16 * s_outro))),
            "min_visibility_dot": round(min_dot, 4),
        }

    tl = {
        "fps": FPS,
        "intro": intro_timeline(),
        "segments": seg_records,
        "transitions": transitions,
        "route_last_completed": route_last_completed,
        "outro": {
            "start": outro_start,
            "awards_cam": [outro_start, outro_start + awards_cam_len],
            "route_dim": [outro_start + dim_s, outro_start + dim_e],
            "awards": [outro_start + aw_s, outro_start + aw_e],
            "pullback": [outro_start + pb_s, outro_start + pb_e],
            "route_restore": [outro_start + rr_s, outro_start + rr_e],
            "calendar": cal_block,
            "recap": recap_block,
            "freeze": {"start": freeze_start, "end": total_frames},
        },
        "seasons": {
            "mode": seasons["mode"],
            "enabled": seasons["enabled"],
            "buckets": seasons["buckets"],
            "count": len(season_trans),
        },
        "timing": {
            "scale": round(scale, 4),
            "takeoff_hold": takeoff_hold,
            "land_hold": land_hold,
            "pre_cut": pre_cut,
            "cue_duration": cue_dur,
            "ring_frames": 18 if scale == 1.0 else max(10, round(18 * land_hold / LAND)),
            "flash_frames": 24 if scale == 1.0 else max(14, round(24 * land_hold / LAND)),
        },
        "total_frames": total_frames,
    }
    return starts, events, history, tl, row_updates


def build_timeline(
    rows,
    birth,
    loc,
    ap,
    config,
    year,
    *,
    enable_seasons=True,
    enable_calendar=True,
    pace="normal",
    target_duration=None,
    frozen_events=None,
):
    """Single source of truth for intro, segments, transitions, seasons, calendar, recap, and freeze."""
    if pace not in PACE_SCALES:
        raise ValueError("pace 需为 compact / normal / relaxed")
    if target_duration is not None:
        if isinstance(target_duration, bool) or not isinstance(target_duration, (int, float)) or not isfinite(target_duration) or target_duration <= 0:
            raise ValueError("target_duration 需为大于 0 的有限秒数")
    min_readable_frames = _build_scaled_timeline(
        rows, birth, loc, ap, config, year,
        enable_seasons=enable_seasons, enable_calendar=enable_calendar, scale=0.0, frozen_events=frozen_events,
    )[3]["total_frames"]
    if target_duration is not None:
        target_frames = max(1, round(float(target_duration) * FPS))
        if target_frames < min_readable_frames:
            chosen_scale = 0.0
            clamped = True
        else:
            lo = 0.0
            hi = 1.0
            while hi < 8.0 and _build_scaled_timeline(
                rows, birth, loc, ap, config, year,
                enable_seasons=enable_seasons, enable_calendar=enable_calendar, scale=hi, frozen_events=frozen_events,
            )[3]["total_frames"] < target_frames:
                hi = min(8.0, hi * 2.0)
            for _ in range(28):
                mid = (lo + hi) / 2.0
                if _build_scaled_timeline(
                    rows, birth, loc, ap, config, year,
                    enable_seasons=enable_seasons, enable_calendar=enable_calendar, scale=mid, frozen_events=frozen_events,
                )[3]["total_frames"] <= target_frames:
                    lo = mid
                else:
                    hi = mid
            chosen_scale = lo
            clamped = False
    else:
        chosen_scale = PACE_SCALES[pace]
        clamped = False

    starts, events, history, tl, row_updates = _build_scaled_timeline(
        rows, birth, loc, ap, config, year,
        enable_seasons=enable_seasons, enable_calendar=enable_calendar, scale=chosen_scale, frozen_events=frozen_events,
    )
    for r, upd in zip(rows, row_updates, strict=True):
        r.update(upd)
    tl["duration"] = {
        "duration_seconds": round(tl["total_frames"] / FPS, 2),
        "min_readable_duration_seconds": round(min_readable_frames / FPS, 2),
        "pace": pace,
        "target_duration": round(float(target_duration), 2) if target_duration is not None else None,
        "clamped_to_min_readable": clamped,
        "scale": round(chosen_scale, 4),
    }
    return starts, events, history, tl


def progress(row, j, cues):
    takeoff_hold = row.get("takeoff_hold", 10)
    delay = sum(min(c["pause"], max(0, j - c["trigger"])) for c in cues)
    return _flight_fraction(row, (j - takeoff_hold - delay) / max(1, row["travel"]))


def winners(values):
    counts = Counter(x for x in values if x != "未记录")
    if not counts:
        return [("未记录", 0)]
    high = max(counts.values())
    return [(k, n) for k, n in counts.items() if n == high]


def aircraft_awards(rows):
    """Rank variants separately by cabin layout, keeping ties in flight order."""
    groups = {"窄体机": [], "宽体机": []}
    carriers = {}
    for row in rows:
        code = row["model"]
        family = CODE_FAMILY.get(code)
        if not family:
            continue
        category = "宽体机" if family[4] in {"wide", "jumbo", "double"} else "窄体机"
        groups[category].append(code)
        carriers.setdefault(code, []).append(row["airline"])
    return [
        dict(category=category, flights=len(codes), winners=[
            dict(model=code, count=count, airlines=winners(carriers[code]))
            for code, count in winners(codes)
        ])
        for category, codes in groups.items() if codes
    ]


def _utc_offset_label(dt):
    offset = dt.utcoffset()
    if offset is None:
        return ""
    total_min = round(offset.total_seconds() / 60)
    sign = "+" if total_min >= 0 else "-"
    hours, mins = divmod(abs(total_min), 60)
    return f"UTC{sign}{hours}:{mins:02d}" if mins else f"UTC{sign}{hours}"


def flight_time(r, ap, segment, clocks):
    zone = ZoneInfo(ap[r["_dep"]]["tz"])
    scheduled = not present(r.get("departure_time"))
    raw = r.get("scheduled_departure" if scheduled else "departure_time")
    if not present(raw):
        raise ValueError(f"行 {r['row']} 缺少起飞时刻，无法计算昼夜")
    offset, delay = departure_timing(r)
    local = datetime.combine(
        date.fromisoformat(r["date"]) + timedelta(days=offset), time.fromisoformat(comparable("departure_time", raw))
    )
    options = {local.replace(tzinfo=zone, fold=f).astimezone(timezone.utc) for f in (0, 1)}
    valid = [v for v in options if v.astimezone(zone).replace(tzinfo=None) == local]
    if len(valid) != 1:
        raise ValueError(f"行 {r['row']} 起飞时刻存在夏令时歧义")
    start = valid[0]
    dep_local = start.astimezone(zone)
    minutes = segment["minutes"]
    basis = segment["basis"]
    if clocks:
        if scheduled or not present(r.get("arrival_time")):
            raise ValueError(f"行 {r['row']} 缺少实际起降时刻")
        minutes, proof = elapsed(dict(r, minutes=None), ap, [])
        basis = proof["basis"]
    if not minutes:
        raise ValueError(f"行 {r['row']} 缺少时长，请补全或显式选择 --duration-source clocks")
    end = (start + timedelta(minutes=minutes)).astimezone(ZoneInfo(ap[r["_arr"]]["tz"]))
    shift = (end.date() - local.date()).days
    return dict(
        start=start.isoformat(),
        date=local.date().isoformat(),
        departure_delay_minutes=delay,
        arrival_local=end.isoformat(),
        arrival_date=end.date().isoformat(),
        provided_arrival_date=r.get("arrival_date") or None,
        takeoff=local.strftime("%H:%M"),
        landing=end.strftime("%H:%M") + (f" {shift:+}" if shift else ""),
        dep_tz=_utc_offset_label(dep_local),
        arr_tz=_utc_offset_label(end),
        day_shift=shift,
        minutes=minutes,
        duration_basis=basis,
        scheduled_start=scheduled,
        estimated=scheduled or (not clocks and "source" in segment),
        provided_arrival=comparable("arrival_time", r.get("arrival_time")),
    )


def route(r):
    return tuple(r.get("sites", (r["a"], r["b"])))


def airport_calendar(year, c):
    folder = Path(__file__).resolve().parents[1] / "assets/data"
    calendar = {"events": [], "farewells": []}
    for path in sorted(folder.glob("airport_events_[0-9][0-9][0-9][0-9].json")):
        data = json.loads(path.read_text("utf-8-sig"))
        if path.stem.endswith(f"_{year}"):
            calendar["farewells"].extend(data.get("farewells", []))
        # A shared IATA code must resolve to the right site in every report year.
        calendar["events"].extend(data["events"])
    closing = {e["iata"] for e in calendar["events"] if e["kind"] == "close"}
    calendar["transfers"] = closing & {e["iata"] for e in calendar["events"] if e["kind"] == "open"}
    calendar["year"] = year
    for e in calendar.get("events", []):
        code = e["iata"]
        c.setdefault("airports", {}).setdefault(
            code, {k: e[k] for k in ("cn", "country", "tz", "lat", "lon")}
        )
        for name in (e["cn"], e["cn"] + "机场", e["cn"] + "国际机场"):
            c.setdefault("airport_aliases", {}).setdefault(name, code)
    return calendar


def airport_cues(rows, calendar, loc):
    for r in rows:
        r["sites"] = [r["a"], r["b"]]
    for e in calendar.get("events", []):
        hits = []
        code = e["iata"]
        opening = e["kind"] == "open"
        for r in rows:
            for idx, key in enumerate(("a", "b")):
                if r[key] != code:
                    continue
                when = datetime.fromisoformat(r["start"])
                if idx:
                    when += timedelta(minutes=r["minutes"])
                day = when.astimezone(ZoneInfo(e["tz"])).date().isoformat()
                if (day >= e["date"]) != opening:
                    continue
                site = code + "-" + e["kind"]
                loc[site] = [e["lon"], e["lat"]]
                r["sites"][idx] = site
                r[("dep", "arr")[idx]] = e["cn"]
                if e.get("status") == "planned" and day[:4] >= e["date"][:4]:
                    r.setdefault("planned_transfers", {})[code] = e["date"]
                if int(e["date"][:4]) == calendar["year"]:
                    hits.append((when, r))
        if hits:
            chosen = (min if opening else max)(hits, key=lambda pair: pair[0])[1]
            name = e.get("short_name") or e["cn"]
            title = f"启航{name}🛫" if opening else f"再见{name}👋"
            chosen["special"].append(title)
            chosen.setdefault("special_items", []).append(
                {"kind": "airport_open" if opening else "airport_close", "title": title}
            )
    for e in calendar.get("farewells", []):
        last = next((r for r in reversed(rows) if e["iata"] in (r["a"], r["b"])), None)
        if last:
            last["special"].append(e["title"])
            last.setdefault("special_items", []).append({"kind": "farewell", "title": e["title"]})
    used = {site for r in rows for site in route(r)}
    return {k: v for k, v in loc.items() if k in used}


def map_labels(rows, calendar, config):
    names = json.loads(
        (Path(__file__).resolve().parents[1] / "assets/data/video_map_names.json").read_text("utf8")
    )
    overrides = config.get("map_city_names", {})
    display = config.get("airport_display_names", {})
    for r in rows:
        labels, sources = [], []
        for key, field in (("a", "dep"), ("b", "arr")):
            code = r[key]
            # A city alias must not collapse two airports into the same label.
            if code in calendar["transfers"]:
                name, source = r[field], "airport_calendar"
            elif code in names["multiple"]:
                name = display.get(code, names["multiple"][code])
                source = "airport_display_names" if code in display else "multiple"
                if code not in config.get("airports", {}):
                    r[field] = name
            elif code in overrides:
                name, source = overrides[code], "map_city_names"
            elif code in names["single"]:
                name, source = names["single"][code], "single"
            elif code in display:
                name, source = display[code], "airport_display_names"
            else:
                name, source = r[field], "airport"
            labels.append(name)
            sources.append(source)
        r["map_labels"] = labels
        r["map_label_sources"] = sources
        code = r["a"]
        r["departure_city"] = overrides.get(code) or names["departure_cities"].get(code) or names["single"].get(code) or labels[0] or code


def arrival_delay_detail(r, ap):
    """Return (delay_minutes, verifiable) using observed local clocks."""
    if not all(present(r.get(k)) for k in ("arrival_time", "scheduled_arrival")):
        return None, False
    try:
        day = date.fromisoformat(r["date"])
        zone = ZoneInfo(ap[r["_arr"]]["tz"])

        def instant(scheduled):
            key = "scheduled_arrival" if scheduled else "arrival_time"
            clock = time.fromisoformat(comparable(key, r[key]))
            start = r.get("scheduled_departure" if scheduled else "departure_time")
            if not present(start):
                return None
            _, proof = elapsed(
                dict(
                    r,
                    minutes=None,
                    departure_time=start,
                    actual_departure_date=None if scheduled else r.get("actual_departure_date"),
                    arrival_time=r[key],
                    arrival_date=None if scheduled else r.get("arrival_date"),
                ),
                ap,
                [],
            )
            return datetime.combine(
                day + timedelta(days=proof["arrival_day_offset"]), clock, zone
            ).astimezone(timezone.utc)

        actual, scheduled = instant(False), instant(True)
        if actual and scheduled:
            diff = (actual - scheduled).total_seconds() / 60
            if abs(diff) < 720 or r.get("arrival_date"):
                return int(diff), True
        elif actual:
            clock = time.fromisoformat(comparable("scheduled_arrival", r["scheduled_arrival"]))
            local = actual.astimezone(zone)
            # Without scheduled departure the nearest local date is an estimate.
            candidates = [
                datetime.combine(local.date() + timedelta(days=i), clock, zone) for i in (-1, 0, 1)
            ]
            nearby = [t for t in candidates if abs((local - t).total_seconds()) < 43200]
            if len(nearby) == 1 and nearby[0].replace(fold=1).utcoffset() == nearby[0].utcoffset():
                return int((actual - nearby[0].astimezone(timezone.utc)).total_seconds() / 60), False
    except (ValueError, TypeError, KeyError):
        pass
    return None, False


def arrival_delay(r, ap):
    # Use observed local clocks independently of the selected duration policy.
    return arrival_delay_detail(r, ap)[0]


def special_events(r, ap, birth, *, concrete_delay=True):
    notes = []
    structured = []
    age = None
    delivery = r.get("delivery") or ""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", delivery) and delivery <= r["date"]:
        age = (date.fromisoformat(r["date"]) - date.fromisoformat(delivery)).days
        if age <= 36:
            notes.append("崭新出厂")
            structured.append({"kind": "aircraft_new", "title": "崭新出厂"})
        if birth and len(birth) == 10 and delivery < birth <= r["date"]:
            notes.append("这架飞机比我还大！👴")
            structured.append({"kind": "aircraft_museum", "title": "这架飞机比我还大！👴"})
    delay, verifiable = arrival_delay_detail(r, ap)
    if delay is not None and delay >= 60:
        dtitle = f"晚到 {delay} 分钟" if concrete_delay and verifiable else "超绝大延误"
        notes.append(dtitle)
        structured.append({"kind": "delay", "title": dtitle})
    return dict(
        special=notes,
        special_items=structured,
        aircraft_age_days=age,
        arrival_delay_minutes=delay,
        arrival_delay_verifiable=verifiable,
    )


_OPT_KEY_EXACT = {
    "年份": "year",
    "来源": "source",
    "页码": "page",
    "匹配文本": "text",
    "日期": "date",
    "出发机场三字码": "departure",
    "到达地": "arrival",
    "航班信息摘要": "flight",
    "选中值": "value",
    "选中值_c": "value_c",
    "popu纬度ion": "population",
}

_OPT_KEY_SUBS = (
    ("航班信息摘要", "flight"),
    ("年份", "year"),
    ("距离", "distance"),
    ("选中值", "value"),
    ("纬度", "lat"),
)


def _normalize_optional_report_keys(obj):
    if isinstance(obj, list):
        return [_normalize_optional_report_keys(x) for x in obj]
    if not isinstance(obj, dict):
        return obj
    out = {}
    for k, v in obj.items():
        nk = str(k)
        if nk in _OPT_KEY_EXACT:
            nk = _OPT_KEY_EXACT[nk]
        else:
            for src, dst in _OPT_KEY_SUBS:
                if src in nk:
                    nk = nk.replace(src, dst)
        out[nk] = _normalize_optional_report_keys(v)
    return out


def load_optional_annual_report(path, year, distance_mode, rows):
    """Validate optional annual-report supplements without expanding required inputs."""
    warnings = []
    if not path:
        return None, {}, warnings
    text = Path(path).read_text("utf-8-sig").strip()
    fenced = re.fullmatch(r"\x60{3}(?:json)?\s*(.*?)\s*\x60{3}", text, re.I | re.S)
    if fenced:
        text = fenced.group(1)
    try:
        raw = json.loads(text)
    except json.JSONDecodeError:
        fixed = text.replace("\u201c", '"').replace("\u201d", '"')
        try:
            raw = json.loads(fixed)
        except json.JSONDecodeError:
            return None, {}, [{"row": None, "reason": "年度盘点 JSON 不完整或格式错误，已跳过补充数据。"}]
    raw = _normalize_optional_report_keys(raw)
    if not isinstance(raw, dict):
        warnings.append({"row": None, "reason": "可选年度报告文件不是 JSON 对象，已忽略。"})
        return None, {}, warnings
    if "year" in raw and raw["year"] != year:
        return None, {}, [{"row": None, "reason": "年度盘点年份不符或未确认，已跳过补充数据。"}]
    accepted = {"source": raw.get("source"), "percentile": None, "max_temp_diff": None, "waiting_record": None, "yoy": None}
    cues = {}

    total_flights = len(rows)
    total_km = sum(r.get("km", 0) for r in rows)

    pct = raw.get("percentile")
    if pct is not None:
        metric = pct.get("metric") if isinstance(pct, dict) else None
        is_distance_metric = isinstance(metric, str) and (
            "里程" in metric or "distance" in metric.lower() or "mileage" in metric.lower()
        )
        cur_km = pct.get("current_distance_km") if isinstance(pct, dict) else None
        km_ok = cur_km is None or (
            isinstance(cur_km, (int, float))
            and not isinstance(cur_km, bool)
            and round(cur_km) == round(total_km)
        )
        val = pct.get("value") if isinstance(pct, dict) else None
        val_ok = isinstance(val, (int, float)) and not isinstance(val, bool) and 0 <= val <= 100
        # A cohort label alone cannot identify a mileage ranking.
        if val_ok and metric in ("超全国用户", "超越全国用户") and isinstance(pct.get("text"), str):
            req = raw.get("flytiReq")
            indicators = req.get("indicators") if isinstance(req, dict) else None
            mileage = indicators.get("flownMileagePercent") if isinstance(indicators, dict) else None
            evidence = re.findall(r"\bflownMileagePercent\s*[:=]?\s*(\d+(?:\.\d+)?)(?![\d.])", pct["text"])
            if (not isinstance(mileage, bool) and mileage == val and len(evidence) == 1
                    and float(evidence[0]) == val and pct.get("population") in (None, "全国用户")):
                metric = "飞行里程"
                is_distance_metric = True
        # Recover an explicitly quoted cohort only when its percentage agrees.
        if val_ok and pct.get("population") is None and isinstance(pct.get("text"), str):
            quoted = re.findall(r"超(?:越|过)?\s*(全国用户|航旅用户|平台用户)\s*(\d+(?:\.\d+)?)\s*[%％]", pct["text"])
            if len(quoted) == 1 and float(quoted[0][1]) == val:
                pct = dict(pct, population=quoted[0][0])
        if (
            isinstance(pct, dict)
            and pct.get("year") == year
            and is_distance_metric
            and isinstance(pct.get("population"), str)
            and pct["population"].strip()
            and val_ok
            and km_ok
        ):
            val_str = f"{val:.2f}".rstrip("0").rstrip(".")
            pop = pct["population"].strip()
            accepted["percentile"] = {
                "year": year,
                "metric": metric.strip(),
                "population": pop,
                "value": val,
                "current_distance_km": cur_km,
                "page": pct.get("page"),
                "text": pct.get("text"),
                "display": f"超越 {val_str}% {pop}",
            }
        else:
            if isinstance(pct, dict) and isinstance(metric, str) and metric.strip() and not is_distance_metric:
                reason = f"可选年度报告百分位指标“{metric.strip()}”不是飞行总里程，已跳过。"
            elif not km_ok:
                reason = "可选年度报告总里程百分位的当年总里程与记录不一致，已跳过。"
            else:
                reason = "可选年度报告总里程百分位缺少口径（年份/总里程指标/比较人群/0-100数值），已跳过。"
            warnings.append({"row": None, "reason": reason})

    def match_unique(entry, label):
        if not isinstance(entry, dict) or not entry.get("date") or not entry.get("flight"):
            warnings.append({"row": None, "reason": f"可选年度报告{label}缺少日期或航班号，已跳过。"})
            return None
        try:
            flt = flight_number(entry["flight"])
        except Exception:
            warnings.append({"row": None, "reason": f"可选年度报告{label}航班号无效，已跳过。"})
            return None
        if any(entry.get(k) is not None and not isinstance(entry[k], str) for k in ("departure", "arrival")):
            warnings.append({"row": None, "reason": f"可选年度报告{label}机场代码无效，已跳过。"})
            return None
        dep = (entry.get("departure") or "").strip().upper() or None
        arr = (entry.get("arrival") or "").strip().upper() or None
        hits = [
            idx
            for idx, r in enumerate(rows)
            if r["date"] == str(entry["date"]).strip()
            and (flight_number(r["f"]) == flt or
                 (r.get("raw_flight") and flight_number(r["raw_flight"]) == flt))
            and (not dep or r["a"] == dep)
            and (not arr or r["b"] == arr)
        ]
        if len(hits) != 1:
            warnings.append({"row": None, "reason": f"可选年度报告{label}无法唯一匹配航段（匹配 {len(hits)} 条），已跳过。"})
            return None
        return hits[0]

    def _short_single_line(text, limit=18):
        if not isinstance(text, str):
            return ""
        first = text.replace("\r", "\n").splitlines()[0].strip() if text.strip() else ""
        return first[:limit].rstrip() if len(first) > limit else first

    mtd = raw.get("max_temp_diff")
    if mtd is not None:
        idx = match_unique(mtd, "最大温差")
        if idx is not None:
            val = mtd.get("value_c")
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                display = f"最大温差 {val:g}℃"
            else:
                display = _short_single_line(mtd.get("text"))
            if display:
                accepted["max_temp_diff"] = {**mtd, "segment": idx + 1, "display": display}
                cues.setdefault(idx, []).append(("max_temp_diff", display))
            else:
                warnings.append({"row": rows[idx]["row"], "reason": "可选年度报告最大温差缺少文案或数值，已跳过。"})

    wr = raw.get("waiting_record")
    if wr is not None:
        idx = match_unique(wr, "候机记录")
        if idx is not None:
            mins = wr.get("minutes")
            if mins is None and isinstance(wr.get("text"), str):
                # Only the lead personal duration, never the comparison sentence.
                lead = re.match(r"^\s*(?:超长待机|最长候机|候机时长)\s*(\d{1,2})h([0-5]?\d)min(?=[。！；，\s]|$)", wr["text"], re.I)
                if lead:
                    mins = int(lead[1]) * 60 + int(lead[2])
                    wr = dict(wr, minutes=mins)
            if isinstance(mins, (int, float)) and not isinstance(mins, bool) and mins > 0:
                mins_i = int(round(mins))
                if mins_i >= 60 and mins_i % 60 == 0:
                    display = f"最长候机 {mins_i // 60} 小时"
                elif mins_i >= 60:
                    display = f"候机 {mins_i // 60}h{mins_i % 60:02d}m"
                else:
                    display = f"最长候机 {mins_i} 分钟"
            else:
                display = _short_single_line(wr.get("text"))
            if display:
                accepted["waiting_record"] = {**wr, "segment": idx + 1, "display": display}
                cues.setdefault(idx, []).append(("waiting_record", display))
            else:
                warnings.append({"row": rows[idx]["row"], "reason": "可选年度报告候机记录缺少原文，已跳过。"})

    yoy = raw.get("yoy")
    if yoy is not None:
        scope_ok = isinstance(yoy, dict) and yoy.get("previous_year") == year - 1 and (
            (yoy.get("scope") == "annual_flights" and yoy.get("distance_source") == distance_mode)
            or (
                isinstance(yoy.get("current_flights"), int)
                and not isinstance(yoy.get("current_flights"), bool)
                and yoy.get("current_flights") == total_flights
                and isinstance(yoy.get("current_distance_km"), (int, float))
                and not isinstance(yoy.get("current_distance_km"), bool)
                and round(yoy.get("current_distance_km")) == round(total_km)
            )
        )
        if scope_ok:
            accepted["yoy"] = yoy
        else:
            warnings.append({"row": None, "reason": "可选年度报告同比口径不匹配（年份/范围/里程来源或总数），已跳过。"})

    return accepted, cues, warnings


def recap_duration(minutes):
    """Both orientations use total hours, regardless of language or number of days."""
    return {"value": f"{minutes / 60:.1f}".removesuffix(".0"), "unit": "小时"}


def plan(args):
    brightness = getattr(args, "globe_brightness", None)
    if brightness is None:
        brightness = 0.55 if getattr(args, "dark_mode", False) else 1.0
    if not 0 <= brightness <= 1:
        raise ValueError("--globe-brightness 必须在 0 到 1 之间")
    base = args.config.resolve().parent if args.config else Path.cwd()
    c = json.loads(args.config.read_text("utf-8-sig")) if args.config else {}
    if not isinstance(c, dict):
        raise ValueError("配置必须为 JSON 对象")
    for key in ("airline_display_names", "airport_display_names", "map_city_names"):
        if not isinstance(c.get(key, {}), dict) or any(
            not isinstance(v, str) or not v.strip() or len(v) > 80 for v in c.get(key, {}).values()
        ):
            raise ValueError(key + " 需要非空短名称映射")
    raw_uid = getattr(args, "user_id", None)
    if raw_uid is None:
        raw_uid = c.get("user_id")
    user_id = None
    if raw_uid is not None:
        if not isinstance(raw_uid, str):
            raise ValueError("user_id 需为不超过 40 字的可打印文本")
        stripped = raw_uid.strip()
        if stripped:
            if len(stripped) > 40 or not stripped.isprintable():
                raise ValueError("user_id 需为不超过 40 字的可打印文本")
            user_id = stripped
    enable_seasons = (not getattr(args, "no_seasons", False)) and c.get("season_mode", "auto") != "off"
    enable_calendar = not getattr(args, "no_calendar", False)
    enable_extra_events = not getattr(args, "no_extra_events", False)
    enable_stories = enable_extra_events and (not getattr(args, "no_stories", False))
    history_complete = bool(c.get("complete_history", False))
    pace = getattr(args, "pace", None) or c.get("pace") or "normal"
    if pace not in PACE_SCALES:
        raise ValueError("pace 需为 compact / normal / relaxed")
    raw_target_dur = getattr(args, "target_duration", None)
    if raw_target_dur is None:
        raw_target_dur = c.get("target_duration")
    target_duration = None
    if raw_target_dur is not None:
        if isinstance(raw_target_dur, bool) or not isinstance(raw_target_dur, (int, float)) or not isfinite(raw_target_dur) or raw_target_dur <= 0:
            raise ValueError("target_duration 需为大于 0 的有限秒数")
        target_duration = float(raw_target_dur)
    calendar = airport_calendar(args.year, c)
    raw, info = read_flights(args.input, c.get("column_map"))
    selected = []
    other_year_rows = []
    for row in raw:
        day = row.get("date") or ""
        if re.match(r"^\d{4}", day) and int(day[:4]) != args.year:
            other_year_rows.append(row)
            continue
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            raise ValueError(f"行 {row['row']} 缺少完整飞行日期")
        date.fromisoformat(day)
        selected.append(row)
    if not selected:
        raise ValueError(f"{args.year} 年没有可用航段")
    # Build a read-only cross-year history index without affecting annual stats/rankings
    history_index = []
    if other_year_rows:
        try:
            hist_reg_cat, hist_aliases = catalog(c)
        except Exception:
            hist_reg_cat, hist_aliases = {}, {}
        def historical_site(code, day):
            for event in calendar["events"]:
                if event["iata"] == code and (day >= event["date"]) == (event["kind"] == "open"):
                    return code + "-" + event["kind"]
            return code

        for hr in other_year_rows:
            hday = hr.get("date") or ""
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", hday):
                continue
            try:
                ha = resolve_airport(hr["departure"], hist_aliases, hist_reg_cat)
                hb = resolve_airport(hr["arrival"], hist_aliases, hist_reg_cat)
            except Exception:
                continue
            h_reg = (hr.get("registration") or "").strip().upper() or None
            h_msn = str(hr.get("msn") or "").strip() or None
            h_km = 0
            try:
                h_km = int(round(float(hr.get("distance") or 0)))
            except (ValueError, TypeError):
                h_km = 0
            arrival_day = hr.get("arrival_date") or hday

            history_index.append(
                {
                    "date": hday,
                    "flight": str(hr.get("flight") or "").strip().upper(),
                    "a": ha,
                    "b": hb,
                    "arrival_date": arrival_day,
                    "a_site": historical_site(ha, hday),
                    "b_site": historical_site(hb, arrival_day),
                    "registration": h_reg,
                    "msn": h_msn,
                    "model": hr.get("model") or "未记录",
                    "km": max(0, h_km),
                }
            )
    if args.duration_source == "clocks":
        for r in selected:
            r["minutes"] = None
        c["duration_policy"] = "actual-only"
    if c.get("duration_policy", "actual-then-scheduled") not in (
        "actual-only",
        "actual-then-scheduled",
        "complete",
    ):
        raise ValueError("时长策略无效")
    for field in ("infer_airline_from_flight_number", "flight_numbers_are_operating"):
        if field in c and not isinstance(c[field], bool):
            raise ValueError(field + " 需为真假值")
    adapt(selected, c)
    carriers = apply_carriers(selected, c)
    if any(v.get("codeshare") and not v.get("operating_flight") for v in carriers):
        raise ValueError("请先通过报告预检确认共享航班的实际承运航司及主航班号")
    apply_aircraft_details(selected, c)
    mode = args.distance_source or c.get("distance_source", "export")
    if mode not in ("export", "tpm", "export-then-tpm"):
        raise ValueError("里程来源无效")
    cache = args.tpm_cache or (base / c["tpm_cache"] if c.get("tpm_cache") else None)
    if args.online_tpm and not cache:
        raise ValueError("在线 TPM 需要 --tpm-cache")
    if cache and (
        cache.resolve() == args.input.resolve() or args.config and cache.resolve() == args.config.resolve()
    ):
        raise ValueError("TPM 缓存路径与输入文件冲突")
    weather_cache = getattr(args, "weather_cache", None) or (
        base / c["weather_cache"] if c.get("weather_cache") else None
    )
    online_weather = bool(getattr(args, "online_weather", False))
    if online_weather and not weather_cache:
        raise ValueError("在线历史天气需要 --weather-cache")
    if weather_cache and (
        weather_cache.resolve() == args.input.resolve()
        or args.config
        and weather_cache.resolve() == args.config.resolve()
    ):
        raise ValueError("历史天气缓存路径与输入文件冲突")
    data = adapt(selected, c)
    ap = data["airports"]
    updates = Path(__file__).resolve().parents[1] / "assets/data/video_alliance_updates.json"
    supplemental = json.loads(updates.read_text("utf-8-sig"))
    data["alliance_memberships"] = supplemental + c.get("alliance_memberships", [])
    alliances = alliance_stats(data)
    alliances["supplements"] = data["alliance_memberships"]
    rows = []
    for r, seg, group in zip(selected, data["duration"]["segments"], alliances["segments"], strict=True):
        a, b = r["_dep"], r["_arr"]
        if a == b:
            raise ValueError(f"行 {r['row']} 同机场航段没有可绘制的航线")
        name = r["carrier"]
        model = r["model"] or "未记录"
        reg = (r.get("registration") or "").strip().upper() or None
        reg_raw = (r.get("registration_raw") or "").strip() or None
        msn_val = str(r.get("msn") or "").strip() or None
        rows.append(
            dict(
                row=r["row"],
                scheduled_date=r["date"],
                f=r["operating_flight"] or r["flight"],
                raw_flight=str(r.get("flight") or "").strip().upper(),
                a=a,
                b=b,
                dep=ap[a]["cn"],
                arr=ap[b]["cn"],
                airline=name,
                model=model,
                name=SHORT.get(model, model),
                group=group["alliance"],
                registration=reg,
                registration_raw=reg_raw,
                msn=msn_val,
                codeshare_unverified=bool(r.get("codeshare") is None and r.get("marketing") and r.get("carrier") == r.get("marketing") and not r.get("operating_flight")),
                **special_events(r, ap, args.birthday, concrete_delay=enable_extra_events),
                **flight_time(r, ap, seg, args.duration_source == "clocks"),
            )
        )
    mileage = apply_mileage(selected, mode, cache, args.online_tpm, c.get("city_codes"))
    for r, original in zip(rows, selected, strict=True):
        r["km"] = original["distance_km"]
        if r["km"] > 10**8:
            raise ValueError("单段里程超出渲染容量，请核对单位")
        for key in ("f", "name", "dep", "arr", "airline"):
            if not isinstance(r[key], str) or len(r[key]) > 120 or not r[key].isprintable():
                raise ValueError(f"行 {r['row']} 的 {key} 文本无效")
        if r["km"] <= 0:
            raise ValueError(f"行 {r['row']} 单段里程必须为正")
    rows.sort(key=lambda r: r["start"])
    for r in rows:
        if (r["departure_delay_minutes"] or 0) > 720:
            info["warnings"].append(dict(row=r["row"], reason="起飞延误超过12小时，请核验实际起飞日期。"))
        if r["provided_arrival_date"] and r["provided_arrival_date"] != r["arrival_date"]:
            info["warnings"].append(dict(row=r["row"], reason="输入到达日期与按时长推算的当地到达日期不一致，请核对跨日和时区。"))
        if r["provided_arrival"] and r["provided_arrival"][:5] != r["landing"][:5]:
            info["warnings"].append(dict(row=r["row"], reason="输入降落时间与起飞时刻加时长不一致，画面按时长推算。检查时区和跨日日期。"))
    loc = {k: [float(v["lon"]), float(v["lat"])] for k, v in ap.items()}
    if any(not (-180 <= a <= 180 and -90 <= b <= 90) for a, b in loc.values()):
        raise ValueError("机场坐标无效")
    loc = airport_cues(rows, calendar, loc)
    map_labels(rows, calendar, c)
    mode_camera = getattr(args, "camera", "auto")
    show_cities = getattr(args, "city_labels", None)
    for row in rows:
        strength = auto_follow_strength(row["km"]) if mode_camera == "auto" else float(mode_camera == "follow")
        row["follow_strength"] = strength
        row["camera"] = "follow" if strength > 0 else "overview"
        row["city_labels"] = (row["camera"] == "follow") if show_cities is None else show_cities
    for r in rows:
        for code, day in r.get("planned_transfers", {}).items():
            info["warnings"].append(dict(row=r["row"], reason=f"{code} 按计划转场日期 {day} 匹配，请核实实际转场时间。"))
    if args.year == 2026:
        oz = next(
            (
                r
                for r in reversed(rows)
                if r["airline"] in ("韩亚航空", "韩亚", "Asiana Airlines", "OZ")
                or c.get("airline_codes", {}).get(r["airline"]) == "OZ"
            ),
            None,
        )
        if oz:
            oz["special"].append("再见韩亚👋")
            oz.setdefault("special_items", []).append({"kind": "farewell", "title": "再见韩亚👋"})
    reg_available = sum(1 for r in rows if r.get("registration"))
    registration_coverage = {
        "total": len(rows),
        "available": reg_available,
        "missing_or_unverifiable": len(rows) - reg_available,
        "normalization_failed": 0,
        "notice": "未取得飞机注册号，本次跳过同机重逢" if reg_available == 0 else None,
    }
    birth_mmdd = args.birthday[-5:] if args.birthday else None
    weather_audit, weather_cues, weather_warnings = apply_weather(
        rows, ap, loc, weather_cache, online_weather
    )
    info["warnings"].extend(weather_warnings)
    opt_report, opt_cues, opt_warnings = load_optional_annual_report(
        getattr(args, "annual_report", None), args.year, mode, rows
    )
    info["warnings"].extend(opt_warnings)
    has_international = any(
        ap[r["a"]]["country"] != "CN" or ap[r["b"]]["country"] != "CN" for r in rows
    )
    merged_cues = {}
    if weather_cues:
        for idx, items in weather_cues.items():
            merged_cues.setdefault(idx, []).extend(items)
        if opt_report and opt_report.get("max_temp_diff"):
            info["warnings"].append(
                {"row": None, "reason": "已使用全球历史气象最大温差，替代年度盘点中的国内温差彩蛋。"}
            )
    for idx, items in opt_cues.items():
        for kind, title in items:
            if kind == "max_temp_diff":
                if weather_cues:
                    continue
                if has_international and title.startswith("最大温差 "):
                    title = "国内" + title
                    if opt_report and opt_report.get("max_temp_diff"):
                        opt_report["max_temp_diff"]["display"] = title
                        opt_report["max_temp_diff"]["scope"] = "domestic_cn"
            merged_cues.setdefault(idx, []).append((kind, title))

    # Stage 1: Estimate baseline segment starts without long stories, then freeze event selection
    base_starts, _, _, _, _ = _build_scaled_timeline(
        rows,
        birth_mmdd,
        loc,
        ap,
        c,
        args.year,
        enable_seasons=enable_seasons,
        enable_calendar=enable_calendar,
        scale=PACE_SCALES[pace],
    )
    selection = select_plan_events(
        rows,
        birth=birth_mmdd,
        year=args.year,
        optional_cues=merged_cues if enable_extra_events else {},
        history_index=history_index,
        history_complete=history_complete,
        registration_coverage=registration_coverage,
        enable_extra_events=enable_extra_events,
        enable_stories=enable_stories,
        approx_starts=base_starts,
        fps=FPS,
    )
    frozen_by_seg = selection["by_segment"]
    extra_events = selection["extra_events"]
    stories_audit = selection["stories"]

    # Stage 2: Solve timeline on the frozen selection, re-solving only if postcheck drops a conflicting story
    cal_data = calendar_summary(rows, args.year)
    for _ in range(8):
        starts, events, hist, tl = build_timeline(
            rows,
            birth_mmdd,
            loc,
            ap,
            c,
            args.year,
            enable_seasons=enable_seasons,
            enable_calendar=enable_calendar,
            pace=pace,
            target_duration=target_duration,
            frozen_events=frozen_by_seg,
        )
        drop_id, drop_reason = postcheck_schedule(events, starts, stories_audit, fps=FPS)
        if not drop_id:
            break
        for seg_idx, items in frozen_by_seg.items():
            kept_items = [it for it in items if it.get("id") != drop_id]
            if len(kept_items) != len(items):
                dropped_item = next(it for it in items if it.get("id") == drop_id)
                frozen_by_seg[seg_idx] = kept_items
                stories_audit["selected"] = [s for s in stories_audit["selected"] if s["id"] != drop_id]
                stories_audit["skipped"].append(
                    {
                        "id": drop_id,
                        "kind": dropped_item.get("kind"),
                        "group": dropped_item.get("group"),
                        "segment": seg_idx + 1,
                        "title": dropped_item.get("title"),
                        "score": dropped_item.get("score"),
                        "reason": drop_reason,
                    }
                )
                break
    dur_info = tl["duration"]
    if dur_info["clamped_to_min_readable"]:
        save_opts = []
        if enable_calendar:
            save_opts.append("--no-calendar")
        if enable_seasons:
            save_opts.append("--no-seasons")
        hint = ""
        if save_opts:
            no_both = _build_scaled_timeline(
                rows, birth_mmdd, loc, ap, c, args.year,
                enable_seasons=False, enable_calendar=False, scale=0.0,
            )[3]["total_frames"]
            saved_s = max(0.0, (tl["total_frames"] - no_both) / FPS)
            if saved_s >= 0.5:
                hint = f"可配合 {' / '.join(save_opts)} 再省约 {saved_s:.1f} 秒。"
            else:
                hint = f"可配合 {' / '.join(save_opts)} 进一步缩短。"
        info["warnings"].append(
            {
                "row": None,
                "reason": (
                    f"目标时长 {dur_info['target_duration']:.1f} 秒低于当前航段数的最短可读下限"
                    f"（约 {dur_info['min_readable_duration_seconds']:.1f} 秒），已按最短可读时长兜底。{hint}"
                ),
            }
        )
    top_airports = winners(code for r in rows for code in (r["a"], r["b"]))
    tops = [winners(r[key] for r in rows) for key in ["airline", "model"]] + [
        winners((r["a"], r["b"]) for r in rows),
        top_airports,
    ]
    distance = sum(r["km"] for r in rows)
    city_codes = {
        **CITIES,
        "STN": "LON",
        "SEN": "LON",
        "LTN": "LON",
        "BVA": "PAR",
        "FCO": "ROM",
        "CIA": "ROM",
        "MXP": "MIL",
        "LIN": "MIL",
        "BGY": "MIL",
        "IST": "IST",
        "SAW": "IST",
        "TSA": "TPE",
        "SZB": "KUL",
        "ORD": "CHI",
        "MDW": "CHI",
        "OKD": "SPK",
        "AVV": "MEL",
        **(c.get("city_codes") or {}),
    }
    total_minutes = sum(r["minutes"] for r in rows)
    audit = dict(
        countries=len({v["country"] for v in ap.values()}),
        cities=len({city_codes.get(code, code) for code in ap}),
        comparison=distance_comparison(distance),
        duration_source=args.duration_source,
        year=args.year,
        user_id=user_id,
        departure_city=rows[0]["departure_city"],
        source=mode,
        flights=len(rows),
        distance_km=distance,
        minutes=total_minutes,
        recap_duration=recap_duration(total_minutes),
        airports=len(loc),
        types=rows[-1]["types"],
        carriers=rows[-1]["carriers"],
        top_airlines=tops[0],
        top_models=tops[1],
        aircraft_awards=aircraft_awards(rows),
        top_routes=tops[2],
        top_airports=tops[3],
        tie_policy="并列全部记入核验，片尾显示最早出现的一项并标注并列",
        mileage=mileage,
        operators=carriers,
        alliance=alliances,
        warnings=info["warnings"],
        segments=rows,
        events=[
            dict(
                flight=rows[i]["f"],
                segment=i + 1,
                second=round((starts[i] + cue["trigger"]) / FPS, 3),
                title=cue["title"],
            )
            for i, cs in events.items()
            for cue in cs
        ],
        seasons=tl["seasons"],
        calendar=cal_data,
        extra_events=extra_events,
        stories=stories_audit,
        registration_coverage=registration_coverage,
        weather=weather_audit,
        optional_report=opt_report,
        timeline=tl,
        fps=FPS,
        frames=tl["total_frames"],
        duration_seconds=dur_info["duration_seconds"],
        min_readable_duration_seconds=dur_info["min_readable_duration_seconds"],
        pace=dur_info["pace"],
        target_duration=dur_info["target_duration"],
        clamped_to_min_readable=dur_info["clamped_to_min_readable"],
        duration_scale=dur_info["scale"],
        camera=mode_camera,
        follow_segments=[i + 1 for i, row in enumerate(rows) if row["camera"] == "follow"],
        city_label_segments=[i + 1 for i, row in enumerate(rows) if row["city_labels"]],
        globe_brightness=brightness,
        orientation=getattr(args, "orientation", "landscape"),
        resolution=video_size(args),
    )
    for r, start in zip(rows, starts):
        r["video_second"] = round(start / FPS, 3)
    return dict(
        rows=rows,
        loc=loc,
        starts=starts,
        events=events,
        hist=hist,
        tops=tops,
        timeline=tl,
        calendar=cal_data,
        audit=audit,
        config=c,
        base=base,
    )
