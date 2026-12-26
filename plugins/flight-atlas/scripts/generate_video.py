"""Offline annual replay. Only --download-textures, --online-tpm and --online-weather use the network."""
import argparse, ctypes as ct, hashlib, io, json, os, shutil, subprocess, sys, tempfile, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))
from carriers import AIRLINES
from video_plan import FPS, SIZES, birthday, plan, video_size
from generate_report import _local_asset

NASA = "https://assets.science.nasa.gov/content/dam/science/esd/eo/images/"
TEXTURES = {
    "day.jpg": (
        "bmng/bmng-topography-bathymetry/june/world.topo.bathy.200406.3x5400x2700.jpg",
        "d37ab2654ce7181cf869455bb7cb8dbad9edc2075a0751d030544f90c55b4d37",
        (5400, 2700),
    ),
    "earth.jpg": (
        "imagerecords/144000/144898/BlackMarble_2016_3km.jpg",
        "230aac448ae68c358be433dd518888cccb3a85ccf66f7b44326441c324ad6725",
        (13500, 6750),
    ),
}


def parser():
    p = argparse.ArgumentParser(description="Flight Atlas 年度飞行视频")
    p.add_argument("--input", "--history", type=Path, required=True)
    p.add_argument("--config", type=Path)
    p.add_argument("--output", type=Path, required=True, help="新的私有输出目录")
    p.add_argument("--year", type=int, required=True)
    p.add_argument("--dark-mode", action="store_true", help="将白昼日照降至 55%，夜面保持原样")
    p.add_argument("--globe-brightness", type=float, metavar="0..1", help="白昼日照比例，覆盖暗黑模式的默认值")
    p.add_argument("--camera", choices=["auto", "overview", "follow"], default="auto")
    p.add_argument("--city-labels", action=argparse.BooleanOptionalAction, default=None, help="沿途中文城市名，默认仅跟随镜头显示")
    p.add_argument("--orientation", choices=["landscape", "portrait"], default="landscape")
    p.add_argument("--resolution", type=str.lower, choices=SIZES, default="1080p")
    p.add_argument("--birthday", type=birthday, metavar="[YYYY-]MM-DD")
    p.add_argument("--user-id", help="可选封面用户 ID 或昵称（仅显式提供时显示，优先于配置中的 user_id）")
    p.add_argument("--distance-source", choices=["export", "tpm", "export-then-tpm"])
    p.add_argument("--tpm-cache", type=Path)
    p.add_argument("--online-tpm", action="store_true")
    p.add_argument("--weather-cache", type=Path, help="带来源的私人历史气温缓存 JSON")
    p.add_argument("--online-weather", action="store_true", help="显式授权联网查询 IEM METAR 与 Open-Meteo 补全历史气温缓存")
    p.add_argument("--duration-source", choices=["report", "clocks"], default="report")
    p.add_argument("--textures", type=Path, default=Path.home() / ".cache" / "flightatlas" / "textures")
    p.add_argument("--download-textures", action="store_true")
    p.add_argument("--iata-font", type=Path)
    p.add_argument("--font", type=Path)
    p.add_argument("--bold-font", type=Path)
    logo_group = p.add_mutually_exclusive_group()
    logo_group.add_argument("--no-logos", action="store_true")
    logo_group.add_argument("--logo-dir", type=Path, help="明确指定仅用于本地视频的透明标志目录，使用两位代码命名的 PNG 或 SVG")
    p.add_argument("--award-logo", type=Path, help="仅用于年度最常乘坐航司的透明长版 PNG 或 SVG")
    p.add_argument("--aircraft-photo", action="append", default=[], metavar="ICAO=PATH",
                   help="年度机型照片，例如 B738=plane.png，可重复指定。建议使用透明 PNG")
    ap_photo_group = p.add_mutually_exclusive_group()
    ap_photo_group.add_argument("--airport-photo", type=Path, default=None, help="明确指定仅用于本地视频的机场实景照片（JPG/PNG/WebP），自动居中裁切为圆角卡片")
    ap_photo_group.add_argument("--no-airport-photo", action="store_true", help="不显示机场照片，强制使用三字码徽章")
    p.add_argument("--airport-photo-focus", default=None, metavar="X,Y", help="可选机场照片裁剪重心，格式 X,Y（范围 0..1，默认 0.5,0.5；Y 越小越偏上取景）")
    bgm_group = p.add_mutually_exclusive_group()
    bgm_group.add_argument("--bgm", type=Path, help="可选自定义背景音乐文件路径（支持 FLAC/MP3/WAV/OGG/M4A 等）；未指定时默认使用插件内置公有领域配乐")
    bgm_group.add_argument("--no-bgm", action="store_true", help="关闭背景音乐，输出静音视频")
    p.add_argument("--bgm-fade-in", type=float, default=None, metavar="SECONDS", help="背景音乐开头渐入时长（秒，默认 2.0）")
    p.add_argument("--bgm-fade-out", type=float, default=None, metavar="SECONDS", help="背景音乐结尾渐出时长（秒，默认 3.5）")
    p.add_argument("--renderer", choices=["auto", "gpu", "cpu"], default="auto", help="地球渲染后端：auto 优先 D3D11 GPU，失败回退 CPU")
    p.add_argument("--encoder", choices=["libx264", "h264_qsv", "h264_nvenc"], default="libx264")
    p.add_argument("--frame-range", metavar="START:END", help="仅渲染指定半开帧区间 [START, END) 为 MP4")
    p.add_argument("--no-seasons", action="store_true", help="关闭季节分章转场")
    p.add_argument("--no-calendar", action="store_true", help="关闭片尾飞行日历与足迹镜头")
    p.add_argument("--no-extra-events", action="store_true", help="关闭新增故事和额外彩蛋（仍保持生日按日去重）")
    p.add_argument("--no-stories", action="store_true", help="仅关闭长故事与回放，保留普通短彩蛋（最长/最短/温差/候机/具体晚到）")
    p.add_argument("--pace", choices=["compact", "normal", "relaxed"], default=None, help="视频节奏档位（默认 normal；被 --target-duration 覆盖）")
    p.add_argument("--target-duration", type=float, default=None, metavar="SECONDS", help="目标成片时长（秒），按可读下限反推时间轴缩放")
    p.add_argument("--annual-report", type=Path, help="可选年度盘点补充 JSON")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--plan-only", action="store_true")
    group.add_argument("--preview", action="store_true")
    return p


