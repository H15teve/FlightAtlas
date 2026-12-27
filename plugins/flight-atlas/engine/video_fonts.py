"""Typography for the annual video. CJK body fonts remain local to the user."""
from functools import lru_cache
from pathlib import Path
import os
import re

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ASSETS = Path(__file__).resolve().parents[1] / "assets" / "fonts"


def misans_path(bold=False):
    """Find static MiSans faces, including per-user Windows installations."""
    name = "MiSans-Bold.ttf" if bold else "MiSans-Regular.ttf"
    candidates = [Path.home() / "Library/Fonts" / name, Path.home() / ".local/share/fonts" / name]
    if os.environ.get("LOCALAPPDATA"):
        candidates.insert(0, Path(os.environ["LOCALAPPDATA"]) / "Microsoft/Windows/Fonts" / name)
    for path in [p for p in candidates if p.is_file()] + [name]:
        try:
            return str(ImageFont.truetype(path, 16).path)
        except OSError:
            continue
    return None


@lru_cache(180)
def face(name, size, weight=700):
    ft = ImageFont.truetype(ASSETS / (name + ".ttf"), size)
    if name in ("orbitron", "jetbrainsmono", "spacegrotesk"):
        ft.set_variation_by_axes([weight])
    return ft


# Event symbols are part of the artwork. System CJK fonts often lack these glyphs.
EVENT_ICONS = "👋🛫🎂👴"


@lru_cache(None)
def event_icon(symbol, size):
    icon = Image.new("RGBA", (100, 100))
    g = ImageDraw.Draw(icon)
    gold, cream = "#ffd17e", "#fff0bf"
    if symbol == "👋":
        for x, y in [(23, 37), (34, 23), (47, 17), (60, 23)]:
            g.line((x, y, x + 10, 57), fill=gold, width=11)
            g.ellipse((x - 5, y - 5, x + 5, y + 5), fill=gold)
        g.ellipse((29, 45, 77, 91), fill=gold)
        g.line((70, 69, 83, 41), fill=gold, width=12)
        g.ellipse((77, 35, 89, 47), fill=gold)
        g.arc((6, 40, 41, 82), 120, 195, fill=cream, width=5)
        g.arc((49, 5, 88, 40), 275, 345, fill=cream, width=5)
    elif symbol == "🛫":
        g.polygon([(6,43),(16,38),(29,44),(45,34),(18,15),(28,10),(63,24),
                   (82,13),(93,13),(94,20),(86,27),(31,57),(20,57)], fill=gold)
        g.line((8, 79, 92, 79), fill=cream, width=6)
    elif symbol == "👴":
        hair, ink = "#f3f3ed", "#583d27"
        g.ellipse((5, 12, 95, 82), fill=hair)
        g.ellipse((2, 48, 98, 72), fill=gold)
        g.ellipse((14, 6, 86, 94), fill=gold)
        for x in (34, 66):
            g.arc((x-11, 35, x+11, 51), 195, 345, fill=hair, width=6)
            g.ellipse((x-4, 49, x+4, 59), fill=ink)
        g.arc((36, 57, 64, 79), 20, 160, fill=ink, width=4)
        g.arc((32, 15, 68, 28), 35, 145, fill="#d9954c", width=3)
    elif symbol == "🎂":
        for x in (27, 50, 73):
            g.line((x, 29, x, 49), fill=cream, width=7)
            g.ellipse((x - 6, 8, x + 6, 23), fill="#ffb339")
        g.rounded_rectangle((11, 43, 89, 81), 7, fill=gold)
        g.rounded_rectangle((11, 42, 89, 56), 6, fill=cream)
        for x in (22, 50, 78):
            g.ellipse((x - 7, 47, x + 7, 62), fill=cream)
        g.line((12, 70, 88, 70), fill="#ce7043", width=5)
        g.line((5, 90, 95, 90), fill=cream, width=6)
    else:
        raise ValueError(symbol)
    return icon.resize((size, size), Image.Resampling.LANCZOS)


