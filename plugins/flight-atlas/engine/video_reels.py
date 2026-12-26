"""Vertical glyph reels. Rows are measured offsets at 60000/1001 Hz, in 126 px slots."""
from pathlib import Path
from functools import lru_cache
from random import Random
import json
from PIL import Image, ImageDraw
import numpy as np
from video_plan import ease

MOTION = np.array(
    json.loads((Path(__file__).resolve().parents[1] / "assets/data/video_roll.json").read_text("utf8"))
)


@lru_cache(512)
def glyph(font, char, h):
    num = char.isdigit()
    ft = font(round(h * (1.12 if num else 1.01)), 2 if num else True)
    if num:
        x, y, r, b = ft.getbbox(char)
        im = Image.new("RGBA", (r - x + 12, b - y + 12))
        ImageDraw.Draw(im).text((6 - x, 6 - y), char, font=ft, fill="#fafcff")
        return im.crop(im.getbbox())
    # Retain the typeface's original side bearings, baseline and vertical metrics.
    width = round(1.14 * h)
    im = Image.new("RGBA", (width, 2 * h))
    ImageDraw.Draw(im).text((width / 2, h - round(0.05 * h)), char, anchor="mm", font=ft, fill="#fafcff")
    return im


CITIES = "东京 纽约 孟买 德里 上海 开罗 大阪 北京 巴黎 首尔 广州 伦敦 利马 深圳 武汉 香港 天津 台北 曼谷 重庆 费城 沈阳 悉尼 河内 成都 西安 南京 贵阳 釜山 柏林 罗马 雅典 大连 杭州 米兰 昆明 青岛 福冈 高雄 郑州 福州 长沙 札幌 厦门 仙台 南宁 宁波 京都 汉堡 华沙 长春 南昌 合肥 温州 济南 兰州".split()
CITIES += "圣保罗 洛杉矶 马尼拉 莫斯科 雅加达 芝加哥 迈阿密 马德里 多伦多 新加坡 巴塞罗那 圣彼得堡 波士顿 墨尔本 哈尔滨 乌鲁木齐 旧金山".split()


@lru_cache(128)
def sequences(year, name):
    rng = Random(str(year) + "/" + name)
    cities = [x for x in CITIES if x != name]
    result = []
    for distance in MOTION[0]:
        remaining = round(abs(distance) / 126) - 1
        words = []
        while remaining:
            options = [c for c in cities if len(c) <= remaining and remaining - len(c) != 1]
            c = rng.choice(options)
            words.append(c)
            cities.remove(c)
            remaining -= len(c)
        result.append(tuple(words))
    # Keep a recognizable pair on the longest upward strip.
    if name not in ("名古屋", "札幌") and sum(map(len, result[5][-2:])) == 5:
        result[5] = result[5][:-2] + ("名古屋", "札幌")
    return tuple(result)


def roll(font, paste, year, name, w, t, top, op):
    if op <= 0:
        return
    n = len(name)
    m = max(4, n)
    mapping = {
        4: [0, 1, 5, 6],
        5: [0, 1, 2, 5, 6],
        6: [0, 1, 2, 4, 5, 6],
        7: [0, 1, 2, 3, 5, 6, 7],
        8: list(range(8)),
    }.get(m, [i % 8 for i in range(m)])
    start = (m - 4) // 2
    end = (m - n) // 2
    h = max(3, round(3 * min(76 if w == 720 else 70, (w * 0.87) / (m * 1.14))))
    gap = 1.14 * h
    f = min(len(MOTION) - 1, max(0, (t - 1.05) * 60000 / 1001))
    p = MOTION[int(f)] * (1 - f % 1) + MOTION[min(len(MOTION) - 1, int(f) + 1)] * (f % 1)
    p = p * (1 - ease((f - 188) / 24))
    pad = ease(f / 42)
    settle = ease((f - 115) / 60)
    strips = sequences(year, name)
    year = str(year).zfill(4)
    for i, k in enumerate(mapping):
        # Quantise the total trip to full glyph steps so the year is centered at rest.
        count = round(abs(MOTION[0, k]) / 126)
        v = count * p[k] / MOTION[0, k]
        direction = np.sign(MOTION[0, k])
        extent = round(h * 2.12)
        width = round(gap)
        tile = Image.new("RGBA", (width, extent))
        for j in range(max(0, int(v) - 1), min(count, int(v) + 2) + 1):
            if j == count:
                c = str(year)[i - start] if start <= i < start + 4 else ""
            elif j == 0:
                c = name[i - end] if end <= i < end + n else ""
            # Both directions count down from the year to the target glyph.
            # Screen direction affects y only, never the chronological word order.
            else:
                c = "".join(strips[k])[count - 1 - j]
            if not c:
                continue
            im = glyph(font, c, h)
            y = round((extent - im.height) / 2 + direction * (v - j) * extent)
            tile.alpha_composite(im, ((width - im.width) // 2, y))
        x0 = (i - start - 1.5) * 0.94
        x1 = i - (m - 1) / 2
        x2 = i - end - (n - 1) / 2
        x = (x0 * (1 - pad) + x1 * pad) * (1 - settle) + x2 * settle
        arr = np.asarray(tile).copy()
        for q in range(min(10, extent // 2)):
            arr[[q, -1 - q], :, 3] = (arr[[q, -1 - q], :, 3] * (q / 10)).astype("uint8")
        paste(
            arr,
            w / 2 + (gap * x - width / 2) / 3,
            top + 105 - extent / 6,
            op * (1 if start <= i < start + 4 else ease((f - 10) / 22)),
        )
