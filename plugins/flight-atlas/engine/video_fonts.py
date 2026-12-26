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
    def render(s, n, c, b, outline=False, shadow=True):
        fam = pick(s, n, b)
        sz = n * 6
        chunks = []
        x = 0
        for part in re.findall(r"[A-Za-z0-9.,/ +-]+|[^A-Za-z0-9.,/ +-]+", s or " "):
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
            d.text((x + pad - l, (20 if shadow else 18) - t), p, c, ft, anchor="ls")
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