def make_label(fonts, year):
    @lru_cache(128)
    def local_face(index, size):
        if index == 2 and Path(fonts[index]) == ASSETS / "spacegrotesk.ttf":
            return face("spacegrotesk", size)
        return ImageFont.truetype(fonts[index], size)

    def pick(s, n, b):
        if s in ("年度飞行回顾", "年度飞行之最", "飞行日历与足迹"):
            return "SmileySans-Oblique"
        if n == 26 and b == 2 and s == str(year):
            return "Bold"
        if "ATLAS" in s or "A T L A S" in s or n == 108 or re.fullmatch(r"[A-Z]{3}\s*→\s*[A-Z]{3}", s):
            return "orbitron"
        if n in (26, 60, 46, 21) and re.fullmatch(r"[/ 0-9]+", s) and b:
            return "orbitron"
        if re.fullmatch("[A-Z]{3}", s):
            return "iata"
        if " km " in s or re.search(r"[A-Z0-9]{2}\d{3,4}$", s) or re.match(r"^[AB]\d{3}", s):
            return "jetbrainsmono"
        if b == 2 or s == "AIRLINE":
            return "spacegrotesk"
        return "Bold" if b else "Regular"

    @lru_cache(1024)
    def render(s, n, c, b, outline=False, shadow=True, *, stroke_width=0):
        fam = pick(s, n, b)
        sz = n * 6
        chunks = []
        x = 0
        for part in re.findall(rf"[{EVENT_ICONS}]\ufe0f?|[A-Za-z0-9.,/ +-]+|[^{EVENT_ICONS}A-Za-z0-9.,/ +-]+", s or " "):
            if part[0] in EVENT_ICONS:
                # Align the icon with the visible CJK glyphs on the same baseline.
                left = round(x + sz * 0.12)
                chunks.append((left, part[0], None, (0, -round(sz * 0.87), sz, round(sz * 0.13))))
                x = left + sz
                continue
            name = fam
            if fam in ("orbitron", "jetbrainsmono", "spacegrotesk") and not re.match(
                "[a-zA-Z0-9.,/ +-]", part
            ):
                name = "Bold" if b else "Regular"
            if name == "SmileySans-Oblique":
                sz = round(n * 6.75)
            if name in ("Regular", "Bold", "iata"):
                ft = local_face(("Regular", "Bold", "iata").index(name), sz)
            else:
                ft = face(name, sz, 600 if name == "jetbrainsmono" else 700)
            box = ft.getbbox(part, anchor="ls")
            chunks.append((x, part, ft, box))
            x += ft.getlength(part)
        l = min(x + bb[0] for x, p, f, bb in chunks)
        r = max(x + bb[2] for x, p, f, bb in chunks)
        t = min(bb[1] for x, p, f, bb in chunks)
        bot = max(bb[3] for x, p, f, bb in chunks)
        pad = 24 if shadow else 18
        fg = Image.new("RGBA", (round(r - l) + pad * 2, bot - t + (54 if shadow else 36)))
        d = ImageDraw.Draw(fg)
        for x, p, ft, bb in chunks:
            pos = (x + pad - l, (20 if shadow else 18) - t)
            if ft is None:
                fg.alpha_composite(event_icon(p, bb[2]), (round(pos[0]), pos[1] + bb[1]))
            else:
                d.text(pos, p, c, ft, anchor="ls", stroke_width=stroke_width, stroke_fill=c)
        if shadow:
            sh = Image.new("RGBA", fg.size, (3, 9, 18, 0))
            alpha = Image.new("L", fg.size)
            alpha.paste(fg.getchannel("A").point(lambda k: k * 0.86), (0, max(4, min(11, round(n * 0.36)))))
            sh.putalpha(alpha.filter(ImageFilter.GaussianBlur(max(3, min(9, round(n * 0.3))))))
            fg = Image.alpha_composite(sh, fg)
        return np.ascontiguousarray(fg.resize((fg.width // 2, fg.height // 2), Image.Resampling.LANCZOS))

    return render


if __name__ == "__main__":
    for bold in (False, True):
        print("MiSans", "Bold" if bold else "Regular", misans_path(bold) or "missing")
