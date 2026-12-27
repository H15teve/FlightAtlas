"""Render one independent orthographic flight scene in a 1280x720 logical viewport."""
import ctypes as ct
import bisect, calendar, json
from datetime import datetime, timedelta
from functools import lru_cache
from math import sin, cos, pi, radians, degrees, acos, asin, atan2, exp, log, log2
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from models import SHORT, CODE_FAMILY, GENERIC_FAMILY
from video_fonts import EVENT_ICONS, face, make_label
from video_reels import roll as draw_reel
from video_plan import FPS, intro_timeline, FULL, LAND, ease, progress, route, segment_camera_base, segment_camera_state

OUTRO_TITLE_SIZE = 46


def ink_bounds(sprite):
    """Left, right and bottom of light text in 3x pixels, excluding its shadow."""
    y, x = np.nonzero((sprite[:, :, 0] > 110) & (sprite[:, :, 3] >= 128))
    return int(x.min()), int(x.max()) + 1, int(y.max()) + 1


def route_callout_parts(fit, title, route_text, count, airports, portrait):
    """Anchor the visible glyphs after fitting, independent of font padding."""
    gray, gold = "#b7cede", "#ffcc79"
    parts = []

    def place(text, size, color, bold, width, x, bottom, anchor):
        sprite = fit(text, size, color, bold, True, width)
        left, right, base = ink_bounds(sprite)
        offset = {"l": left, "m": round((left + right) / 2), "r": right}[anchor]
        parts.append((sprite, x - offset / 3, bottom - base / 3))
        return (right - left) / 3

    def place_count(size, right, bottom):
        # The Chinese unit descends below the digits in some CJK fonts.
        unit = place("次", size, gold, True, size + 12, right, bottom, "r")
        gap = round(size * 0.34)
        digits = place(str(count), size, gold, True, 142 - size - gap, right - unit - gap, bottom, "r")
        return unit + gap + digits

    if portrait:
        place(title, 19, gray, True, 168, 61, 1182, "l")
        place(route_text, 35, "#fffaf3", True, 230, 360, 1182, "m")
        place_count(32, 656, 1182)
        place(airports, 18, gray, False, 578, 360, 1219, "m")
    else:
        place(title, 16, gray, False, 360, 1220, 18, "r")
        count_width = place_count(23, 1220, 54)
        place(route_text, 26, "#fffaf3", True, 230, 1220 - count_width - 18, 54, "r")
        place(airports, 15, gray, False, 360, 1220, 81, "r")
    return parts


def vec(lon, lat):
    a, b = radians(lon), radians(lat)
    return (cos(a) * cos(b), sin(a) * cos(b), sin(b))


def dot(u, v):
    return sum(a * b for a, b in zip(u, v))


def cross(u, v):
    return tuple(u[i - 2] * v[i - 1] - u[i - 1] * v[i - 2] for i in range(3))


def mix(a, b, x):
    return a + (b - a) * x


def _project_3d(arr, matrix, cx, cy):
    """Pure elementwise 3x3 affine projection (avoids BLAS matmul crashes in restricted sandboxes)."""
    out = np.empty_like(arr, dtype=np.float64)
    out[..., 0] = arr[..., 0] * matrix[0, 0] + arr[..., 1] * matrix[1, 0] + arr[..., 2] * matrix[2, 0] + cx
    out[..., 1] = arr[..., 0] * matrix[0, 1] + arr[..., 1] * matrix[1, 1] + arr[..., 2] * matrix[2, 1] + cy
    out[..., 2] = arr[..., 0] * matrix[0, 2] + arr[..., 1] * matrix[1, 2] + arr[..., 2] * matrix[2, 2]
    return out


def sun_lonlat(dt):
    h = dt.hour + dt.minute / 60 + dt.second / 3600 + dt.microsecond / 3.6e9
    g = 2 * pi / (366 if calendar.isleap(dt.year) else 365) * (dt.timetuple().tm_yday - 1 + (h - 12) / 24)
    e = 229.18 * (
        0.000075 + 0.001868 * cos(g) - 0.032077 * sin(g) - 0.014615 * cos(2 * g) - 0.040849 * sin(2 * g)
    )
    dec = (
        0.006918
        - 0.399912 * cos(g)
        + 0.070257 * sin(g)
        - 0.006758 * cos(2 * g)
        + 0.000907 * sin(2 * g)
        - 0.002697 * cos(3 * g)
        + 0.00148 * sin(3 * g)
    )
    return 180 - 15 * h - e / 4, degrees(dec)


def sun(dt):
    return vec(*sun_lonlat(dt))


def sun_transition(t_a, t_b, u):
    """Advance solar vector strictly westward (east-to-west terminator sweep) from t_a to t_b."""
    u = min(1.0, max(0.0, float(u)))
    lon_a, dec_a = sun_lonlat(t_a)
    lon_b, dec_b = sun_lonlat(t_b)
    west_deg = (lon_a - lon_b) % 360.0
    elapsed_h = (t_b - t_a).total_seconds() / 3600.0
    if west_deg > 360.0 - 1e-6 or west_deg < 1e-6:
        west_deg = 360.0 if elapsed_h >= 12.0 else 0.0
    dec = max(-89.9, min(89.9, mix(dec_a, dec_b, u)))
    v = np.array(vec(lon_a - west_deg * u, dec), dtype=np.float64)
    norm = float((v[0] * v[0] + v[1] * v[1] + v[2] * v[2]) ** 0.5)
    if norm < 1e-9:
        return np.array(sun(t_a), dtype=np.float64)
    return v / norm


def staged_swap_opacities(k, total, f_out=5, f_gap=2, f_in=6):
    """Return mutually-exclusive (old_op, new_op) for non-overlapping text swaps.

    Guarantees old_op * new_op == 0.0 on every frame across compact/normal/relaxed paces.
    """
    total = max(6, int(total))
    need_enter = f_out + f_gap + f_in
    if total < need_enter * 2 + 2:
        sc = max(0.35, total / max(1, need_enter * 2 + 2))
        f_out = max(2, round(f_out * sc))
        f_gap = max(1, round(f_gap * sc))
        f_in = max(2, round(f_in * sc))
    enter_out_end = f_out
    enter_gap_end = enter_out_end + f_gap
    enter_in_end = enter_gap_end + f_in

    exit_in_start = total - f_out
    exit_gap_start = exit_in_start - f_gap
    exit_out_start = exit_gap_start - f_in

    if k < enter_out_end:
        return ease((enter_out_end - k) / max(1, f_out)), 0.0
    if k < enter_gap_end:
        return 0.0, 0.0
    if k < enter_in_end:
        return 0.0, ease((k - enter_gap_end) / max(1, f_in))
    if k < exit_out_start:
        return 0.0, 1.0
    if k < exit_gap_start:
        return 0.0, ease((exit_gap_start - k) / max(1, f_in))
    if k < exit_in_start:
        return 0.0, 0.0
    return ease((k - exit_in_start) / max(1, f_out)), 0.0


def interpolate(a, b, u):
    # Angles cross the date line along the short arc.
    target = b.copy()
    target[0] = a[0] + (b[0] - a[0] + 180) % 360 - 180
    return mix(a, target, u)


def landing_intensity(age, duration=24):
    """Flash at touchdown, then decay over duration frames (default 0.8s at 30 fps)."""
    if age < 0:
        return 0.0
    rise = max(1, round(2 * duration / 24))
    decay = max(1, duration - rise)
    return (0.65 + 0.35 * ease(age / rise)) * (1 - ease((age - rise) / decay))


def intro_camera(close, departure, t, portrait, canvas_w, canvas_h):
    """Drift over the Pacific, then integrate two smooth velocity ramps into the first takeoff."""

    start = datetime(2026, 1, 1, 5, 8, tzinfo=departure.tzinfo)
    lon = 214.0
    lat = -5
    dv = np.array(sun(start))
    axis = np.array(vec(lon, lat))
    east0 = np.array(vec(lon + 90, 0))
    bank = degrees(atan2(-dot(dv, np.cross(axis, east0)), -dot(dv, east0)))
    radius = canvas_w * (0.81 if portrait else 0.458)

    def smooth(x):
        x = max(0, min(1, x))
        return x * x * x * (10 + x * (-15 + 6 * x))

    def ramp_area(x, length):
        q = max(0, min(1, x / length))
        return length * q**3 * (1 - 0.5 * q) + max(0, x - length)

    drift = 2.4
    begin, peak, end = 3.65, 5.08, 6.96
    distance = (lon - close[0] + 180) % 360 - 180
    signed = max(-drift, min(drift, distance / 8.0))
    speed = (2 * (distance - signed * begin) - signed * (peak - begin)) / (end - begin)
    moved = (
        signed * t
        + (speed - signed) * ramp_area(t - begin, peak - begin)
        - speed * ramp_area(t - peak, end - peak)
    )
    wide = np.array([lon, lat, 0, radius, bank * 0.72, radius + 0.053 * canvas_w, canvas_h * 0.50])
    u = smooth((t - 3.93) / 3.27)
    zoom = smooth((t - 4.35) / 2.85)
    cam = interpolate(wide, close, u)
    cam[0] = (lon - moved + 180) % 360 - 180
    cam[3] = exp(mix(log(radius), log(close[3]), zoom))
    solar_u = smooth((t - 4.48) / 2.72)
    return cam, sun_transition(start, departure, solar_u)