def parse_frame_range(value, total):
    if not value:
        return 0, total
    parts = value.split(":")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        raise ValueError("--frame-range 格式应为 START:END（非负整数）")
    start, end = int(parts[0]), int(parts[1])
    if not (0 <= start < end <= total):
        raise ValueError(f"--frame-range 超出总帧数范围 0..{total}")
    return start, end


def texture_files(args):
    for name, (url, digest, shape) in TEXTURES.items():
        path = args.textures / name
        if not path.exists():
            if not args.download_textures:
                raise ValueError(f"缺少 {path}。提供原版贴图或允许 --download-textures")
            with urllib.request.urlopen(NASA + url, timeout=90) as response:
                data = response.read(32 * 1024**2)
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError(f"NASA 贴图校验失败 {name}")
            path.parent.mkdir(exist_ok=True, parents=True)
            with path.open("xb") as f:
                f.write(data)

        yield path, shape


def font_paths(args):
    from fonts import font_path
    from video_fonts import ASSETS, misans_path

    def body(bold=False):
        env = "FLIGHT_ATLAS_FONT_BOLD" if bold else "FLIGHT_ATLAS_FONT"
        if not os.environ.get(env):
            path = misans_path(bold)
            if path:
                return path
        return font_path(bold=bold)

    regular = str(args.font or body())
    try:
        bold = str(args.bold_font or args.font or body(True))
    except ValueError:
        bold = regular
    return regular, bold, str(args.iata_font or ASSETS / "spacegrotesk.ttf")


def read_logo(file, airline):
    from PIL import Image

    if file.suffix.lower() == ".svg":
        js = "require('sharp')(process.argv[1],{density:240}).resize(900,450,{fit:'inside'}).png().toBuffer().then(b=>process.stdout.write(b))"
        file = io.BytesIO(subprocess.check_output(["node", "-e", js, str(file)], cwd=ROOT))
    with Image.open(file) as src:
        im = src.convert("RGBA")
    box = im.getchannel("A").getbbox()
    if not box:
        raise ValueError(f"{airline} 标志完全透明")
    return im.crop(box)


def award_wordmark(path, airline):
    import numpy as np
    from PIL import Image, ImageFilter

    if path.suffix.lower() not in (".png", ".svg"):
        raise ValueError("长版航司标志应使用透明 PNG 或 SVG")
    im = read_logo(Path(_local_asset(path.resolve(), ROOT, True)), airline)
    if im.getchannel("A").getextrema()[0] == 255:
        raise ValueError("长版航司标志需要透明背景")
    im.thumbnail((462, 153), Image.Resampling.LANCZOS)
    pad = 25
    plate = Image.new("RGBA", (im.width + 2 * pad, im.height + 2 * pad))
    mask = Image.new("L", plate.size)
    mask.paste(im.getchannel("A"), (pad, pad))
    for radius, gain in ((10, 1.2), (3, 1.85)):
        glow = Image.new("RGBA", plate.size, (215, 235, 255, 255))
        glow.putalpha(mask.filter(ImageFilter.GaussianBlur(radius)).point(lambda v: min(235, int(v * gain))))
        plate.alpha_composite(glow)
    plate.alpha_composite(im, (pad, pad))
    return np.asarray(plate)