def make_scene(plan, lib, textures, fonts, sprites, use_gpu=False, airport_photo=None):
    buf = ct.create_string_buffer(3840 * 2160 * 3)
    lib.path.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_int, ct.c_int, ct.c_float, ct.c_float, ct.c_float]
    rows, loc, starts, events, hist, tops, audit = [
        plan[k] for k in ("rows", "loc", "starts", "events", "hist", "tops", "audit")
    ]
    portrait = audit.get("orientation") == "portrait"
    canvas_w, canvas_h = (720, 1280) if portrait else (1280, 720)
    tl = plan.get("timeline")
    if tl is None:
        outro_start = starts[-1]
        tl = {
            "intro": intro_timeline(),
            "segments": [
                {
                    "index": idx,
                    "start": starts[idx],
                    "end": starts[idx + 1],
                    "landing_frame": starts[idx] + rows[idx]["landing_frame"],
                    "gap_after": 0,
                }
                for idx in range(len(rows))
            ],
            "transitions": [
                {
                    "from_segment": idx,
                    "to_segment": idx + 1,
                    "kind": "normal",
                    "blend_start": starts[idx] - 11,
                    "blend_end": starts[idx] + 10,
                    "gap_start": starts[idx],
                    "gap_end": starts[idx],
                }
                for idx in range(1, len(rows))
            ],
            "outro": {
                "start": outro_start,
                "awards_cam": [outro_start, outro_start + 46],
                "route_dim": [outro_start + 12, outro_start + 36],
                "awards": [outro_start + 28, outro_start + 192],
                "pullback": [outro_start + 176, outro_start + 228],
                "route_restore": [outro_start + 186, outro_start + 216],
                "calendar": {"enabled": False, "start": outro_start + 212, "end": outro_start + 212},
                "recap": {"start": outro_start + 212, "settled": outro_start + 246},
                "freeze": {"start": outro_start + 246, "end": outro_start + 396},
            },
            "total_frames": outro_start + 396,
        }
    seg_tl = tl["segments"]
    trans_tl = tl["transitions"]
    trans_by_to = {tr["to_segment"] - 1: tr for tr in trans_tl}
    outro_tl = tl["outro"]
    cal_tl = outro_tl["calendar"]
    timing = tl.get("timing") or {}
    ring_frames = int(timing.get("ring_frames", 18))
    flash_frames = int(timing.get("flash_frames", 24))
    cal_data = plan.get("calendar") or audit.get("calendar")
    year = audit["year"]
    user_id = audit.get("user_id")
    intro_end = tl["intro"]["end"]
    last = len(rows) - 1
    colors = {
        "星空联盟": "#e1e4e8",
        "天合联盟": "#4a82ff",
        "寰宇一家": "#8663ec",
        "未加入三大联盟": "#ffc04c",
        "归属待核验": "#859099",
    }
    full = {**FULL, **plan["config"].get("airline_display_names", {})}
    cities = {"KTI": "金边德崇", **plan["config"].get("airport_display_names", {})}
    source = {"export": "累计里程", "tpm": "TPM", "export-then-tpm": "累计里程"}[audit["source"]]
    pts = {k: np.array(vec(*v)) for k, v in loc.items()}
    paths = []
    times = []
    cams = []
    route_last_completed = tl.get("route_last_completed")
    for i, r in enumerate(rows):
        a, b = (pts[k] for k in route(r))
        theta = acos(np.clip(dot(a, b), -1, 1))
        t = np.linspace(0, 1, 151)[:, None]
        if abs(sin(theta)) < 1e-7:
            raise ValueError("机场坐标重合或正好对跖，无法确定航线")
        arc = (np.sin(theta * (1 - t)) * a + np.sin(theta * t) * b) / sin(theta)
        h = min(0.105, theta * 0.13)
        side = 0.15
        paths.append(arc * (1 + h * np.sin(pi * t)) + np.cross(a, b) * side * np.sin(pi * t))
        cams.append(np.array(segment_camera_base(r, loc, i), dtype=float))
        times.append(datetime.fromisoformat(r["start"]))
    paths = np.array(paths)
    top_air, top_model, top_pair = tops[0][0], tops[1][0], tops[2][0]
    if len(tops) >= 4 and tops[3]:
        top_ap_list = tops[3]
    else:
        top_ap_list = [(top_pair[0][0], top_pair[1])]
    top_ap = top_ap_list[0]
    airport_names = {}
    for row_item in rows:
        airport_names.setdefault(row_item["a"], cities.get(row_item["a"], row_item["dep"]))
        airport_names.setdefault(row_item["b"], cities.get(row_item["b"], row_item["arr"]))
    feature = next(i for i, r in enumerate(rows) if (r["a"], r["b"]) == top_pair[0])
    view = cams[feature].copy()
    view[2] = min(view[2], 20)
    view[3] *= 0.77
    view[4:] = [0, 904, 350]
    if portrait:
        view[3] *= 0.78
        view[5:] = [360, 900]
    best = rows[feature]
    city = {best[k]: cities.get(best[k], best[v]) for k, v in [("a", "dep"), ("b", "arr")]}
    center = np.mean(list(pts.values()), axis=0)
    focus = degrees(atan2(center[1], center[0]))
    lib.paste.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_int, ct.c_int, ct.c_float, ct.c_float, ct.c_float]

    @lru_cache(100)
    def font(n, b):
        if b == 2:
            return face("orbitron", n)
        return ImageFont.truetype(fonts[int(b)], n)

    label = make_label(fonts, year)

    @lru_cache(256)
    def time_row_sprite(date_str, takeoff, dep_tz, arr_clock, arr_shift, arr_tz, estimated):
        ft_date = face("jetbrainsmono", 96)
        ft_time = face("jetbrainsmono", 96, 500)
        ft_tz = face("jetbrainsmono", 72, 500)
        ft_sup = face("jetbrainsmono", 69)
        date_c = "#ffb65c"
        time_c = "#edf3fa"
        tz_c = "#8fa9c4"
        shift_c = "#ff9f5a" if arr_shift.startswith("+") else "#6be5c8"

        parts = [
            (date_str, ft_date, date_c, 0, 66),
            (takeoff, ft_time, time_c, 0, 24 if dep_tz else 32),
        ]
        if dep_tz:
            parts.append((dep_tz, ft_tz, tz_c, 0, 32))
        parts.append(("→", ft_time, time_c, 0, 32))
        if estimated:
            parts.append(("约", font(96, False), time_c, 0, 18))
        parts.append((arr_clock, ft_time, time_c, 0, 10 if arr_shift else (24 if arr_tz else 0)))
        if arr_shift:
            parts.append((arr_shift, ft_sup, shift_c, -32, 24 if arr_tz else 0))
        if arr_tz:
            parts.append((arr_tz, ft_tz, tz_c, 0, 0))

        # Measure full span at 6x using shared baseline
        x_cur = 24
        top_min, bot_max = 0, 0
        placed = []
        for text, ft, color, dy, gap in parts:
            if not text:
                x_cur += gap
                continue
            bbox = ft.getbbox(text, anchor="ls")
            top_min = min(top_min, bbox[1] + dy)
            bot_max = max(bot_max, bbox[3] + dy)
            placed.append((x_cur, dy, text, ft, color))
            x_cur += max(0, bbox[2] - bbox[0]) + gap
        width = x_cur + 24
        height = (bot_max - top_min) + 52
        baseline = 20 - top_min
        sh = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        sd = ImageDraw.Draw(sh)
        for px, dy, text, ft, _ in placed:
            sd.text((px, baseline + dy + 6), text, (3, 9, 18, 220), ft, anchor="ls")
        sh = sh.filter(ImageFilter.GaussianBlur(5))
        fg = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        fd = ImageDraw.Draw(fg)
        for px, dy, text, ft, color in placed:
            fd.text((px, baseline + dy), text, color, ft, anchor="ls")
        img = Image.alpha_composite(sh, fg)
        out = img.resize((img.width // 2, img.height // 2), Image.Resampling.LANCZOS)
        limit = 470 * 3
        if out.width > limit:
            out = out.resize((limit, max(1, round(out.height * limit / out.width))), Image.Resampling.LANCZOS)
        return np.ascontiguousarray(out)

    @lru_cache(1024)
    def fitted_label(s, n, c, b, shadow, width):
        a = label(s, n, c, b, False, shadow)
        limit = width * 3
        if a.shape[1] > limit:
            a = np.ascontiguousarray(
                Image.fromarray(a).resize(
                    (limit, max(1, round(a.shape[0] * limit / a.shape[1]))), Image.Resampling.LANCZOS
                )
            )
        return a

    @lru_cache(16)
    def counter_atlas(n, c, b, extra_tokens=()):
        """Pre-render counter digits and fixed unit tokens once at 6x with matching shadow/baseline."""
        ft = face("orbitron", n * 6) if b else face("jetbrainsmono", n * 6, 500)
        dy = max(4, min(11, round(n * 0.36)))
        blur = max(3, min(9, round(n * 0.30)))
        ref_l, ref_t, _, _ = ft.getbbox("0", anchor="lt")
        base_y = 20 - ref_t
        pad_x = 24
        # Measure baseline offset matching label(..., anchor="lt")
        _, ref_s_top, _, _ = ft.getbbox("0", anchor="ls")
        y_shift = (ref_t - ref_s_top)
        tokens = list("0123456789, ") + list(extra_tokens)
        # Shared vertical bounds across all tokens so baseline aligns identically
        top_min, bot_max = 0, 0
        for tok in tokens:
            bb = ft.getbbox(tok, anchor="ls")
            top_min = min(top_min, bb[1])
            bot_max = max(bot_max, bb[3])
        # Anchor top of canvas consistently with label()
        ls_baseline = 20 - ref_s_top
        pad_top = max(0, (-top_min) - (ls_baseline - 20))
        baseline = ls_baseline + pad_top
        h_6x = max(bot_max - top_min + 54, baseline + bot_max + 34)
        sprites_map = {}
        adv_map = {}
        digit_width = max(ft.getlength(num) for num in "0123456789") / 6
        for tok in tokens:
            adv_6x = ft.getlength(tok)
            adv_map[tok] = digit_width if tok.isdigit() else adv_6x / 6.0
            bb = ft.getbbox(tok, anchor="ls")
            if tok == " " or bb[2] <= bb[0]:
                sprites_map[tok] = None
                continue
            w_6x = int(max(1, bb[2] - bb[0])) + pad_x * 2
            draw_x = pad_x - bb[0]
            sh = Image.new("RGBA", (w_6x, h_6x), (0, 0, 0, 0))
            ImageDraw.Draw(sh).text((draw_x, baseline + dy), tok, (3, 9, 18, 220), ft, anchor="ls")
            sh = sh.filter(ImageFilter.GaussianBlur(blur))
            fg = Image.new("RGBA", (w_6x, h_6x), (0, 0, 0, 0))
            ImageDraw.Draw(fg).text((draw_x, baseline), tok, c, ft, anchor="ls")
            im = Image.alpha_composite(sh, fg)
            arr = np.ascontiguousarray(im.resize((im.width // 2, im.height // 2), Image.Resampling.LANCZOS))
            # Record horizontal offset from glyph origin to sprite left edge in 1x logical units
            sprites_map[tok] = (arr, (bb[0] - pad_x) / 6.0 + (adv_map[tok] - adv_6x / 6) / 2)
        # Vertical offset from label()'s top-left y in 1x logical units
        top_offset = -pad_top / 6.0 + (y_shift - y_shift)
        return sprites_map, adv_map, top_offset

    def draw_counter_tokens(x, y, tokens, n, c, b, extra_tokens=(), opacity=1.0):
        """Render pre-cached counter glyphs aligned on integer 3x pixels (hits paste fast path)."""
        sprites_map, adv_map, top_offset = counter_atlas(n, c, b, extra_tokens)
        cur_x = float(x)
        py = round((y + top_offset) * 3.0) / 3.0
        for tok in tokens:
            if tok not in sprites_map:
                # Unexpected glyph: fall back to full label rendering
                full_s = "".join(tokens)
                tx(x, y, full_s, n, c, b, opacity=opacity)
                return x + label(full_s, n, c, b, False, True).shape[1] / 3.0
            sp = sprites_map[tok]
            if sp is not None:
                arr, x_off = sp
                px = round((cur_x + x_off) * 3.0) / 3.0
                paste(arr, px, py, opacity)
            cur_x += adv_map[tok]
        return cur_x

    def paste(a, x, y, opacity=1):
        lib.paste(buf, a.ctypes.data, a.shape[1], a.shape[0], x * 3, y * 3, opacity)

    globe_bounds = (0, 0, 0)
    shade_overlay = getattr(lib, "shade_overlay", None)

    def paste_shade(layer, y, opacity):
        if shade_overlay is None:
            paste(layer, 0, y, opacity)
            return
        h, w = layer.shape[:2]
        shade_overlay(buf, layer.ctypes.data, w, h, y * 3, opacity, *globe_bounds)

    def tx(x, y, s, n, c="#f7f9ff", b=False, anchor="l", opacity=1, width=1200, outline=False, shadow=True):
        a = fitted_label(s, n, c, b, shadow, width)
        x -= a.shape[1] / 3 * (0.5 if anchor == "m" else 1 if anchor == "r" else 0)
        paste(a, x, y, opacity)

    total_label = f"/ {len(rows)}"
    counter_right = 1240 - label(total_label, 21, "#d3deed", True, False).shape[1] / 3 - 4

    @lru_cache(64)
    def portrait_counter_parts(current, distance_size):
        atlas, _, offset = counter_atlas(distance_size, "#ffffff", True, (" km",))
        bottom = round((1060 + offset) * 3) + ink_bounds(atlas["0"][0])[2]
        right = 675 * 3
        parts = []
        for text, size, color, weight, gap in (
            (str(len(rows)), 26, "#d3deed", True, 8),
            ("/", 26, "#d3deed", True, 12),
            (str(current), 60, "#fffaf3", 2, 0),
        ):
            for digit in reversed(text):
                sprite = label(digit, size, color, weight)
                left, edge, base = ink_bounds(sprite)
                parts.append((sprite, (right - edge) / 3, (bottom - base) / 3))
                right -= edge - left + round(size * 0.30)
            right += round(size * 0.30) - gap * 3
        return parts

    def segment_counter(current, opacity=1):
        tx(1240, 630, total_label, 21, "#d3deed", True, "r", opacity=opacity, outline=False)
        tx(counter_right, 616, str(current), 46, "#fffaf3", 2, "r", opacity=opacity, outline=False)

    def marker(size, c):
        a = Image.new("RGBA", (size * 12, size * 12))
        d = ImageDraw.Draw(a)
        d.ellipse((size * 3, size * 3, size * 9 - 1, size * 9 - 1), c, "#162030", width=4)
        return np.ascontiguousarray(a.resize((size * 6, size * 6), Image.Resampling.LANCZOS))

    # A compact white core surrounded by warm light, in 3x render coordinates.
    yy, xx = np.mgrid[-60:61, -60:61]
    radius_px = np.hypot(xx, yy)
    core = np.clip(10 - radius_px, 0, 1)
    dotmap = np.empty((121, 121, 4), dtype=np.uint8)
    dotmap[:, :, :3] = (255, 169, 68) + core[:, :, None] * (0, 84, 166)
    dotmap[:, :, 3] = np.maximum(core * 255, 195 * np.exp(-((radius_px / 28) ** 2)))
    yy, xx = np.mgrid[-108:109, -108:109]
    distance = np.hypot(xx, yy) / 3
    arrival = np.empty((217, 217, 4), dtype=np.uint8)
    white = np.exp(-((distance / 10) ** 2))
    arrival[:, :, :3] = (255, 154, 50) + white[:, :, None] * (0, 101, 200)
    arrival[:, :, 3] = 255 * np.minimum(1, 0.78 * np.exp(-((distance / 18) ** 2)) + white)
    spark = marker(5, "#ffce80")
    track = np.full((10 if portrait else 15, (canvas_w - 80) * 3, 4), (185, 203, 231, 86), dtype=np.uint8)
    ids = {route(v): k for k, v in enumerate(rows)}

    def renderroute(key, groups, line, amount, hot, summary, alpha_override=None, width_boost=0.0, color_override=None, width_cap=4.0):
        count = sum(groups.values())
        width = min(width_cap, 1.18 + 1.05 * log2(max(1, count)))
        if summary:
            width = min(width_cap, width * 0.84)
        width += width_boost
        pos = -width / 2
        alpha = (1.00 if hot else 0.86 if summary else 0.65) if alpha_override is None else alpha_override
        if alpha <= 0.001:
            return
        for group, cnt in groups.items():
            w = width * cnt / count
            hex_col = color_override if color_override is not None else int(colors[group][1:], 16)
            lib.path(
                buf,
                line.ctypes.data,
                amount,
                hex_col,
                alpha,
                w,
                pos + w / 2,
            )
            pos += w

    def hist_decay_alpha(age_segs):
        """Continuous age-based alpha: just landed 0.65 -> 2-3 segs 0.45 -> older 0.28."""
        if age_segs <= 0.0:
            return mix(1.00, 0.65, min(1.0, max(0.0, age_segs + 1.0)))
        if age_segs <= 2.5:
            return mix(0.65, 0.45, ease(age_segs / 2.5))
        return mix(0.45, 0.28, ease((age_segs - 2.5) / 5.5))

    def state(i, p):
        r = rows[i]
        cam, _ = segment_camera_state(r, loc, i, p)
        if portrait:
            if r.get("camera") == "follow":
                cam[5] += 360 - 675
                weight = r.get("follow_strength", 1.0)
                cam[6] += 622 - 320 + 3 * weight
                cam[3] *= 0.91 + 0.09 * weight
            else:
                cam[5:] = [360, 622]
                cam[3] *= 0.91
        now = times[i] + timedelta(minutes=p * r["minutes"])
        return np.array(cam, dtype=float), np.array(sun(now))

    grad = Image.fromarray(
        (
            132
            * np.clip((432 - np.arange(432)) / 175, 0, 1)
            * np.clip((245 - np.arange(245)[:, None]) / 72, 0, 1)
        ).astype("uint8")
    )
    foot = Image.fromarray(
        (np.clip((np.arange(158)[:, None]) / 92, 0, 1) * 73 * np.ones((1, 1280))).astype("uint8")
    )
    grad = np.array(grad.resize((1296, 735)))
    foot = np.array(foot.resize((3840, 474)))

    def shade(mask):
        a = np.empty((*mask.shape, 4), dtype="uint8")
        a[:, :, :3] = [3, 11, 23]
        a[:, :, 3] = mask
        return a

    def vertical_shade(height, start, stop, strength):
        mask = np.clip((np.arange(height * 3) / 3 - start) / (stop - start), 0, 1)
        return shade(np.broadcast_to((mask * strength).astype("uint8")[:, None], (len(mask), 2160)))

    grad = shade(grad)
    foot = shade(foot)
    if portrait:
        grad = vertical_shade(385, 385, 120, 175)
        foot = vertical_shade(410, 0, 248, 203)

    @lru_cache(None)
    def ring(k, duration=18):
        u = k / max(1, duration)
        y, x = np.mgrid[-144:144, -144:144] / 3
        distance = np.hypot(x, y)
        radius = 4 + 39 * (1 - (1 - u) ** 1.7)
        a = np.empty((288, 288, 4), np.uint8)
        a[:, :, :3] = [255, 223, 155]
        edge = abs(distance - radius)
        alpha = (0.86 * np.exp(-((edge / 1.05) ** 2)) + 0.38 * np.exp(-((edge / 4.8) ** 2))) * (
            1 - u**1.45
        )
        a[:, :, 3] = np.clip(alpha * 255, 0, 255)
        return a

    def aircraft(code):
        photo = plan.get("aircraft_photos", {}).get(code)
        if photo is not None:
            return photo
        family = GENERIC_FAMILY.get(code) or (CODE_FAMILY[code][0] if code in CODE_FAMILY else None)
        if not family:
            return None
        file = Path(__file__).resolve().parents[1] / "assets" / "silhouettes" / (family + ".png")
        if not file.is_file():
            return None
        im = Image.open(file).convert("RGBA")
        im = im.crop(im.getbbox())
        im.thumbnail((498, 171), Image.Resampling.LANCZOS)
        return np.ascontiguousarray(im)

    def awards_gradient():
        x = np.clip((np.arange(2490, dtype=np.float32) / 3 - 340) / 490, 0, 1)
        ramp = 1 - x * x * (3 - 2 * x)
        y = np.linspace(0, 1, 2160, dtype=np.float32)
        opacity = 226 - 43 * y * y
        return shade(np.rint(opacity[:, None] * ramp[None, :]).astype("uint8"))

    def fadepanel():
        a = np.zeros((12, 2010, 4), np.uint8)
        a[:, :, :3] = (5, 14, 26)
        a[:, :, 3] = np.clip((2010 - np.arange(2010)) / 480 * 252, 0, 252).astype("uint8")
        return np.repeat(a, 180, axis=0)

    panel = vertical_shade(800, 800, 590, 229) if portrait else fadepanel()

    award_panel = panel if portrait else awards_gradient()

    @lru_cache(16)
    def airport_iata_badge(code):
        w, h, pad = 456, 204, 18
        canvas = Image.new("RGBA", (w + pad * 2, h + pad * 2), (0, 0, 0, 0))
        hi = Image.new("RGBA", (w * 2, h * 2), (0, 0, 0, 0))
        gd = ImageDraw.Draw(hi)
        gd.rounded_rectangle(
            (2, 2, w * 2 - 3, h * 2 - 3),
            radius=44,
            fill=(11, 28, 50, 232),
            outline=(255, 204, 121, 130),
            width=6,
        )
        canvas.alpha_composite(hi.resize((w, h), Image.Resampling.LANCZOS), (pad, pad))
        lbl = label(code, 30, "#ffcc79", 2, False, True)
        cx = round((canvas.width - lbl.shape[1]) / 2)
        cy = round((canvas.height - lbl.shape[0]) / 2)
        canvas.alpha_composite(Image.fromarray(lbl), (cx, cy))
        return np.ascontiguousarray(canvas)

    # The three closing chapters share the same year and CJK bold face.
    chapter_year = (str(year), 26, "#ffc36b", 2)
    chapter_wordmark = ("F L I G H T    A T L A S", 14, "#ffc36b", True)

    def award_rows():
        logo = plan.get("award_logo")
        if logo is None and top_air[0] in sprites:
            logo = sprites[top_air[0]][1]
        yield ("航司", len(tops[0]), full.get(top_air[0], top_air[0]), top_air[1], logo, "AIRLINE")
        groups = audit.get("aircraft_awards", [])
        if not groups:
            yield ("机型", len(tops[1]), SHORT.get(top_model[0], top_model[0]), top_model[1],
                   aircraft(top_model[0]), "AIRCRAFT")
        for group in groups:
            best = group["winners"][0]
            code = best["model"]
            yield (group["category"], len(group["winners"]), SHORT.get(code, code),
                   best["count"], aircraft(code), "AIRCRAFT")
        card = airport_photo if airport_photo is not None else airport_iata_badge(top_ap[0])
        name = airport_names.get(top_ap[0], top_ap[0])
        if top_ap[0] not in name:
            name += " " + top_ap[0]
        yield ("机场", len(top_ap_list), name, top_ap[1], card, "")

    award_items = list(award_rows())
    row_height = 104 if len(award_items) == 4 else 134
    row_start = 206 if len(award_items) == 4 else 218

    def awards(end, line, fade_out, aw_len=164):
        sc = min(1.0, max(0.4, aw_len / 164.0))
        op = ease(end / max(8, round(22 * sc))) * fade_out
        paste_shade(award_panel, 0, op)

        def lineitem(x, y, s, n, c="#f9fafb", b=True, delay=0, width=460):
            a = ease((end - delay * sc) / max(8, round(18 * sc))) * fade_out
            tx(x, y + 10 * (1 - a), s, n, c, b, opacity=a, width=width)

        g = "#ffcc79"
        gray = "#b7cede"
        lineitem(60, 68, *chapter_year)
        lineitem(58, 115, "年度飞行之最", OUTRO_TITLE_SIZE)
        for k in range(len(award_items) + 1):
            paste(divider, 62, row_start + k * row_height, op)
        a, b = top_pair[0]
        for k, (title, ties, value, count, art, fallback) in enumerate(award_items):
            y = row_start + row_height * (k + 0.5)
            delay = 6 * (k + 1)
            alpha = ease((end - delay * sc) / max(8, round(18 * sc))) * fade_out
            rise = 10 * (1 - alpha)
            if art is not None:
                paste(art, 151 - art.shape[1] / 6, y - art.shape[0] / 6 + rise, alpha)
            else:
                tx(151, y - 14 + rise, fallback, 20, g, True, "m", alpha, width=160)
            lineitem(257, y - 34, title + (" · 并列" if ties > 1 else ""), 16, gray, False, delay)
            lineitem(256, y - 4, value, 23, delay=delay, width=280 if portrait else 170)
            tx(658 if portrait else 505, y - 4 + rise, f"{count} 次" if count else "—",
               22, g, True, "r", alpha, width=105 if portrait else 75)
        lineitem(61, wordmark_y, *chapter_wordmark, delay=18)
        # Parade of N small aircraft (capped at 12) flying sequentially along the winning route a -> b
        fade = ease((end - 18 * sc) / max(7, round(15 * sc))) * fade_out
        if fade > 0.001:
            route_count = max(1, int(top_pair[1]))
            n_planes = min(route_count, 12)
            parade_start = round(20 * sc)
            parade_end = max(parade_start + 30, aw_len - round(16 * sc))
            parade_span = parade_end - parade_start
            flight_dur = min(parade_span, max(26, round(56 * sc)))
            plane_fade = max(3, round(6 * sc))
            flash_dur = max(6, round(12 * sc))
            end_flash = 0.0
            for idx_p in range(n_planes):
                if n_planes == 1:
                    launch = parade_start + (parade_span - flight_dur) * 0.5
                else:
                    launch = parade_start + (parade_span - flight_dur) * idx_p / (n_planes - 1)
                k_p = end - launch
                if 0.0 <= k_p <= flight_dur:
                    raw_u = k_p / max(1.0, flight_dur)
                    u_p = 0.65 * raw_u + 0.35 * ease(raw_u)
                    pt_f = u_p * 150.0
                    pt_i = min(149, max(0, int(pt_f)))
                    pt_frac = pt_f - pt_i
                    px = float(mix(line[pt_i, 0], line[pt_i + 1, 0], pt_frac))
                    py = float(mix(line[pt_i, 1], line[pt_i + 1, 1], pt_frac))
                    pz = float(mix(line[pt_i, 2], line[pt_i + 1, 2], pt_frac))
                    if pz > 0.0:
                        i0 = max(0, pt_i - 2)
                        i1 = min(150, pt_i + 2)
                        ang = atan2(float(line[i1, 1] - line[i0, 1]), float(line[i1, 0] - line[i0, 0]))
                        co, si = cos(ang), sin(ang)
                        tile = Image.new("RGBA", (192, 192), (0, 0, 0, 0))
                        gd = ImageDraw.Draw(tile)
                        gd.polygon(
                            [
                                (96 + 4.9 * (co * e - si * w), 96 + 4.9 * (si * e + co * w))
                                for e, w in [
                                    (16, 0), (11, 2), (4, 2), (-4, 14), (-6, 14), (-3, 2),
                                    (-10, 1.5), (-13, 5), (-14, 5), (-13, 0), (-14, -5), (-13, -5),
                                    (-10, -1.5), (-3, -2), (-6, -14), (-4, -14), (4, -2), (11, -2),
                                ]
                            ],
                            "white",
                        )
                        p_op = fade * ease(k_p / plane_fade) * ease((flight_dur - k_p) / plane_fade)
                        if p_op > 0.005:
                            spr = np.ascontiguousarray(tile.resize((96, 96), Image.Resampling.LANCZOS))
                            paste(beacon, px - 48, py - 48, p_op * 0.72)
                            paste(spr, px - 16, py - 16, p_op)
                arr_age = k_p - flight_dur
                if 0.0 <= arr_age < flash_dur:
                    fu = arr_age / max(1.0, flash_dur)
                    end_flash = max(end_flash, sin(pi * fu))
            if end_flash > 0.01 and line[150, 2] > 0.0:
                paste(arrival, float(line[150, 0]) - 36, float(line[150, 1]) - 36, 0.30 * end_flash * fade)

        # Smart outward two-line airport labels matching the main video style (white IATA + gold name)
        x0, y0 = float(line[0, 0]), float(line[0, 1])
        x1, y1 = float(line[150, 0]), float(line[150, 1])
        rdx, rdy = x1 - x0, y1 - y0
        for k, code in [(0, a), (150, b)]:
            x, y, z = line[k]
            paste(dotmap, x - 20, y - 20, fade)
            ox, oy = (-rdx, -rdy) if k == 0 else (rdx, rdy)
            if abs(rdy) >= 0.55 * abs(rdx):
                anchor = "m"
                lx = min(1210, max(580, float(x)))
                ly = float(y) - 56 if oy < 0 else float(y) + 18
            else:
                if ox < 0:
                    if float(x) - 16 >= 620:
                        anchor = "r"
                        lx = float(x) - 16
                        ly = float(y) - 24
                    else:
                        anchor = "m"
                        lx = max(580, float(x))
                        ly = float(y) - 56 if float(line[75, 1]) >= float(y) else float(y) + 18
                else:
                    anchor = "l"
                    lx = min(1210, float(x) + 16)
                    ly = float(y) - 24
            if portrait:
                lx, anchor = min(630, max(90, x)), "m"
                ly = y - 62 if oy < 0 else y + 18
            else:
                ly = min(646, max(44, ly))
            tx(lx, ly, code, 24, "#fffaf3", 2, anchor, fade, outline=False, shadow=True)
            tx(lx, ly + 26, city[code], 15, "#ffbe68", True, anchor, fade, width=155, outline=False, shadow=True)

        # Winning route count callout on the right map area (auto-flip corner to avoid endpoint labels)
        if fade > 0.001:
            near_top_right = any(float(line[k, 0]) > 860 and float(line[k, 1]) < 195 for k in (0, 150))
            ry = 580 if near_top_right else 72
            if portrait:
                paste_shade(route_footer, 1060, fade)
            for sprite, x, y in winning_route():
                paste(sprite, x, y if portrait else ry + y, fade)

    @lru_cache(1)
    def winning_route():
        a, b = top_pair[0]
        title = "最常飞航线" + (" · 并列" if len(tops[2]) > 1 else "")
        return route_callout_parts(fitted_label, title, f"{a} → {b}", top_pair[1],
                                   f"{city[a]} → {city[b]}", portrait)

    if portrait:
        route_footer = vertical_shade(220, 0, 112, 217)
    divider = np.full((5, 1788 if portrait else 1350, 4), [133, 178, 194, 79], dtype=np.uint8)

    @lru_cache(None)
    def badge(text, sign):
        trailing = text.rstrip("\ufe0f").endswith(tuple(EVENT_ICONS))
        lab = label(text, 18, "#ffdc93", True)
        w = lab.shape[1] + (75 if trailing else 147)
        img = Image.new("RGBA", (w + 24, 156))
        g = ImageDraw.Draw(img)
        g.rounded_rectangle(
            (9, 8, w + 12, 137), radius=63, fill=(6, 19, 36, 226), outline=(255, 219, 150, 195), width=3
        )
        img.alpha_composite(Image.fromarray(lab), (40 if trailing else 112, round(72 - lab.shape[0] / 2)))
        if not trailing:
            g.polygon(
                [(68, 36), (76, 62), (101, 72), (76, 81), (68, 109), (59, 81), (33, 72), (59, 62)],
                fill="#ffcf76",
            )
        return np.ascontiguousarray(img)

    @lru_cache(None)
    def story_badge(title, subtitle, compact=False):
        """Two-line compact card for aircraft reunion / roundtrip / high-priority stories."""
        ft_main = label(title, 17, "#ffdc93", True, stroke_width=int(portrait))
        ft_sub = label(subtitle, 13, "#dbe7f5", False) if subtitle else None
        content_w = max(ft_main.shape[1], ft_sub.shape[1] if ft_sub is not None else 0)
        w = content_w + 96
        tighten = 14 if compact and ft_sub is not None else 0
        h = 174 - tighten if ft_sub is not None else 132
        img = Image.new("RGBA", (w + 24, h + 24), (0, 0, 0, 0))
        g = ImageDraw.Draw(img)
        g.rounded_rectangle(
            (9, 8, w + 12, h + 6),
            radius=32,
            fill=(6, 19, 36, 232),
            outline=(255, 219, 150, 200),
            width=3,
        )
        # Small amber accent bar on left
        if portrait:
            g.rounded_rectangle((26, 30, 40, h - 16), radius=7, fill=(255, 208, 117, 255))
        else:
            g.rounded_rectangle((28, 32, 37, h - 18), radius=4, fill=(255, 206, 128, 225))
        if ft_sub is not None:
            img.alpha_composite(Image.fromarray(ft_main), (54, 28))
            img.alpha_composite(Image.fromarray(ft_sub), (54, 38 + ft_main.shape[0] - tighten))
        else:
            img.alpha_composite(Image.fromarray(ft_main), (54, round((h + 14 - ft_main.shape[0]) / 2)))
        if portrait:
            scale = min(1.30, (2160 - 2 * 120) / img.width)
            img = img.resize((round(img.width * scale), round(img.height * scale)), Image.Resampling.LANCZOS)
        return np.ascontiguousarray(img)

    def eval_spin_profile(profile, u):
        if not profile:
            return 360.0 * u
        u = min(1.0, max(0.0, u))
        n_bins = len(profile) - 1
        pos = u * n_bins
        idx = min(n_bins - 1, int(pos))
        frac = pos - idx
        return profile[idx][1] + (profile[idx + 1][1] - profile[idx][1]) * frac

    def eval_lighting_u(table, t_raw):
        if not table or len(table) < 2:
            return 0.35 * ease(t_raw) + 0.65 * t_raw
        t_raw = min(1.0, max(0.0, t_raw))
        n = len(table) - 1
        pos = t_raw * n
        idx = min(n - 1, int(pos))
        frac = pos - idx
        return table[idx] + (table[idx + 1] - table[idx]) * frac

    def camera_and_light(f):
        i = min(last, max(0, bisect.bisect_right(starts, f) - 1))
        r = rows[i]
        j = f - starts[i]
        span = seg_tl[i]["end"] - seg_tl[i]["start"]
        p = 0.0 if j < 0 else (1.0 if j > span else progress(r, j, events[i]))
        cam, light = state(i, p)
        if f >= starts[-1]:
            cam, light = state(last, 1.0)
        for tr in trans_tl:
            if tr["blend_start"] <= f < tr["blend_end"]:
                k = tr["to_segment"] - 1
                t_raw = (f - tr["blend_start"]) / max(1, tr["blend_end"] - tr["blend_start"])
                a, _ = state(k - 1, 1.0)
                b, _ = state(k, 0.0)
                view_deg = float(tr.get("view_angle_deg", tr.get("angle_deg", 0.0)))
                r0, r1 = max(1.0, a[3]), max(1.0, b[3])
                rr = float(tr.get("radius_ratio", max(r0, r1) / min(r0, r1)))
                small_same = bool(tr.get("same_airport")) and view_deg < 10.0 and rr < 1.35
                if (view_deg >= 25.0 or rr >= 1.8) and not small_same:
                    # Three-phase wide transition: 0-45% pull out, 15-85% turn, 55-100% zoom in
                    u_turn = ease((t_raw - 0.15) / 0.70)
                    u_xy = ease(t_raw)
                    cam = a.copy()
                    cam[0] = a[0] + ((b[0] - a[0] + 180.0) % 360.0 - 180.0) * u_turn
                    cam[1] = mix(a[1], b[1], u_turn)
                    cam[2] = mix(a[2], b[2], u_turn)
                    cam[4] = mix(a[4], b[4], u_turn)
                    cam[5] = mix(a[5], b[5], u_xy)
                    cam[6] = mix(a[6], b[6], u_xy)
                    # Smooth log-radius interpolation plus zero-slope pull-out dip
                    r_base = exp(mix(log(r0), log(r1), ease(t_raw)))
                    bell = ease(t_raw / 0.45) * (1.0 - ease((t_raw - 0.55) / 0.45))
                    pull_frac = min(0.36, max(0.0, (view_deg - 20.0) / 145.0))
                    r_dip = max(320.0, min(r0, r1) * (1.0 - pull_frac))
                    cam[3] = mix(r_base, r_dip, bell * max(0.0, min(1.0, (r_base - r_dip) / max(1.0, r_base))))
                else:
                    u = ease(t_raw)
                    cam = interpolate(a, b, u)
                    if rr > 1.01:
                        cam[3] = exp(mix(log(r0), log(r1), u))
                t_a = times[k - 1] + timedelta(minutes=rows[k - 1]["minutes"])
                t_b = times[k]
                u_light = eval_lighting_u(tr.get("lighting_u_table"), t_raw)
                light = sun_transition(t_a, t_b, u_light)
                break
        if f < intro_end:
            cam, light = intro_camera(cam, times[0], f / FPS, portrait, canvas_w, canvas_h)
        end = f - outro_tl["start"]
        if end >= 0:
            aw_s, aw_e = outro_tl["awards_cam"]
            cam = interpolate(cam, view, ease((f - aw_s) / max(1, aw_e - aw_s)))
        pb_s, pb_e = outro_tl["pullback"]
        if f >= pb_s:
            recap_cfg = outro_tl["recap"]
            start_lon = float(recap_cfg.get("spin_start_lon", focus))
            spin_deg = float(recap_cfg.get("spin_degrees", 360.0))
            if recap_cfg.get("rotate") and f >= recap_cfg["spin"][0]:
                sp_s, sp_e = recap_cfg["spin"]
                t_spin = min(1.0, max(0.0, (f - sp_s) / max(1, sp_e - sp_s)))
                profile = recap_cfg.get("spin_profile")
                if profile:
                    # Global profile already bakes in C1 trapezoid spin_ease + max_dps cap
                    spun = eval_spin_profile(profile, t_spin)
                    u_light_spin = t_spin
                else:
                    u_spin = ease(t_spin)
                    spun = spin_deg * u_spin
                    u_light_spin = u_spin
                cam = np.array([start_lon - spun, 25, 0, 258 if portrait else 302, -6, 360 if portrait else 920, 967 if portrait else 360])
                end_utc = times[last] + timedelta(minutes=rows[last]["minutes"])
                solar_hours = float(recap_cfg.get("solar_advance_hours", 16.0))
                if solar_hours > 0:
                    light = np.array(sun(end_utc + timedelta(hours=solar_hours * u_light_spin)))
                else:
                    light = np.array(sun(end_utc))
            else:
                globe = np.array([start_lon, 25, 0, 258 if portrait else 302, -6, 360 if portrait else 920, 967 if portrait else 360])
                cam = interpolate(cam, globe, ease((f - pb_s) / max(1, pb_e - pb_s)))
                if not recap_cfg.get("rotate") and recap_cfg.get("solar_advance_hours", 0.0) == 0.0:
                    end_utc = times[last] + timedelta(minutes=rows[last]["minutes"])
                    light = np.array(sun(end_utc))
        return cam, light

    def project_route_line(line_3d, cam):
        lon, lat, tilt, R, roll, cx, y = cam
        front = np.array(vec(lon, lat - tilt))
        east = np.array(vec(lon + 90, 0))
        north = np.cross(front, east)
        right = east * cos(radians(roll)) + north * sin(radians(roll))
        up = np.cross(front, right)
        base = vec(lon, lat)
        cy = y + R * dot(base, up)
        cx -= R * dot(base, right)
        matrix = np.array([right * R, -up * R, front]).T
        screen = _project_3d(line_3d, matrix, cx, cy)
        back = screen[:, 1] if screen.ndim == 2 else None
        if screen.ndim == 2:
            bmask = screen[:, 2] < 0
            beyond = (screen[:, 0] - cx) ** 2 + (screen[:, 1] - cy) ** 2 > R**2
            screen[:, 2][bmask & beyond] = 0.001
        else:
            bmask = screen[:, :, 2] < 0
            beyond = (screen[:, :, 0] - cx) ** 2 + (screen[:, :, 1] - cy) ** 2 > R**2
            screen[:, :, 2][bmask & beyond] = 0.001
        return screen, (cx, cy, R, right, up, front)

    @lru_cache(None)
    def portrait_labels(i):
        # Choose once against the entire projected arc so labels never flip mid-flight.
        chosen = []
        centers = []
        for idx in (0, 150):
            # Under tracking, the closest view of each endpoint determines its label position.
            cam, _ = state(i, idx / 150 if rows[i].get("camera") == "follow" else 0.5)
            arc, _ = project_route_line(paths[i], cam)
            x, y = arc[idx, :2]
            outward = 1 if x >= arc[150 - idx, 0] else -1
            options = [(0, -47), (0, 47), (92 * outward, 0), (-92 * outward, 0)]
            def penalty(offset):
                dx, dy = offset
                u, v = x + dx, y + dy
                if not (86 <= u <= 634 and 384 <= v <= 924):
                    return 1000
                overlap = sum(abs(u - a) < 156 and abs(v - b) < 74 for a, b in centers)
                distance = np.hypot(np.maximum(abs(arc[:, 0] - u) - 63, 0),
                                    np.maximum(abs(arc[:, 1] - v) - 28, 0))
                return overlap * 500 + np.maximum(24 - distance, 0).mean() - min(40, distance.min()) * 0.01
            dx, dy = min(options, key=penalty)
            centers.append((x + dx, y + dy))
            chosen.append((dx, dy))
        return chosen

    # Natural Earth populated places, largest first. Keep geography separate from airport history.
    city_names = []
    if audit.get("city_label_segments"):
        city_file = Path(__file__).resolve().parents[1] / "assets/data/video_cities.json"
        points = []
        for name, lon, lat, population in json.loads(city_file.read_text("utf8")):
            if len(name) <= 6 and population >= 75000:
                city_names.append(name)
                points.append(vec(lon, lat))
        city_vectors = np.asarray(points)

    @lru_cache(128)
    def route_cities(idx):
        arc = paths[idx, ::5]
        arc = arc / np.linalg.norm(arc, axis=1)[:, None]
        dots = np.einsum("ij,kj->ik", city_vectors, arc)
        # Suppress the departure/arrival urban areas. Thin by angular distance once per leg.
        selected = []
        for k in np.flatnonzero((dots.max(axis=1) > cos(radians(24))) &
                                (dots[:, [0, -1]].max(axis=1) < cos(radians(2.0)))):
            if all(dot(city_vectors[k], city_vectors[t]) < cos(radians(5.5)) for t in selected):
                selected.append(k)
        return selected

    city_pin = marker(5, "#e4f2ff")

    def draw_cities(idx, matrix, cx, cy, line, opacity):
        if not city_names or opacity < 0.01:
            return
        ids_here = route_cities(idx)
        projected = _project_3d(city_vectors[ids_here], matrix, cx, cy)
        occupied = []
        visible = line[line[:, 2] > 0]
        for key, (x, y, z) in zip(ids_here, projected):
            name = city_names[key]
            half = 8 * len(name) + 7
            # Keep the pin at the geographic projection. Reserve space below it for the name.
            label_y = y + 16
            margin = min(x - half - 16, canvas_w - x - half - 16,
                         y - (346 if portrait else 48), (979 if portrait else 553) - label_y)
            if not portrait:
                margin = min(margin, max(x - half - 440, y - 250))
            if margin <= 0 or z < 0.32:
                continue
            alpha = ease(margin / 60) * ease((z - 0.32) / 0.28)
            if len(visible):
                gap = np.hypot(np.maximum(0, abs(visible[:, 0] - x) - half),
                               np.maximum(0, abs(visible[:, 1] - (y + 8)) - 9)).min()
                alpha *= ease((gap - 24) / 26)
            for endpoint in (0, 150):
                ex, ey, ez = line[endpoint]
                if ez <= 0:
                    continue
                if portrait:
                    dx, dy = portrait_labels(idx)[int(endpoint != 0)]
                    lx = min(636, max(84, ex + dx))
                    ly = max(390, min(930, ey + dy))
                    sep = max(abs(x - lx) - half - 79, abs(y + 8 - ly) - 57)
                    alpha *= ease(sep / 34)
                else:
                    alpha *= ease((np.hypot(x - ex, y - ey) - half - 125) / 42)
            for bx, by, bw, strength in occupied:
                sep = max(abs(x-bx)/(half+bw+22), abs(y-by)/54)
                alpha *= 1 - strength * (1 - ease((sep - 1) / 0.5))
            if alpha > 0.01:
                occupied.append((x, y, half, alpha))
                paste(city_pin, x - 5, y - 5, alpha * opacity * 0.94)
                tx(x, label_y - 11, name, 16, "#d6e5f4", True, "m", alpha * opacity * 0.83)

    placements = {}

    def cue_placement(i, cue):
        key = (i, cue["trigger"], cue["title"])
        if key in placements:
            return placements[key]
        # Choose once for the whole cue. The moving plane can bring the badge
        # over the departure label after its first (transparent) frame.
        side = None
        for tick in (cue["trigger"], (cue["trigger"] + cue["end"]) // 2, cue["end"] - 1):
            cam_ref, _ = camera_and_light(seg_tl[i]["start"] + tick)
            line, _ = project_route_line(paths[i], cam_ref)
            t = min(progress(rows[i], tick, events[i]), cue["ratio"] if cue["ratio"] is not None else 0.26)
            x, y, _ = line[round(t * 150)]
            if side is None:
                side = 1 if line[40, 0] < 730 else -1
            w = badge(cue["title"], side).shape[1] / 3
            left = min(1250 - w, max(25, x + 50 if side > 0 else x - 50 - w))
            top = max(50, min(510, y - 102))
            below = (top < 190 and left < 375) or any(
                left - 65 < X < left + w + 65 and top - 70 < Y < top + 128 for X, Y, _ in line[[0, 150]]
            )
            if below:
                break
        placements[key] = (side, below)
        return side, below

    def surprise(i, cue, j, line, p):
        # pre_takeoff route-relight stories render in left HUD area, not as floating bubbles
        if cue.get("display_mode") == "story_route_relight":
            return
        title, th = cue["title"], cue["ratio"]
        k = j - cue["trigger"]
        length = cue["end"] - cue["trigger"]
        if not 0 <= k < length:
            return
        c_s = min(1.0, max(0.4, length / 42.0))
        fade_in_c = max(4, round(7 * c_s))
        fade_out_c = max(5, round(10 * c_s))
        opacity = ease(k / fade_in_c) * ease((length - k) / fade_out_c)
        if portrait:
            card = story_badge(title, cue.get("subtitle") or "", cue.get("kind") == "revisit_place")
            paste(card, 40, 297 + 8 * (1 - ease(k / fade_in_c)), opacity)
            return
        if cue.get("display_mode") == "story_reunion":
            # Left safe zone below HUD so aircraft, labels, and clocks remain clear
            card = story_badge(title, cue.get("subtitle") or "", cue.get("kind") == "revisit_place")
            paste(card, 38, 224 + 8 * (1 - ease(k / fade_in_c)), opacity)
            return
        if cue.get("display_mode") in ("short_badge", "story_frequent_route") and cue.get("subtitle"):
            card = story_badge(title, cue["subtitle"], cue.get("kind") == "revisit_place")
            paste(card, 38, 224 + 8 * (1 - ease(k / fade_in_c)), opacity)
            return
        t = min(p, th if th is not None else 0.26)
        x, y, _ = line[round(t * 150)]
        side, below = cue_placement(i, cue)
        a = badge(title, side)
        w = a.shape[1] / 3
        left = min(1250 - w, max(25, x + 50 if side > 0 else x - 50 - w))
        top = max(50, min(510, y - 93 - 9 * ease(k / max(6, round(14 * c_s)))))
        if below:
            top = min(515, y + 45)
        by = top + 24
        bx = left + 20 if side > 0 else left + w - 20
        stroke = np.array([[x, y, 1], [bx, by, 1]], dtype="float64")
        lib.path(buf, stroke.ctypes.data, 2, 0xFFDB96, 0.68 * opacity, 0.72, 0)
        paste(a, left, top, opacity)
        spark_r = max(8, round(21 * c_s))
        spark_f = max(10, round(25 * c_s))
        for angle in (0, 1.4, 2.7, 4.4, 5.4):
            radius = 9 + 27 * ease(k / spark_r)
            paste(
                spark,
                x - 5 + radius * cos(angle),
                y - 5 + radius * sin(angle),
                opacity * max(0, 1 - k / spark_f),
            )

    visits = {}
    for index, row in enumerate(rows):
        for site, code, point in zip(route(row), (row["a"], row["b"]), (0, 150)):
            visits.setdefault(site, []).append((index, point, code))
    hubs = [v[0] for v in sorted(visits.values(), key=len, reverse=True)]
    mileage_text = f"{audit['distance_km']:,}"
    mileage_sprite = label(mileage_text, 108, "#fffaf3", 2, False)
    mileage_width = min(455, mileage_sprite.shape[1] / 3)
    mileage_y = 216
    unit_y = mileage_y + mileage_sprite.shape[0] * mileage_width / mileage_sprite.shape[1] - 41
    duration = audit["recap_duration"]
    metrics = [(len(rows), "次飞行"), (audit["countries"], "个国家和地区"), (audit["cities"], "座城市"), (duration["value"], duration["unit"])]

    def hub_offsets(points, screen):
        # The final camera holds still. Anchor each label clear of points and earlier labels.
        placed = []
        lines = screen[:, ::3, :].reshape(-1, 3)
        lines = lines[lines[:, 2] > 0]
        for idx, ((x, y, _), code, name) in enumerate(points):
            if len(placed) >= 5:
                break
            offsets = [(0, -38), (0, 38), (-63, 0), (63, 0), (-47, -35), (47, -35), (-47, 35), (47, 35)]
            valid = []
            for dx, dy in offsets:
                u, v = x + dx, y + dy
                if not ((58 < u < 662 and 730 < v < 1224) if portrait else (620 < u < 1220 and 56 < v < 617)):
                    continue
                if any(abs(u - X) < 58 and abs(v - Y) < 31 for (X, Y, _), _, _ in points):
                    continue
                if any(abs(u - X) < 108 and abs(v - Y) < 56 for X, Y in placed):
                    continue
                overlap = np.count_nonzero((abs(lines[:, 0] - u) < 48) & (abs(lines[:, 1] - v) < 22))
                valid.append((overlap, dx, dy))
            if valid:
                _, dx, dy = min(valid, key=lambda c: c[0])
                placed.append((x + dx, y + dy))
                yield idx, dx, dy

    recap_dy = 0 if portrait else -16
    wordmark_y = 648 if portrait else 665 + recap_dy

    # Pre-render static 4x3 calendar grid backdrop (1280x720 logical -> 3x rendered region)
    cal_enabled = bool(cal_tl.get("enabled") and cal_data)
    cal_grid_x, cal_grid_y = 58, 292
    cal_cell_w, cal_cell_h = (138, 110) if portrait else (116, 103)
    cal_gap_x, cal_gap_y = 15, 14
    cal_panel_w = cal_cell_w * 4 + cal_gap_x * 3
    if portrait:
        cal_grid_x = (canvas_w - cal_panel_w) / 2
        cal_grid_y = 300
    cal_panel_h = cal_cell_h * 3 + cal_gap_y * 2
    cal_day_positions = {}
    cal_base_img = None
    cal_lit_months = {}
    cal_active_borders = {}
    if cal_enabled:
        cal_obj = calendar.Calendar(firstweekday=0)
        base = Image.new("RGBA", (cal_panel_w * 3, cal_panel_h * 3), (0, 0, 0, 0))
        bd = ImageDraw.Draw(base)
        ft_month = font(14 * 3, True)
        for m in range(1, 13):
            col_i, row_i = (m - 1) % 4, (m - 1) // 4
            ox = (col_i * (cal_cell_w + cal_gap_x)) * 3
            oy = (row_i * (cal_cell_h + cal_gap_y)) * 3
            cw, ch = cal_cell_w * 3, cal_cell_h * 3
            bd.rounded_rectangle(
                (ox, oy, ox + cw - 1, oy + ch - 1),
                radius=18,
                fill=(10, 22, 39, 178),
                outline=(133, 178, 194, 62),
                width=2,
            )
            bd.text((ox + 22, oy + 14), f"{m} 月", fill=(180, 195, 213, 215), font=ft_month, anchor="lt")
            weeks = cal_obj.monthdayscalendar(year, m)
            grid_top = oy + 80
            grid_left = ox + 30
            step_x = (cw - 60) / 6
            step_y = 38
            active_days = set(cal_data["months"].get(str(m), []))
            day_coords = []
            for wi, week in enumerate(weeks):
                for di, day_num in enumerate(week):
                    if day_num == 0:
                        continue
                    px = round(grid_left + di * step_x)
                    py = round(grid_top + wi * step_y)
                    bd.ellipse((px - 7, py - 7, px + 7, py + 7), fill=(115, 138, 165, 68))
                    if day_num in active_days:
                        day_coords.append((day_num, px, py))
            cal_day_positions[m] = day_coords

            # Pre-render month glow overlay for active days
            ov = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
            od = ImageDraw.Draw(ov)
            for _, px, py in day_coords:
                lx, ly = px - ox, py - oy
                od.ellipse((lx - 18, ly - 18, lx + 18, ly + 18), fill=(255, 195, 107, 72))
                od.ellipse((lx - 10, ly - 10, lx + 10, ly + 10), fill=(255, 206, 128, 255))
            cal_lit_months[m] = (ox / 3, oy / 3, np.ascontiguousarray(ov))

            border = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
            rd = ImageDraw.Draw(border)
            rd.rounded_rectangle(
                (0, 0, cw - 1, ch - 1),
                radius=18,
                outline=(255, 206, 128, 190),
                width=4,
            )
            cal_active_borders[m] = (ox / 3, oy / 3, np.ascontiguousarray(border))
        cal_base_img = np.ascontiguousarray(base)

    # First-seen month lookup per airport site for synchronized globe glow
    first_month_by_site = (cal_data or {}).get("first_month_by_site", {})
    cal_month_cum_days = []
    if cal_enabled:
        acc = 0
        for m in range(1, 13):
            acc += len(cal_data["months"].get(str(m), []))
            cal_month_cum_days.append(acc)

    def calendar_view(age, screen):
        white, amber, muted = "#fffaf3", "#ffc36b", "#b4c3d5"
        cal_total = max(1, cal_tl["end"] - cal_tl["start"])
        fi_dur = max(1, cal_tl["fade_in"][1] - cal_tl["fade_in"][0]) if "fade_in" in cal_tl else 15
        m_start = (cal_tl["months"][0] - cal_tl["start"]) if "months" in cal_tl else 15
        m_end = (cal_tl["months"][1] - cal_tl["start"]) if "months" in cal_tl else 111
        m_span = max(1, m_end - m_start)
        m_step = m_span / 12.0
        fo_start = (cal_tl["fade_out"][0] - cal_tl["start"]) if "fade_out" in cal_tl else (cal_total - 14)
        fo_dur = max(1, cal_total - fo_start)
        fade_in = ease(age / fi_dur)
        fade_out = 1.0 if age < fo_start else ease((cal_total - age) / fo_dur)
        panel_op = fade_in * fade_out
        if panel_op <= 0.001:
            return
        if portrait:
            paste_shade(panel, 0, panel_op)
        tx(60, 68 + 6 * (1 - fade_in), *chapter_year, opacity=panel_op, outline=False)
        tx(58, 115 + 6 * (1 - fade_in), "飞行日历与足迹", OUTRO_TITLE_SIZE, white, True, opacity=panel_op, outline=False)

        # Count lit flight days smoothly across the 12-month sweep
        m_float = min(12.0, max(0.0, (age - m_start) / m_step))
        completed_m = int(m_float)
        lit_days = cal_month_cum_days[completed_m - 1] if completed_m > 0 else 0
        if completed_m < 12 and m_float > completed_m:
            frac = m_float - completed_m
            prev_d = cal_month_cum_days[completed_m - 1] if completed_m > 0 else 0
            lit_days = round(prev_d + (cal_month_cum_days[completed_m] - prev_d) * frac)
        if age >= m_end:
            lit_days = cal_data["flight_days"]

        tx(60, 202, str(lit_days), 42, white, 2, opacity=panel_op, outline=False)
        days_w = label(str(lit_days), 42, white, 2, False).shape[1] / 3
        tx(68 + days_w, 222, "个飞行日", 18, muted, True, opacity=panel_op, outline=False)
        scan_text = cal_data.get("scan_summary_text") or ""
        peak_text = cal_data.get("peak_summary_text") or cal_data.get("summary_text") or ""
        busiest_months = set(cal_data.get("busiest_months") or [])
        if scan_text and peak_text and scan_text != peak_text:
            # Staged non-overlapping switch from scan summary to peak month summary
            scan_in = ease((age - (m_start + max(3, round(5 * m_step / 8)))) / max(8, round(16 * m_step / 8)))
            k_sw = age - m_end
            if k_sw < 0:
                tx(60, 252, scan_text, 17, amber, True, opacity=panel_op * scan_in, width=495, outline=False)
            elif k_sw < 5:
                tx(60, 252, scan_text, 17, amber, True, opacity=panel_op * ease((5 - k_sw) / 5.0), width=495, outline=False)
            elif k_sw < 6:
                pass  # 1 clean blank frame
            else:
                tx(60, 252, peak_text, 17, amber, True, opacity=panel_op * ease((k_sw - 6) / 6.0), width=495, outline=False)
        elif peak_text:
            s_op = panel_op * ease((age - (m_start + max(3, round(5 * m_step / 8)))) / max(8, round(16 * m_step / 8)))
            tx(60, 252, peak_text, 17, amber, True, opacity=s_op, width=495, outline=False)

        paste(cal_base_img, cal_grid_x, cal_grid_y, panel_op)
        cell_fade = max(3, round(6 * m_step / 8))
        border_life = max(6, round(12 * m_step / 8))
        peak_glow = ease((age - m_end) / 10.0) if busiest_months else 0.0
        for m in range(1, 13):
            m_age = age - (m_start + (m - 1) * m_step)
            if m_age <= 0:
                continue
            m_op = panel_op * ease(m_age / cell_fade)
            ox, oy, ov = cal_lit_months[m]
            paste(ov, cal_grid_x + ox, cal_grid_y + oy, m_op)
            if m in busiest_months and peak_glow > 0.001:
                bx, by, b_ov = cal_active_borders[m]
                paste(b_ov, cal_grid_x + bx, cal_grid_y + by, panel_op * peak_glow)
            elif 0 < m_age < border_life and cal_day_positions.get(m):
                b_op = panel_op * ease(m_age / max(2, round(4 * m_step / 8))) * ease((border_life - m_age) / cell_fade)
                bx, by, b_ov = cal_active_borders[m]
                paste(b_ov, cal_grid_x + bx, cal_grid_y + by, b_op)

        if not portrait:
            tx(61, wordmark_y, *chapter_wordmark, opacity=fade_in, outline=False)

        # Synchronized front-hemisphere airport lights (never blink again once lit)
        for i, point, code in hubs:
            x, y, z = screen[i, point]
            if z <= 0.15:
                continue
            site = route(rows[i])[int(point != 0)]
            fm = first_month_by_site.get(site)
            if not fm:
                continue
            lit_age = age - (m_start + (fm - 1) * m_step)
            if lit_age < 0:
                continue
            if lit_age < ring_frames:
                rise = max(2, round(4 * ring_frames / 18))
                pulse = ease(lit_age / rise) * (1 - ease((lit_age - rise) / max(1, ring_frames - rise)))
                paste(arrival, x - 36, y - 36, 0.55 * pulse)
                op = 0.80 * ease(lit_age / max(3, round(6 * ring_frames / 18)))
            else:
                op = 0.80
            paste(dotmap, x - 20, y - 20, op)

    def recap(age, screen, f_now):
        op = ease(age / 20)
        white, amber, muted = "#fffaf3", "#ffc36b", "#b4c3d5"

        if portrait:
            paste_shade(panel, 0, op)

        def item(x, y, text, size, color=white, weight=True, width=530, delay=0, anchor="l"):
            alpha = ease((age - delay) / 18)
            tx(
                x,
                y + recap_dy + 7 * (1 - alpha),
                str(text),
                size,
                color,
                weight,
                opacity=alpha,
                width=width,
                anchor=anchor,
                outline=False,
            )

        item(60, 68, *chapter_year)
        item(58, 115, "年度飞行回顾", OUTRO_TITLE_SIZE)
        item(54, mileage_y, mileage_text, 108, white, 2, 455, 4)
        item(63 + mileage_width, unit_y, "公里", 25, white, True, 70, 4)
        pct = (audit.get("optional_report") or {}).get("percentile")
        if pct and pct.get("display"):
            item(61, 347, pct["display"], 24, amber, True, 515, 7)
            item(61, 390, audit["comparison"]["text"], 18, "#dbe7f5", False, 515, 9)
        else:
            item(61, 357, audit["comparison"]["text"], 24, amber, True, 515, 7)
        axis = canvas_w / 2 if portrait else 61
        for idx, (value, caption) in enumerate(metrics):
            x = axis + (idx - 1.5) * 150 if portrait else 92 + 134 * idx
            item(x, 465, value, 45, white, 2, 124, 10 + idx * 2, anchor="m")
            item(x, 524, caption, 17, muted, False, 124, 10 + idx * 2, anchor="m")
        item(
            axis,
            585,
            f"{len(loc)} 座机场    ·    {audit['carriers']} 家航司    ·    {audit['types']} 种机型",
            18,
            muted,
            False,
            510,
            14,
            anchor="m" if portrait else "l",
        )
        # Only the landscape calendar carries the wordmark into the recap.
        wm_sprite = label(*chapter_wordmark, False)
        paste(wm_sprite, 61, wordmark_y, 1.0 if cal_enabled and not portrait else op)
        # Soft front-hemisphere fade-in as airports rotate onto the visible side (never fakes landing)
        points = [
            (screen[i, point], code, rows[i]["map_labels"][int(point != 0)], float(screen[i, point, 2]))
            for i, point, code in hubs
            if screen[i, point, 2] > 0.10
        ]
        dot_op = 0.80 if cal_enabled else op * 0.80
        for (x, y, _), code, name, z_val in points:
            vis_fade = ease((z_val - 0.10) / 0.18)
            paste(dotmap, x - 20, y - 20, dot_op * vis_fade)
        hub_start = outro_tl["recap"].get("hub_labels_start", outro_tl["recap"]["start"] + 16)
        if f_now >= hub_start:
            hub_fade = min(15, max(8, outro_tl["freeze"]["start"] - hub_start))
            alpha = ease((f_now - hub_start) / hub_fade)
            pts_for_offsets = [(pt, code, name) for pt, code, name, z_val in points if z_val > 0.15]
            for idx, dx, dy in hub_offsets(pts_for_offsets, screen):
                (x, y, _), code, name = pts_for_offsets[idx]
                tx(x + dx, y + dy - 22, code, 21, white, 2, "m", alpha, outline=False, shadow=True)
                tx(x + dx, y + dy + 1, name, 14, amber, True, "m", alpha, width=94, outline=False, shadow=True)
        legend_names = {
            "星空联盟": "星空联盟",
            "天合联盟": "天合联盟",
            "寰宇一家": "寰宇一家",
            "未加入三大联盟": "非联盟",
            "归属待核验": "待核验",
        }
        legend_items = [
            (legend_names.get(g, g), c) for g, c in colors.items() if g in audit["alliance"]["counts"]
        ]
        center_y = wordmark_y + wm_sprite.shape[0] / 6
        x_cur = 240 if len(legend_items) >= 5 else 252
        gap = 8 if len(legend_items) >= 5 else 14
        leg_alpha = ease(age / 18)
        y_shift = 7 * (1 - leg_alpha)
        sprites = [(label("●", 13, c, True), label(text, 13, muted, False)) for text, c in legend_items]
        if portrait and sprites:
            total = sum((d.shape[1] + t.shape[1]) / 3 + 1 for d, t in sprites)
            x_cur = canvas_w - 61 - total - gap * (len(sprites) - 1)
        for dot_spr, txt_spr in sprites:
            paste(dot_spr, x_cur, center_y - dot_spr.shape[0] / 6 + y_shift, leg_alpha)
            x_cur += dot_spr.shape[1] / 3 + 1
            paste(txt_spr, x_cur, center_y - txt_spr.shape[0] / 6 + y_shift, leg_alpha)
            x_cur += txt_spr.shape[1] / 3 + gap

    def draw_segment_hud(idx, r, p, opacity=1.0, draw_bottom=True, dist_val=None, min_val=None, draw_grad=True, bottom_op=1.0):
        gold = "#ffce80"
        light = "#dce6f0"
        if opacity > 0.001:
            if draw_grad:
                paste_shade(grad, 0, opacity)
            col = colors[r["group"]]
            land_parts = r["landing"].split()
            arr_clock = land_parts[0]
            arr_shift = land_parts[1] if len(land_parts) > 1 else ""
            clock = time_row_sprite(
                r["date"].replace("-", "."),
                r["takeoff"],
                r.get("dep_tz") or "",
                arr_clock,
                arr_shift,
                r.get("arr_tz") or "",
                bool(r["estimated"]),
            )
            paste(clock, 40, 78 if portrait else 29, opacity)
            if portrait:
                tx(38.5, 115, r["a"] + " → " + r["b"], 57, b=True, opacity=opacity)
                tx(40, 181, cities.get(r["a"], r["dep"]) + " → " + cities.get(r["b"], r["arr"]),
                   20, light, opacity=opacity, width=630)
                has_logo = r["airline"] in sprites
                if has_logo:
                    paste(sprites[r["airline"]][0], 36, 206, opacity)
                tx(76 if has_logo else 40, 213.5, full.get(r["airline"], r["airline"]) + "   " + r["f"],
                   21, gold, True, opacity=opacity, width=590)
                tx(40, 248, r["name"] + "   ·   " + str(r["km"]) + " km   ·   %dh %02dm" % divmod(r["minutes"], 60),
                   18, light, opacity=opacity, width=630)
            else:
                tx(39.5, 61, r["a"] + " → " + r["b"], 39, b=True, opacity=opacity)
                tx(
                    40,
                    109,
                    cities.get(r["a"], r["dep"]) + "  →  " + cities.get(r["b"], r["arr"]),
                    16,
                    light,
                    width=342,
                    opacity=opacity,
                )
                if r["airline"] in sprites:
                    paste(sprites[r["airline"]][0], 36, 133, opacity)
                tx(
                    74 if sprites else 40,
                    139,
                    full.get(r["airline"], r["airline"]) + "   " + r["f"],
                    18,
                    {"天合联盟": "#91baff", "寰宇一家": "#cbb4ff", "归属待核验": "#d5dce6"}.get(r["group"], col),
                    True,
                    width=321,
                    opacity=opacity,
                )
                tx(
                    40,
                    172,
                    r["name"] + "   ·   " + str(r["km"]) + " km   ·   %dh %02dm" % divmod(r["minutes"], 60),
                    15,
                    light,
                    width=350,
                    opacity=opacity,
                )
        if draw_bottom:
            paste_shade(foot, 918 if portrait else 562, opacity=bottom_op)
            dist = r["before"] + round(r["km"] * p) if dist_val is None else dist_val
            m = r["elapsed"] + round(r["minutes"] * p) if min_val is None else min_val
            dist_tokens = list(f"{dist:,}") + [" km"]
            if portrait:
                tx(40, 1027, source, 19, gold, True, opacity=bottom_op)
                tx(680, 1027, "航段", 19, gold, True, "r", opacity=bottom_op)
                distance_size = 55 if audit["distance_km"] < 100000 else 44 if audit["distance_km"] < 1000000 else 37
                draw_counter_tokens(37, 1060, dist_tokens, distance_size, "#ffffff", True, (" km",), opacity=bottom_op)
                for sprite, x, y in portrait_counter_parts(idx + 1, distance_size):
                    paste(sprite, x, y, opacity=bottom_op)
                hrs, mins = divmod(m, 60)
                tokens = list(str(hrs)) + [" h "] + list(f"{mins:02d}") + [" m"]
                draw_counter_tokens(40, 1143, tokens, 20, light, False, (" h ", " m"), opacity=bottom_op)
                tx(680, 1143, f'{r["types"]} 种机型     /     {r["carriers"]} 家航司', 20, light, anchor="r", width=440, opacity=bottom_op)
            else:
                draw_counter_tokens(40, 624, dist_tokens, 29, "#ffffff", True, (" km",), opacity=bottom_op)
                tx(41, 599, source, 13, gold, True, opacity=bottom_op)
                hrs, mins = divmod(m, 60)
                time_tokens = list(f"{hrs}") + [" h "] + list(f"{mins:02d}") + [" m"]
                end_x = draw_counter_tokens(339, 634, time_tokens, 17, light, False, (" h ", " m"), opacity=bottom_op)
                tx(
                    end_x,
                    634,
                    "     /     %d 种机型     /     %d 家航司" % (r["types"], r["carriers"]),
                    17,
                    light,
                    opacity=bottom_op,
                )
                segment_counter(idx + 1, opacity=bottom_op)
            filled = round(track.shape[1] * dist / audit["distance_km"])
            track[:, :filled] = (255, 206, 128, 255)
            track[:, filled:] = (185, 203, 231, 86)
            paste(track, 40, 1202 if portrait else 677, opacity=bottom_op)


    # Cache the two falloffs separately from the rotating silhouette.
    gy, gx = np.mgrid[-144:145, -144:145]
    d2 = gx * gx + gy * gy
    beacon = np.empty((289, 289, 4), dtype=np.uint8)
    beacon[:, :, :3] = (255, 251, 234)
    beacon[:, :, 3] = 108 * np.exp(-d2 / 74**2) + 98 * np.exp(-d2 / 32**2)

    @lru_cache(720)
    def plane_sprite(half_deg):
        ang = radians(half_deg * 0.5)
        co, si = cos(ang), sin(ang)
        tile = Image.new("RGBA", (240, 240))
        g = ImageDraw.Draw(tile)
        g.polygon(
            [
                (120 + 6 * (co * e - si * w), 120 + 6 * (si * e + co * w))
                for e, w in [
                    (16, 0),
                    (11, 2),
                    (4, 2),
                    (-4, 14),
                    (-6, 14),
                    (-3, 2),
                    (-10, 1.5),
                    (-13, 5),
                    (-14, 5),
                    (-13, 0),
                    (-14, -5),
                    (-13, -5),
                    (-10, -1.5),
                    (-3, -2),
                    (-6, -14),
                    (-4, -14),
                    (4, -2),
                    (11, -2),
                ]
            ],
            "white",
        )
        size = 156 if portrait else 120
        return np.ascontiguousarray(tile.resize((size, size), Image.Resampling.LANCZOS))

    frozen = None

    def frame(f):
        nonlocal frozen, globe_bounds
        freeze_start = outro_tl["freeze"]["start"]
        if f >= freeze_start:
            if frozen is not None:
                return frozen
            # Direct random-access extraction at f > freeze_start evaluates identically to freeze_start
            f = freeze_start
        i = min(last, max(0, bisect.bisect_right(starts, f) - 1))
        r = rows[i]
        j = f - starts[i]
        seg_end_f = seg_tl[i]["end"]
        in_gap = f >= seg_end_f and f < outro_tl["start"]
        span = seg_end_f - seg_tl[i]["start"]
        seg_takeoff = r.get("takeoff_hold", 10)
        landing_f = r["landing_frame"]
        p = 0.0 if j < 0 else (1.0 if in_gap else progress(r, j, events[i]))
        cam, light_vec = camera_and_light(f)
        lon, lat, tilt, R, roll, cx, y = cam
        front = np.array(vec(lon, lat - tilt))
        east = np.array(vec(lon + 90, 0))
        north = np.cross(front, east)
        right = east * cos(radians(roll)) + north * sin(radians(roll))
        up = np.cross(front, right)
        base_pt = vec(lon, lat)
        cy = y + R * dot(base_pt, up)
        cx -= R * dot(base_pt, right)
        globe_bounds = (cx, cy, R)
        # Keep slot 15 reserved. Only the intro has a separate color treatment.
        opening = 1 - ease((f - intro_end + 54) / 54)
        cam_arr = (ct.c_double * 18)(
            cx, cy, R, *right, *up, *front, *light_vec, 0.0, opening, 1.0 - audit.get("globe_brightness", 1.0)
        )
        if use_gpu:
            if not lib.gpu_render(buf, cam_arr):
                raise RuntimeError("GPU 渲染失败")
        else:
            lib.render(buf, cam_arr, *textures)
        matrix = np.array([right * R, -up * R, front]).T
        screen = _project_3d(paths, matrix, cx, cy)
        back = screen[:, :, 2] < 0
        beyond = (screen[:, :, 0] - cx) ** 2 + (screen[:, :, 1] - cy) ** 2 > R**2
        screen[:, :, 2][back & beyond] = 0.001
        n = int(150 * p)
        end = f - outro_tl["start"]

        if not in_gap and j >= 0 and end < 0 and r.get("city_labels"):
            draw_cities(i, matrix, cx, cy, screen[i], ease(j / 12) * ease((span-j) / 14))

        # Detect active story highlight (relight old route / reunion / frequent route pulse)
        active_relight = None
        active_freq_pulse = None
        if not in_gap and end < 0 and j >= 0:
            for cue in events[i]:
                if cue["trigger"] <= j < cue["end"]:
                    hl = cue.get("map_highlight") or {}
                    if hl.get("mode") == "relight_route" and cue.get("display_mode") in ("story_route_relight", "story_reunion"):
                        c_len = max(1, cue["end"] - cue["trigger"])
                        k = j - cue["trigger"]
                        fi = min(9, max(4, c_len // 6))
                        fo = min(9, max(4, c_len // 6))
                        op_s = ease(k / fi) * ease((c_len - k) / fo)
                        active_relight = (cue, hl, op_s, k, c_len)
                    elif hl.get("mode") == "pulse_undirected":
                        pf = int(hl.get("frames", 18))
                        k = j - cue["trigger"]
                        if 0 <= k < pf:
                            u_p = k / max(1, pf)
                            active_freq_pulse = (tuple(hl.get("pair", ())), sin(pi * u_p))

        if f >= tl["intro"]["end"]:
            key = route(r)
            if end >= 0:
                rd_s, rd_e = outro_tl["route_dim"]
                rr_s, rr_e = outro_tl["route_restore"]
                feat_key = route(rows[feature])
                last_map = route_last_completed[last] if route_last_completed else {}
                for pair, groups in hist[last].items():
                    lidx = last_map.get(f"{pair[0]}>{pair[1]}", last)
                    start_alpha = hist_decay_alpha(last - lidx)
                    if pair == feat_key:
                        if f < rd_s:
                            al = start_alpha
                        elif f < rd_e:
                            al = mix(start_alpha, 0.98, ease((f - rd_s) / max(1, rd_e - rd_s)))
                        elif f < rr_s:
                            al = 0.98
                        elif f < rr_e:
                            al = mix(0.98, 0.86, ease((f - rr_s) / max(1, rr_e - rr_s)))
                        else:
                            al = 0.86
                        renderroute(pair, groups, screen[ids[pair]], 151, al > 0.90, True, alpha_override=al)
                    else:
                        if f < rd_s:
                            al = start_alpha
                        elif f < rd_e:
                            al = mix(start_alpha, 0.16, ease((f - rd_s) / max(1, rd_e - rd_s)))
                        elif f < rr_s:
                            al = 0.16
                        elif f < rr_e:
                            al = mix(0.16, 0.86, ease((f - rr_s) / max(1, rr_e - rr_s)))
                        else:
                            al = 0.86
                        renderroute(pair, groups, screen[ids[pair]], 151, False, True, alpha_override=al)
            else:
                base_hist = hist[i] if in_gap else (hist[i - 1] if i else {})
                last_map = (route_last_completed[i] if in_gap else (route_last_completed[i - 1] if i else {})) if route_last_completed else {}
                relight_pair = None
                relight_visible = False
                relight_dim = 1.0
                relight_op = 0.0
                if active_relight is not None:
                    _, hl, relight_op, _, _ = active_relight
                    t_seg = hl.get("target_segment")
                    if t_seg is not None and 0 <= t_seg < len(rows):
                        relight_pair = route(rows[t_seg])
                        relight_dim = mix(1.0, 0.45, relight_op)
                        s_line = screen[t_seg]
                        # Only relight old route when both endpoints are front-facing and on screen
                        p0, p1 = s_line[0], s_line[150]
                        relight_visible = bool(
                            p0[2] > 0.05 and p1[2] > 0.05
                            and 10 < p0[0] < canvas_w - 10 and 10 < p0[1] < canvas_h - 10
                            and 10 < p1[0] < canvas_w - 10 and 10 < p1[1] < canvas_h - 10
                        )
                # Render historical routes with smooth age decay (never jump darker at segment cuts)
                for pair, groups in base_hist.items():
                    if relight_visible and pair == relight_pair:
                        continue
                    lidx = last_map.get(f"{pair[0]}>{pair[1]}", i - 1)
                    age_segs = (i + (1.0 if in_gap else p)) - (lidx + 1.0)
                    al = hist_decay_alpha(age_segs) * relight_dim
                    # If same directed route is currently being drawn, mute its historical copy to show unflown vs flown clearly
                    if not in_gap and pair == key:
                        al = min(al, 0.30)
                    if active_freq_pulse is not None and tuple(sorted((rows[ids[pair]]["a"], rows[ids[pair]]["b"]))) == active_freq_pulse[0]:
                        al = min(1.0, al + 0.50 * active_freq_pulse[1])
                    renderroute(pair, groups, screen[ids[pair]], 151, False, False, alpha_override=al)

                if relight_visible and relight_pair is not None:
                    r_groups = base_hist.get(relight_pair) or hist[last].get(relight_pair, {})
                    t_seg = active_relight[1]["target_segment"]
                    renderroute(relight_pair, r_groups, screen[t_seg], 151, True, False, alpha_override=mix(0.45, 0.94, relight_op), width_boost=0.8 * relight_op)
                elif active_relight is not None:
                    # Old destination on back side or off-screen: softly highlight shared airport only
                    sh_site = active_relight[1].get("shared_site")
                    if sh_site in pts:
                        sh_idx = 0 if route(r)[0] == sh_site else (150 if route(r)[1] == sh_site else None)
                        if sh_idx is not None:
                            sx_p, sy_p, sz_p = screen[i, sh_idx]
                            if sz_p > 0.05:
                                paste(arrival, sx_p - 36, sy_p - 36, 0.55 * active_relight[2])

                # Draw current active route last with bright-day contrast casing + subtle glow
                if not in_gap:
                    active = screen[i].copy()
                    if p > 0.001:
                        if n < 150:
                            active[n + 1] = mix(active[n], active[n + 1], 150 * p - n)
                        mid_pt = paths[i, min(150, max(0, n))]
                        mid_norm = mid_pt / max(1e-6, float(np.linalg.norm(mid_pt)))
                        lit_mu = float(np.dot(mid_norm, light_vec))
                        if lit_mu > 0.15:
                            day_k = min(1.0, (lit_mu - 0.15) / 0.45)
                            renderroute(key, hist[i][key], active, min(151, n + 2), False, False, alpha_override=0.42 * day_k, width_boost=2.2, color_override=0x050E1A)
                        renderroute(key, hist[i][key], active, min(151, n + 2), True, False, alpha_override=1.00, width_boost=0.44)
                        # Short nested highlights follow the flown arc, never the unflown leg.
                        stop = min(151, n + 2)
                        for length, strength in ((30, 0.18), (16, 0.28), (7, 0.46)):
                            tail = active[max(0, stop - length):stop]
                            lib.path(buf, tail.ctypes.data, len(tail), 0xFFF9E8,
                                     strength * ease((landing_f + 2 - j) / 5), 1.65, 0)
        gold = "#ffce80"
        light = "#dce6f0"
        # Anchor both layers to the destination even after the segment changes.
        for k in range(max(0, i - 1), i + 1):
            age = f - starts[k] - rows[k]["landing_frame"]
            intensity = landing_intensity(age, flash_frames)
            if intensity:
                x, y_pt, z = screen[k, 150]
                if z > 0:
                    if age < ring_frames:
                        paste(ring(age, ring_frames), x - 48, y_pt - 48)
                    paste(arrival, x - 36, y_pt - 36, intensity)
        if f < intro_end:
            t = f / FPS
            settled = ease((t - 4.14) / 0.57)
            start_hold = 1 - ease((t - 0.83) / 0.26)
            top = canvas_h / 2 - 105 - 6 * settled
            intro_op = ease((t + 0.09) / 0.48) * (1 - ease((t - 5.04) / 0.60))
            tx(
                canvas_w / 2,
                top - 17 + 44 * settled + 18 * start_hold,
                "F L I G H T    A T L A S",
                20,
                gold,
                True,
                "m",
                intro_op,
            )
            yr_op = ease(t / 0.37) * (1 - ease((t - 1.01) / 0.45))
            draw_reel(font, paste, year, audit["departure_city"], canvas_w, t, top, intro_op)
            subtitle = (user_id + " 的年度飞行回顾") if user_id else "年度飞行回顾"
            limit = 608 if portrait else 810
            sub = fitted_label(subtitle, 28, "#f2f6ff", True, True, limit)
            paste(
                sub,
                canvas_w / 2 - sub.shape[1] / 6,
                top + 197 - 19 * start_hold + (label("年度飞行回顾", 28, "#f2f6ff", True, False).shape[0] - sub.shape[0]) / 6,
                yr_op,
            )
            dep_op = ease((t - 3.78) / 0.58) * (1 - ease((t - 5.04) / 0.60))
            tx(canvas_w / 2, top + 197 - 36 * settled, r["a"] + "     →     " + r["b"], 31, gold, True, "m", dep_op)
            x0, y0, z0 = screen[0, 0]
            if z0 > 0:
                pin = ease((t - 6.05) / 0.72)
                paste(dotmap, x0 - 20, y0 - 20, pin)
                paste(arrival, x0 - 36, y0 - 36, 0.53 * pin)
            if t > 6.43:
                draw_segment_hud(0, r, 0, opacity=ease((t - 6.43) / 0.77), draw_bottom=False)
        elif f < intro_end + 12:
            x0, y0, z0 = screen[0, 0]
            if z0 > 0:
                paste(arrival, x0 - 36, y0 - 36, 0.53 * (1 - ease((f - intro_end) / 12)))

        active_season_tr = next(
            (tr for tr in trans_tl if tr["kind"] == "season" and tr["blend_start"] <= f < tr["blend_end"]),
            None,
        )
        if j >= 0 and end < 0:
            if active_season_tr is not None:
                bs, be = active_season_tr["blend_start"], active_season_tr["blend_end"]
                to_idx = active_season_tr["to_segment"] - 1
                to_start = starts[to_idx]
                # Bottom bar stays on previous completed segment until starts[to_idx]
                draw_segment_hud(
                    i,
                    r,
                    1.0 if in_gap else p,
                    opacity=0.0,
                    draw_bottom=True,
                    dist_val=r["before"] + r["km"] if in_gap else None,
                    min_val=r["elapsed"] + r["minutes"] if in_gap else None,
                )
                # Keep top-left gradient steady (no flicker); strictly stage prev HUD -> blank -> season title -> blank -> next HUD
                paste_shade(grad, 0, 1.0)
                tr_span = max(1, be - bs)
                tr_s = min(1.0, tr_span / 45.0)
                fo_prev = max(2, round(5 * tr_s))
                gap_1 = max(1, round(2 * tr_s))
                fi_card = max(3, round(6 * tr_s))
                fo_card = max(3, round(6 * tr_s))
                gap_2 = max(1, round(2 * tr_s))
                fi_next = max(2, round(5 * tr_s))

                kf = f - bs
                card_in_start = fo_prev + gap_1
                card_in_end = card_in_start + fi_card
                card_out_end = tr_span - fi_next - gap_2
                card_out_start = max(card_in_end, card_out_end - fo_card)
                next_in_start = card_out_end + gap_2

                hud_prev_op = card_op = hud_next_op = 0.0
                card_shift = 0.0
                if kf < fo_prev:
                    hud_prev_op = ease((fo_prev - kf) / max(1, fo_prev))
                elif kf < card_in_start:
                    pass
                elif kf < card_in_end:
                    card_op = ease((kf - card_in_start) / max(1, fi_card))
                    card_shift = 8.0 * (1.0 - card_op)
                elif kf < card_out_start:
                    card_op = 1.0
                elif kf < card_out_end:
                    card_op = ease((card_out_end - kf) / max(1, fo_card))
                elif kf < next_in_start:
                    pass
                else:
                    hud_next_op = ease((kf - next_in_start) / max(1, fi_next))

                if hud_prev_op > 0.001 and f < to_start:
                    draw_segment_hud(i, r, 1.0, opacity=hud_prev_op, draw_bottom=False, draw_grad=False)
                if card_op > 0.001:
                    tx(40, 85 if portrait else 42, f"{year}  ·  {active_season_tr['months']}", 17, gold, True, opacity=card_op)
                    tx(38, (122 if portrait else 74) + card_shift, active_season_tr["label"], 46, "#fffaf3", True, opacity=card_op)
                if hud_next_op > 0.001 and f >= to_start:
                    draw_segment_hud(i, r, p, opacity=hud_next_op, draw_bottom=False, draw_grad=False)
            else:
                # For pre_takeoff route-relight stories, strictly stage HUD out -> blank -> story in -> hold -> story out -> blank -> HUD in
                pre_story = next(
                    (
                        c for c in events[i]
                        if c.get("display_mode") == "story_route_relight" and c["trigger"] <= j < c["end"]
                    ),
                    None,
                )
                if pre_story is not None and not in_gap:
                    s_len = max(1, pre_story["end"] - pre_story["trigger"])
                    sk = j - pre_story["trigger"]
                    hud_op, s_op = staged_swap_opacities(sk, s_len, f_out=5, f_gap=2, f_in=6)
                    # Keep bottom bar continuous and top-left gradient steady to avoid flicker
                    draw_segment_hud(i, r, p, opacity=0.0, draw_bottom=True, draw_grad=False)
                    paste_shade(grad, 0, 1.0)
                    if hud_op > 0.001:
                        draw_segment_hud(i, r, p, opacity=hud_op, draw_bottom=False, draw_grad=False)
                    if s_op > 0.001:
                        if pre_story.get("subtitle"):
                            tx(40, 56, pre_story["subtitle"], 16, gold, True, opacity=s_op, width=420)
                        title_y = 84 if pre_story.get("kind") == "revisit_place" else 88
                        tx(38, title_y + 6 * (1 - s_op), pre_story["title"], 28, "#fffaf3", True, opacity=s_op, width=430)
                else:
                    draw_segment_hud(
                        i,
                        r,
                        p,
                        opacity=1.0,
                        bottom_op=ease((f-intro_end)/13),
                        draw_bottom=True,
                        dist_val=r["before"] + r["km"] if in_gap else None,
                        min_val=r["elapsed"] + r["minutes"] if in_gap else None,
                    )

            if not in_gap:
                mk_fade = max(4, min(9, round(9 * span / 63)))
                fade = ease((j - 2) / mk_fade) * ease((span - j - 3) / mk_fade)
                for idx, code, sgn in [(0, r["a"], -1), (150, r["b"], 1)]:
                    x, y_pt, z = screen[i, idx]
                    if z <= 0:
                        continue
                    opacity = fade * ease(
                        min(
                            (x - 63) / 40,
                            (1217 - x) / 40,
                            (y_pt - 56) / 34,
                            (559 - y_pt) / 40,
                            max((x - 340) / 50, (y_pt - 199) / 40),
                        )
                    )
                    if portrait:
                        opacity = fade * ease(min((x - 8) / 32, (712 - x) / 32, (y_pt - 280) / 40, (958 - y_pt) / 40))
                    if opacity > 0:
                        paste(dotmap, x - 20, y_pt - 20, opacity)
                        name = r["map_labels"][int(idx != 0)]
                        sites = route(r)
                        dx, dy = np.array(loc[sites[int(idx != 0)]]) - loc[sites[int(idx == 0)]]
                        dx = (dx + 180) % 360 - 180
                        # Lock alignment per route, including while the camera moves.
                        if abs(dy) > 0.55 * abs(dx):
                            lx, ly, anchor = x, y_pt + (11 if dy < 0 else -69), "m"
                        else:
                            lx, ly, anchor = x + (14 if dx > 0 else -14), y_pt - 29, "l" if dx > 0 else "r"
                        if portrait:
                            ox, oy = portrait_labels(i)[int(idx != 0)]
                            anchor, lx = "m", min(636, max(84, x + ox))
                            ly = max(362, min(902, y_pt + oy - 28))
                        tx(lx, ly, code, 30, "#fffaf3", 2, anchor, opacity, outline=False, shadow=True)
                        tx(lx, ly + 31, name, 19, "#ffbe68", True, anchor, opacity, width=135, outline=False, shadow=True)
                for cue in events[i]:
                    surprise(i, cue, j, screen[i], p)
                if max(2, seg_takeoff - 2) <= j <= landing_f + 2:
                    x, y_pt, _ = active[min(n + 1, 150)]
                    u, v, _ = screen[i, min(150, n + 1)] - screen[i, max(0, n - 1)]
                    ang = atan2(v, u)
                    half_deg = round(degrees(ang) * 2.0) % 720
                    plane_op = fade * ease((landing_f + 2 - j) / 3)
                    paste(beacon, x - 48, y_pt - 48, plane_op)
                    paste(
                        plane_sprite(half_deg),
                        x - (26 if portrait else 20),
                        y_pt - (26 if portrait else 20),
                        plane_op,
                    )
        aw_s, aw_e = outro_tl["awards"]
        if aw_s <= f < aw_e:
            aw_len = aw_e - aw_s
            aw_fo = max(10, round(18 * min(1.0, aw_len / 164.0)))
            awards(f - aw_s, screen[feature], ease((aw_e - f) / aw_fo), aw_len)
        if cal_enabled and cal_tl["start"] <= f < cal_tl["end"]:
            calendar_view(f - cal_tl["start"], screen)
        if f >= outro_tl["recap"]["start"]:
            recap(f - outro_tl["recap"]["start"], screen, f)
        if f >= freeze_start:
            # The summary is fully visible and static, including labels and lighting.
            frozen = ct.create_string_buffer(buf.raw, len(buf))
        return buf

    frame.camera_at = camera_and_light
    return frame