def resolve_award_assets(args, result):
    from models import CODE_FAMILY
    from PIL import Image, ImageOps
    import numpy as np
    import re

    audit = result["audit"]
    airline = audit["top_airlines"][0][0]
    path = args.award_logo
    if path and args.no_logos:
        raise ValueError("--award-logo 与 --no-logos 不能同时使用")
    if not path and args.logo_dir:
        code = result["config"].get("airline_codes", {}).get(airline, {"卡塔尔航空": "QR", **AIRLINES}.get(airline))
        if code and re.fullmatch("[A-Z0-9]{2}", code):
            base = args.logo_dir.resolve()
            for ext in ("png", "svg"):
                candidate = (base / f"{code}-wide.{ext}").resolve()
                if not candidate.is_relative_to(base):
                    raise ValueError("长版标志不能指向目录外")
                if candidate.is_file():
                    path = candidate
                    break
    if path:
        result["award_logo"] = award_wordmark(path, airline)
        audit["award_logo"] = {"airline": airline, "source": path.name}

    photos = {}
    for spec in args.aircraft_photo:
        raw, sep, name = spec.partition("=")
        code = raw.strip().upper()
        if not sep or not name or code not in CODE_FAMILY or code in photos:
            raise ValueError("--aircraft-photo 需要唯一的机型代码和路径，例如 B738=plane.png")
        photos[code] = Path(name)
    result["aircraft_photos"] = {}
    for group in audit["aircraft_awards"]:
        code = group["winners"][0]["model"]
        path = photos.get(code)
        group["art"] = "silhouette"
        if not path:
            continue
        if path.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp") or not path.is_file():
            raise ValueError(f"{code} 飞机照片不存在或格式不支持")
        with Image.open(path) as src:
            image = ImageOps.exif_transpose(src).convert("RGBA")
        box = image.getchannel("A").getbbox()
        if not box:
            raise ValueError(f"{code} 飞机照片完全透明")
        image = image.crop(box)
        image.thumbnail((543, 204) if group["category"] == "宽体机" else (480, 195), Image.Resampling.LANCZOS)
        result["aircraft_photos"][code] = np.asarray(image)
        group.update(art="photo", source=path.name)


def logos(result, args):
    import numpy as np
    from PIL import Image, ImageFilter

    config = result["config"]
    sprites = {}
    evidence = {}
    result["audit"]["logos"] = evidence
    if args.no_logos or (args.award_logo and not args.logo_dir and not config.get("logos")):
        return sprites

    def resized(im, w, h):
        scale = min(w / im.width, h / im.height)
        return im.resize(
            (max(1, round(im.width * scale)), max(1, round(im.height * scale))), Image.Resampling.LANCZOS
        )

    def dark_backdrop_guard(im):
        """Add a subtle cool aura only when a transparent logo is too dark for #050e1a."""
        arr = np.asarray(im, dtype=np.float32)
        mask = arr[:, :, 3] > 32
        if not np.any(mask):
            return im
        luma = float(np.mean(0.299 * arr[mask, 0] + 0.587 * arr[mask, 1] + 0.114 * arr[mask, 2]))
        if luma >= 85.0:
            return im
        strength = min(0.72, max(0.18, (85.0 - luma) / 85.0 * 0.72))
        pad = 10
        padded = Image.new("RGBA", (im.width + pad * 2, im.height + pad * 2), (0, 0, 0, 0))
        padded.alpha_composite(im, (pad, pad))
        glow_alpha = (
            padded.getchannel("A")
            .filter(ImageFilter.MaxFilter(5))
            .filter(ImageFilter.GaussianBlur(2.6))
            .point(lambda v: int(v * strength))
        )
        aura = Image.new("RGBA", padded.size, (232, 244, 255, 0))
        aura.putalpha(glow_alpha)
        return Image.alpha_composite(aura, padded)

    for airline in sorted({r["airline"] for r in result["rows"]}):
        code = config.get("airline_codes", {}).get(airline, {"卡塔尔航空": "QR", **AIRLINES}.get(airline))
        proof = config.get("logo_evidence", {}).get(code, {})
        path = config.get("logos", {}).get(code)
        if args.logo_dir:
            import re

            if not code or not re.fullmatch("[A-Z0-9]{2}", code):
                raise ValueError(f"{airline} 缺少有效两位代码")
            base_dir = args.logo_dir.resolve()
            png_path = (base_dir / (code + ".png")).resolve()
            svg_path = (base_dir / (code + ".svg")).resolve()
            candidate = png_path if png_path.exists() or not svg_path.exists() else svg_path
            if not candidate.is_relative_to(base_dir):
                raise ValueError("标志不能指向目录外")
            path = candidate
            proof = {
                "source": path.name,
                "basis": "Explicit personal video assets. No redistribution rights inferred.",
            }
        elif (
            not path
            or not all(proof.get(k) for k in ("source", "credit", "license"))
            or any(proof.get(k) is not True for k in ("accepted_by_user", "rights_confirmed"))
        ):
            raise ValueError(f"{airline} 缺少已确认标志或授权记录。补充配置，或明确选择 --no-logos")
        im = read_logo(Path(_local_asset(path, result["base"], True)), airline)
        small = Image.new("RGBA", (114, 114))
        art = dark_backdrop_guard(resized(im, 90, 78))
        art = resized(art, 108, 108) if art.width > 114 or art.height > 114 else art
        small.alpha_composite(art, ((114 - art.width) // 2, (114 - art.height) // 2))
        large = dark_backdrop_guard(resized(im, 468, 193))
        sprites[airline] = (np.ascontiguousarray(small), np.ascontiguousarray(large))
        evidence[code] = proof
    return sprites


def compile_globe(folder, want_gpu=True, portrait=False):
    compiler = shutil.which("g++") or shutil.which("clang++")
    if not compiler:
        raise ValueError("视频需要支持 C++17 的 g++ 或 clang++")
    dest = folder / ("globe.dll" if os.name == "nt" else "globe.so")
    src = str(ROOT / "engine" / "video_globe.cpp")
    built_gpu = False
    if os.name == "nt" and want_gpu:
        gpu_cmd = [
            compiler,
            *(["-DFLIGHTATLAS_PORTRAIT"] if portrait else []),
            "-std=c++17",
            "-O3",
            "-shared",
            "-DFLIGHTATLAS_D3D11",
            "-o",
            str(dest),
            src,
            "-pthread",
            "-static",
            "-ld3d11",
            "-ld3dcompiler",
            "-ldxgi",
        ]
        if subprocess.run(gpu_cmd, check=False).returncode == 0:
            built_gpu = True
    if not built_gpu:
        command = [
            compiler,
            *(["-DFLIGHTATLAS_PORTRAIT"] if portrait else []),
            "-std=c++17",
            "-O3",
            "-shared",
            "-o",
            str(dest),
            src,
        ]
        if os.name != "nt":
            command.append("-fPIC")
        command.append("-pthread")
        if os.name == "nt":
            command += ["-static"]
        subprocess.run(command, check=True)
    lib = ct.CDLL(str(dest))
    lib.render.argtypes = [ct.c_void_p] * 4
    lib.shade_overlay.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_int, ct.c_int, ct.c_int] + [ct.c_float] * 4
    lib.shade_overlay.restype = None
    lib.render.restype = lib.path.restype = lib.paste.restype = None
    if hasattr(lib, "rgb_to_yuv420p"):
        lib.rgb_to_yuv420p.argtypes = [ct.c_void_p, ct.c_void_p]
        lib.rgb_to_yuv420p.restype = None
    lib.gpu_init.argtypes = [ct.c_char_p, ct.c_char_p]
    lib.gpu_init.restype = ct.c_int
    lib.gpu_render.argtypes = [ct.c_void_p, ct.c_void_p]
    lib.gpu_render.restype = ct.c_int
    lib.gpu_release.argtypes = []
    lib.gpu_release.restype = None
    lib.gpu_name.argtypes = [ct.c_char_p, ct.c_int]
    lib.gpu_name.restype = ct.c_int
    return lib


def verified_bytes(path):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != TEXTURES[path.name][1]:
        raise ValueError("贴图已改变")
    return data


def pixels(files):
    from PIL import Image

    # Only read the pinned, hash-checked NASA JPEGs above.
    for path, shape in files:
        import warnings

        with warnings.catch_warnings():
            data = verified_bytes(path)
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            im = Image.open(io.BytesIO(data))
        with im:
            if im.size != shape:
                raise ValueError(f"{path.name} 贴图尺寸不符")
            yield im.convert("RGB").tobytes()


DEFAULT_BGM = ROOT / "assets" / "audio" / "default_bgm.ogg"


def resolve_bgm(args, result):
    import math

    config = result.get("config") or {}
    raw_in = getattr(args, "bgm_fade_in", None)
    raw_out = getattr(args, "bgm_fade_out", None)
    fade_in = float(config.get("bgm_fade_in", 2.0) if raw_in is None else raw_in)
    fade_out = float(config.get("bgm_fade_out", 3.5) if raw_out is None else raw_out)
    if not math.isfinite(fade_in) or fade_in < 0.0:
        raise ValueError("--bgm-fade-in 需为非负有限数值（秒）")
    if not math.isfinite(fade_out) or fade_out < 0.0:
        raise ValueError("--bgm-fade-out 需为非负有限数值（秒）")

    if getattr(args, "no_bgm", False):
        info = {"enabled": False, "mode": "none", "path": None, "source": None, "fade_in": 0.0, "fade_out": 0.0}
    elif getattr(args, "bgm", None) is not None:
        path = Path(args.bgm).expanduser()
        if not path.is_file():
            raise ValueError(f"找不到背景音乐文件：{path}")
        info = {"enabled": True, "mode": "custom", "path": path, "source": path.name, "fade_in": fade_in, "fade_out": fade_out}
    elif config.get("bgm") is False:
        info = {"enabled": False, "mode": "none", "path": None, "source": None, "fade_in": 0.0, "fade_out": 0.0}
    elif isinstance(config.get("bgm"), str) and config["bgm"].strip():
        raw_cfg_bgm = Path(config["bgm"].strip()).expanduser()
        path = (raw_cfg_bgm if raw_cfg_bgm.is_absolute() else (Path(result["base"]) / raw_cfg_bgm)).resolve()
        if not path.is_file():
            raise ValueError(f"找不到配置中的背景音乐文件：{path}")
        info = {"enabled": True, "mode": "custom", "path": path, "source": path.name, "fade_in": fade_in, "fade_out": fade_out}
    else:
        if not DEFAULT_BGM.is_file():
            raise ValueError(f"缺少插件内置默认背景音乐：{DEFAULT_BGM}")
        info = {"enabled": True, "mode": "builtin", "path": DEFAULT_BGM, "source": DEFAULT_BGM.name, "fade_in": fade_in, "fade_out": fade_out}

    if info["enabled"]:
        result["audit"]["bgm"] = {
            "enabled": True,
            "mode": info["mode"],
            "source": info["source"],
            "fade_in_seconds": round(info["fade_in"], 2),
            "fade_out_seconds": round(info["fade_out"], 2),
        }
    else:
        result["audit"]["bgm"] = {"enabled": False, "mode": "none"}
    return info


# The year and subtitle have finished fading in, and the reel has not moved yet.
COVER_FRAME = round(2 * FPS / 3)


def attach_cover(output, index=COVER_FRAME, *, poster=None):
    """Embed one JPEG without re-encoding or extending the main video/audio."""
    output = Path(output)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        cover = Path(tmp) / "cover.jpg"
        tagged = Path(tmp) / "tagged.mp4"
        if poster is None:
            subprocess.run([
                "ffmpeg", "-v", "error", "-i", str(output), "-map", "0:V:0",
                "-vf", f"select=eq(n\\,{index})", "-frames:v", "1", "-q:v", "2", str(cover),
            ], check=True)
        else:
            poster.save(cover, quality=95)
        subprocess.run([
            "ffmpeg", "-v", "error", "-i", str(output), "-i", str(cover),
            "-map", "0:V:0", "-map", "0:a?", "-map", "1:v:0", "-c", "copy",
            "-disposition:v:1", "attached_pic", "-movflags", "+faststart", str(tagged),
        ], check=True)
        streams = json.loads(subprocess.check_output([
            "ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
            "stream=width,height,nb_frames:stream_disposition=attached_pic", "-of", "json", str(tagged),
        ]))["streams"]
        if len(streams) != 2 or not streams[1]["disposition"]["attached_pic"] or any(
            streams[0][key] != streams[1][key] for key in ("width", "height")
        ):
            raise ValueError("MP4 封面缺失或尺寸不符")
        tagged.replace(output)


def encode(args, result, frame, output, lib=None, bgm=None):
    import time

    width, height = video_size(args)
    raw_size = "%dx%d" % video_size(args, "4k")
    ffmpeg = shutil.which("ffmpeg")
    probe = shutil.which("ffprobe")
    if not ffmpeg or not probe:
        raise ValueError("视频编码需要 FFmpeg 和 ffprobe")
    if args.encoder == "libx264":
        settings = ["-crf", "16", "-preset", "veryfast", "-pix_fmt", "yuv420p"]
    elif args.encoder == "h264_nvenc":
        settings = ["-cq", "16", "-preset", "p4", "-rc", "vbr", "-b:v", "0", "-pix_fmt", "yuv420p"]
    else:
        settings = ["-global_quality", "16", "-preset", "fast", "-pix_fmt", "nv12"]
    direct_yuv = (
        args.resolution == "4k"
        and args.encoder in ("h264_nvenc", "libx264")
        and lib is not None
        and hasattr(lib, "rgb_to_yuv420p")
    )
    if direct_yuv:
        input_args = [
            "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", raw_size, "-r", str(FPS),
            "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
            "-i", "-",
        ]
        vf_args = []
    elif args.resolution == "4k":
        input_args = ["-f", "rawvideo", "-pix_fmt", "rgb24", "-s", raw_size, "-r", str(FPS), "-i", "-"]
        vf_args = ["-vf", "scale=out_color_matrix=bt709:flags=fast_bilinear"]
    else:
        input_args = ["-f", "rawvideo", "-pix_fmt", "rgb24", "-s", raw_size, "-r", str(FPS), "-i", "-"]
        vf_args = ["-vf", f"scale={width}:{height}:flags=lanczos:out_color_matrix=bt709"]
    total = result["audit"]["frames"]
    start_f, end_f = parse_frame_range(getattr(args, "frame_range", None), total)
    count = end_f - start_f
    audio_input_args = []
    audio_out_args = []
    if bgm and bgm.get("enabled") and bgm.get("path"):
        dur_s = count / FPS
        if dur_s >= 0.2:
            fi = min(float(bgm.get("fade_in", 2.0)), dur_s * 0.45)
            fo = min(float(bgm.get("fade_out", 3.5)), dur_s * 0.45)
        else:
            fi = fo = 0.0
        af_parts = [f"atrim=0:{dur_s:.6f}", "asetpts=PTS-STARTPTS"]
        if fi >= 0.05:
            af_parts.append(f"afade=t=in:st=0:d={fi:.4f}:curve=hsin")
        if fo >= 0.05:
            af_parts.append(f"afade=t=out:st={max(0.0, dur_s - fo):.6f}:d={fo:.4f}:curve=hsin")
        audio_input_args = ["-stream_loop", "-1", "-i", str(bgm["path"])]
        audio_out_args = [
            "-map", "0:v:0", "-map", "1:a:0",
            "-af", ",".join(af_parts),
            "-c:a", "aac", "-b:a", "320k", "-ar", "48000", "-ac", "2",
            "-shortest",
        ]
    command = [
        ffmpeg,
        "-v",
        "error",
        "-n",
        *input_args,
        *audio_input_args,
        *vf_args,
        "-colorspace",
        "bt709",
        "-color_primaries",
        "bt709",
        "-color_trc",
        "bt709",
        "-c:v",
        args.encoder,
        *settings,
        *audio_out_args,
        "-movflags",
        "+faststart",
        str(output),
    ]
    t0 = time.perf_counter()
    yuv_buf = ct.create_string_buffer(3840 * 2160 * 3 // 2) if direct_yuv else None
    # The scene mutates a single RGB buffer. Only the explicit final hold is static.
    freeze_start = result.get("timeline", {}).get("outro", {}).get("freeze", {}).get("start", total)
    with subprocess.Popen(command, stdin=subprocess.PIPE) as proc:
        try:
            for offset, i in enumerate(range(start_f, end_f)):
                rgb_buf = frame(i)
                if direct_yuv:
                    if i == start_f or i <= freeze_start:
                        lib.rgb_to_yuv420p(rgb_buf, yuv_buf)
                    proc.stdin.write(yuv_buf)
                else:
                    proc.stdin.write(rgb_buf)
                if offset % 300 == 0:
                    print(f"{offset}/{count}", flush=True)
        finally:
            proc.stdin.close()
    if proc.returncode:
        raise RuntimeError(f"{args.encoder} 编码失败")
    elapsed_s = time.perf_counter() - t0
    meta = json.loads(
        subprocess.check_output(
            [
                probe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height,nb_frames,r_frame_rate",
                "-of",
                "json",
                str(output),
            ]
        )
    )["streams"][0]
    if (meta["width"], meta["height"], int(meta["nb_frames"]), meta["r_frame_rate"]) != (
        width,
        height,
        count,
        "30/1",
    ):
        raise ValueError("输出分辨率、帧率或帧数不符")
    result["audit"]["encoded"] = meta
    result["audit"]["frame_range"] = [start_f, end_f]
    result["audit"]["performance"] = {
        "render_seconds": round(elapsed_s, 3),
        "frames_rendered": count,
        "ms_per_frame": round(elapsed_s / max(1, count) * 1000, 1),
        "fps": round(count / max(1e-6, elapsed_s), 2),
        "encoder": args.encoder,
    }


def parse_photo_focus(raw):
    import math

    if raw is None:
        return (0.5, 0.5)
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.split(",")]
        if len(parts) != 2:
            raise ValueError("--airport-photo-focus 格式应为 X,Y（例如 0.5,0.1）")
        try:
            fx, fy = float(parts[0]), float(parts[1])
        except ValueError as exc:
            raise ValueError("--airport-photo-focus 须为 0..1 的数值") from exc
    elif isinstance(raw, (list, tuple)) and len(raw) == 2:
        fx, fy = float(raw[0]), float(raw[1])
    else:
        raise ValueError("airport_photo_focus 需为 'X,Y' 或二元数组 [x, y]")
    if not (math.isfinite(fx) and math.isfinite(fy) and 0.0 <= fx <= 1.0 and 0.0 <= fy <= 1.0):
        raise ValueError("--airport-photo-focus 坐标需在 0..1 范围内")
    return (fx, fy)


def resolve_airport_photo_focus(args, result):
    raw = getattr(args, "airport_photo_focus", None)
    if raw is None:
        raw = (result.get("config") or {}).get("airport_photo_focus")
    return parse_photo_focus(raw)


def resolve_airport_photo(args, result):
    tops = result.get("tops") or []
    top_ap_code = tops[3][0][0] if len(tops) >= 4 and tops[3] else None
    config = result.get("config") or {}
    focus = resolve_airport_photo_focus(args, result)
    if getattr(args, "no_airport_photo", False):
        result["audit"]["airport_photo"] = {"enabled": False, "airport": top_ap_code, "mode": "iata_badge"}
        return None
    explicit = getattr(args, "airport_photo", None)
    if explicit is not None:
        path = Path(explicit).expanduser()
        if not path.is_file() or path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
            raise ValueError(f"找不到机场照片或格式不支持：{path}")
        result["audit"]["airport_photo"] = {
            "enabled": True,
            "airport": top_ap_code,
            "source": path.name,
            "focus": [round(focus[0], 3), round(focus[1], 3)],
            "evidence": {
                "source": path.name,
                "basis": "Explicit personal video asset. No redistribution rights inferred.",
            },
        }
        return path
    if top_ap_code and isinstance(config.get("airport_photos"), dict):
        ap_map = {str(k).upper(): v for k, v in config["airport_photos"].items() if isinstance(v, str) and v.strip()}
        raw_p = ap_map.get(top_ap_code.upper())
        if raw_p:
            ev_map = {
                str(k).upper(): v
                for k, v in (config.get("airport_photo_evidence") or {}).items()
                if isinstance(v, dict)
            }
            proof = ev_map.get(top_ap_code.upper(), {})
            if (
                not all(proof.get(k) for k in ("source", "credit", "license"))
                or any(proof.get(k) is not True for k in ("accepted_by_user", "rights_confirmed"))
            ):
                raise ValueError(
                    f"{top_ap_code} 机场照片缺少已确认授权记录。请通过 acquire_report_asset.py 补齐 airport_photo_evidence，或改用 --airport-photo / --no-airport-photo"
                )
            path = Path(_local_asset(raw_p, result["base"], False))
            result["audit"]["airport_photo"] = {
                "enabled": True,
                "airport": top_ap_code,
                "source": path.name,
                "focus": [round(focus[0], 3), round(focus[1], 3)],
                "evidence": proof,
            }
            return path
    result["audit"]["airport_photo"] = {"enabled": False, "airport": top_ap_code, "mode": "iata_badge"}
    return None


def build_airport_photo_card(path, focus=(0.5, 0.5)):
    if path is None:
        return None
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter, ImageOps

    w, h = 456, 204
    pad = 18
    with Image.open(path) as src:
        im = ImageOps.exif_transpose(src).convert("RGB")
    fitted = ImageOps.fit(
        im,
        (w, h),
        method=Image.Resampling.LANCZOS,
        centering=(float(focus[0]), float(focus[1])),
    ).convert("RGBA")
    mask_hi = Image.new("L", (w * 2, h * 2), 0)
    ImageDraw.Draw(mask_hi).rounded_rectangle((0, 0, w * 2 - 1, h * 2 - 1), radius=44, fill=255)
    mask = mask_hi.resize((w, h), Image.Resampling.LANCZOS)
    rounded = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    rounded.paste(fitted, (0, 0), mask)

    canvas = Image.new("RGBA", (w + pad * 2, h + pad * 2), (0, 0, 0, 0))
    sh = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    sh_mask = Image.new("L", (w * 2, h * 2), 0)
    ImageDraw.Draw(sh_mask).rounded_rectangle((0, 0, w * 2 - 1, h * 2 - 1), radius=44, fill=185)
    sh_alpha = sh_mask.resize((w, h), Image.Resampling.LANCZOS)
    sh_fill = Image.new("RGBA", (w, h), (2, 7, 15, 255))
    sh_fill.putalpha(sh_alpha)
    sh.paste(sh_fill, (pad, pad + 4), sh_alpha)
    sh = sh.filter(ImageFilter.GaussianBlur(6))
    canvas.alpha_composite(sh)
    canvas.alpha_composite(rounded, (pad, pad))

    bd_hi = Image.new("RGBA", (w * 2, h * 2), (0, 0, 0, 0))
    ImageDraw.Draw(bd_hi).rounded_rectangle((2, 2, w * 2 - 3, h * 2 - 3), radius=44, outline=(255, 224, 168, 125), width=6)
    canvas.alpha_composite(bd_hi.resize((w, h), Image.Resampling.LANCZOS), (pad, pad))
    return np.ascontiguousarray(canvas)


def render(args, result, work, stage, bgm=None, airport_photo_path=None):
    from PIL import Image
    from video_scene import make_scene

    files = list(texture_files(args))
    fonts = font_paths(args)
    sprites = logos(result, args)
    ap_card = build_airport_photo_card(airport_photo_path, focus=resolve_airport_photo_focus(args, result))
    want_gpu = getattr(args, "renderer", "auto") != "cpu"
    lib = compile_globe(work, want_gpu=want_gpu, portrait=args.orientation == "portrait")
    use_gpu = False
    try:
        # c_char_p retains the underlying immutable byte buffers during the render.
        textures = [ct.c_char_p(v) for v in pixels(files)]
        if want_gpu:
            use_gpu = bool(lib.gpu_init(textures[0], textures[1]))
            if getattr(args, "renderer", "auto") == "gpu" and not use_gpu:
                raise RuntimeError("D3D11 GPU 渲染器初始化失败；可改用 --renderer cpu 或 auto")
        if use_gpu:
            name_buf = ct.create_string_buffer(256)
            lib.gpu_name(name_buf, 256)
            result["audit"]["renderer"] = "d3d11: " + name_buf.value.decode("utf-8", errors="replace")
        else:
            result["audit"]["renderer"] = "cpu"
        frame = make_scene(result, lib, textures, fonts, sprites, use_gpu=use_gpu, airport_photo=ap_card)
        if not args.preview:
            output = stage / f"FlightAtlas-{args.year}-{args.resolution}.mp4"
            start, end = parse_frame_range(args.frame_range, result["audit"]["frames"])
            poster = None
            if not start <= COVER_FRAME < end:
                # A clipped export may omit the entire intro.
                poster = Image.frombytes("RGB", video_size(args, "4k"), frame(COVER_FRAME).raw)
                poster = poster.resize(video_size(args), Image.Resampling.LANCZOS)
            encode(args, result, frame, output, lib=lib, bgm=bgm)
            attach_cover(output, COVER_FRAME - start, poster=poster)
            result["audit"]["cover_frame"] = COVER_FRAME
        else:
            tl = result["timeline"]
            outro = tl["outro"]
            seg0 = tl["segments"][0]
            aw_s, aw_e = outro["awards"]
            frames = {
                COVER_FRAME, tl["intro"]["cam_blend_start"] // 2, tl["intro"]["title_end"] - 24,
                min(seg0["end"] - 1, seg0["start"] + max(10, (seg0["end"] - seg0["start"]) // 2)),
                (aw_s + aw_e) // 2,
                min(result["audit"]["frames"] - 1, (outro["recap"]["settled"] + outro["freeze"]["start"]) // 2),
            }
            season_trs = [tr for tr in tl["transitions"] if tr["kind"] == "season"]
            if season_trs:
                s0 = season_trs[0]
                frames.add((s0["blend_start"] + s0["blend_end"]) // 2)
            if outro["calendar"]["enabled"]:
                cal = outro["calendar"]
                m_s, m_e = cal["months"]
                frames.add(m_s + (m_e - m_s) * 7 // 12)
                frames.add((cal["hold"][0] + cal["hold"][1]) // 2)
            if outro["recap"].get("rotate"):
                sp_s, sp_e = outro["recap"]["spin"]
                frames.add((sp_s + sp_e) // 2)
                frames.add(min(result["audit"]["frames"] - 1, outro["freeze"]["start"] + 10))
            moments = {
                result["starts"][i] + cue["trigger"] + max(6, (cue["end"] - cue["trigger"]) // 2)
                for i, events in result["events"].items()
                for cue in events
            }
            for f in sorted(frames | moments):
                f = min(max(0, f), result["audit"]["frames"] - 1)
                image = Image.frombytes("RGB", video_size(args, "4k"), frame(f).raw)
                image.resize(video_size(args), Image.Resampling.LANCZOS).save(
                    stage / f"frame-{f:06}.jpg", quality=95
                )
    finally:
        if use_gpu:
            lib.gpu_release()
        if os.name == "nt":
            import _ctypes

            _ctypes.FreeLibrary(lib._handle)


def run(args):
    target = args.output.resolve()
    if target.exists():
        raise ValueError("请选择尚不存在的输出目录，不覆盖已有文件")
    if args.download_textures and args.textures.resolve().is_relative_to(target):
        raise ValueError("贴图缓存不能放在输出目录内")
    if args.online_tpm and not args.tpm_cache:
        raise ValueError("请显式指定 --tpm-cache")
    if args.online_tpm and args.tpm_cache.resolve().is_relative_to(target):
        raise ValueError("TPM 缓存不能放在新输出目录内")
    if args.online_weather and not args.weather_cache:
        raise ValueError("请显式指定 --weather-cache")
    if args.online_weather and args.weather_cache.resolve().is_relative_to(target):
        raise ValueError("历史天气缓存不能放在新输出目录内")
    result = plan(args)
    resolve_award_assets(args, result)
    bgm_info = resolve_bgm(args, result)
    ap_photo_path = resolve_airport_photo(args, result)
    target.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        work = Path(temp)
        stage = work / "result"
        stage.mkdir()
        if not args.plan_only:
            render(args, result, work, stage, bgm=bgm_info, airport_photo_path=ap_photo_path)
        audit = result["audit"]
        audit["mode"] = "plan" if args.plan_only else "preview" if args.preview else "video"
        audit["texture_sources"] = [NASA + v[0] for v in TEXTURES.values()]
        (stage / "video-audit.json").write_text(
            json.dumps(audit, ensure_ascii=False, indent=2, allow_nan=False), "utf8"
        )
        stage.rename(target)
    if args.plan_only:
        a = result["audit"]
        clamp_note = "（已触及最短可读下限）" if a.get("clamped_to_min_readable") else ""
        print(
            f"预计成片时长 {a['duration_seconds']:.1f}s（{a['frames']} 帧 @ {a['fps']} fps，节奏={a['pace']}"
            + (f"，目标={a['target_duration']:.1f}s" if a.get("target_duration") is not None else "")
            + f"）；当前航段最短可读时长约 {a['min_readable_duration_seconds']:.1f}s{clamp_note}"
        )
        reg_notice = (a.get("registration_coverage") or {}).get("notice")
        if reg_notice:
            print(reg_notice)
    print(target)
    return result


if __name__ == "__main__":
    try:
        run(parser().parse_args())
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError, ImportError) as error:
        sys.exit(f"FlightAtlas: {error}")
