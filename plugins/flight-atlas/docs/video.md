# 年度飞行回顾视频

从插件目录执行以下命令。所有路径都可以换成绝对路径。视频为 H.264 MP4（AAC 48kHz 320kbps 立体声音轨，默认使用插件内置公有领域管弦乐配乐 *Morning Mood*，自动裁切至画面结束并渐入渐出；可自定义 `--bgm` 或用 `--no-bgm` 关闭），每秒 30 帧，默认横屏 16∶9，可用 `--orientation portrait` 导出竖屏 9∶16。输入文件及已有报告不会被覆盖。

## 开场与首航

横竖屏均使用 7.2 秒的太平洋开场。年份逐字滚动到当年首个出发城市，每列按时间顺序串起不同城市名。地球从第一帧开始缓慢旋转，在地名定格前加速。开场采用固定的太阳位置（2026 年 1 月 1 日 05:08 UTC），随后向西过渡到首航实际起飞时刻的光照。开场地名由首段出发机场决定，核验文件中的 `departure_city` 可供检查。在配置的 `map_city_names` 中可按机场代码指定。封面 ID 可选，省略时只显示“年度飞行回顾”。

全片使用固定在屏幕上的星空。航段、日历和年度回顾共用同一片星空。星空层叠加 22% 黑色遮罩，地球、大气辉光和文字保持原亮度。文字下方的遮罩在地球边缘逐渐变淡。

目标时长包含开场。调整节奏时保留开场长度，航段和转场按可读下限分配剩余时间。预览包含年份、滚动、城市定格和首航画面。

## 视频字体

插件自带 Orbitron（开场年份、航线、累计里程、航段和年度总里程）、Space Grotesk（地图机场代码）、JetBrains Mono（时间、航班号和机型）及得意黑（中文章节标题）。中文正文、日历和总览页的年份优先使用本机 MiSans Regular 和 Bold。

安装依赖后，运行 `python engine/video_fonts.py` 检查 MiSans。若缺少，助手会询问是否安装。用户同意后从[小米官网](https://hyperos.mi.com/font/download)查看许可并获取字体，安装 Regular 和 Bold 两个静态 TTF 后重新检测。也可以用 `--font` 和 `--bold-font` 指定本地文件，或跳过并使用系统中文字体。插件不附带 MiSans，也不会自动安装字体。

## 首次使用

1. 使用 Python 3.11 或更新版本，在项目虚拟环境安装 `python -m pip install -r requirements-video.txt`。静态报告不需要额外安装视频依赖。
2. 准备支持 C++17 的 g++ 或 clang++、中文字体、FFmpeg 和 ffprobe。脚本在临时目录编译渲染器。Windows 可用 MinGW-w64 和微软雅黑，Linux 可用 GCC 和 Noto Sans CJK。没有自动找到字体时用 `--font` 和 `--bold-font` 指定文件。SVG 标志还需要在插件目录安装已有的 Node 依赖。
3. 首次联网可加 `--download-textures`。它只从 NASA 取得两张固定 JPEG，校验 SHA-256 后缓存到 `~/.cache/flightatlas/textures`。离线时用 `--textures 目录` 指向已有文件。两张图分别为 [Blue Marble 六月地表](https://assets.science.nasa.gov/content/dam/science/esd/eo/images/bmng/bmng-topography-bathymetry/june/world.topo.bathy.200406.3x5400x2700.jpg)（day.jpg）和 [Black Marble 2016 夜景](https://assets.science.nasa.gov/content/dam/science/esd/eo/images/imagerecords/144000/144898/BlackMarble_2016_3km.jpg)（earth.jpg）。不要重新压缩。日照依据 [NOAA 太阳位置近似公式](https://www.gml.noaa.gov/grad/solcalc/solareqns.PDF) 变化。地表是 NASA Earth Observatory 合成影像，不含航班当日的实时云层。

## 先试用仓库示例

```sh
python scripts/generate_video.py --input examples/sample.csv --year 2025 --birthday 02-02 --plan-only --output reports/sample-plan
python scripts/generate_video.py --input examples/sample.csv --year 2025 --birthday 02-02 --resolution 720p --no-logos --download-textures --preview --output reports/sample-preview
python scripts/generate_video.py --input examples/sample.csv --year 2025 --birthday 02-02 --resolution 1080p --no-logos --output reports/sample-video
```

示例日期和生日只用于展示。每次选择新的私有输出目录。`--plan-only` 只生成核验 JSON，不需要贴图、编译器或编码器。`--preview` 输出片头、航段、各处彩蛋和片尾的关键帧。省略这两个参数生成完整视频。默认使用 libx264，可在支持 Intel Quick Sync 的电脑上选择 `--encoder h264_qsv`。各分辨率使用同一套 4K 画面渲染，低分辨率由 Lanczos 缩小，渲染可能耗时数分钟以上。

## 数据导入流程

通过 Agent 使用时，全程用户只需**做选择 → 复制发送现成提示词 → 把回答原样粘贴回对话**，无需自己改提示词日期、转存文件、拼批次或修 JSON 键名：

1. **先区分完整记录与增量**：增量先按[合并流程](../skills/flight-report/references/incremental-update.md)更新旧历史。仅在来源不明时询问。对完整记录预检，先列出缺失的**必要数据**（如完整日期、起飞时刻、时长、里程、共享实际承运）询问处理方式，再询问**非必要数据**是否添加（生日、封面用户 ID、注册号/交付日彩蛋、表定时刻具体晚到文案、全球历史机场气温 `--weather-cache`/`--online-weather`、年度盘点补充数据、航司标志）。
2. **没有现成记录**：先确认目标年份/范围（以及是否需要年度盘点补充数据），由 Agent 自动生成已填好日期范围的现成提示词，引导前往 **航旅纵横 → 我 → 全部 → 特色服务 → 千穰助手** 发送并原样粘回回复。按[视频快速提取](../skills/flight-video/references/quick-extraction.md)使用 `scripts/video_extract.py`。全年清单和全部动态各发一次，缺失或截断才补查，机型及注册号优先随动态获取。
3. **可选年度盘点**：首轮加 `--annual` 生成 annual.txt，单独发送一次。50 段正常目标最多三次，线上能否达到取决于千穰助手实际返回。
4. **原始回复自动兼容**：`--annual-report` 可直接读取千穰助手原样输出的 JSON（自动还原输出层常见的子串替换键名，并支持全角双引号兜底），无需手工改写。

## 使用自己的历史

```sh
python scripts/generate_video.py --history private/flight-history.json --config private/report-config.json --year 2025 --resolution 4k --distance-source export --birthday 03-18 --output private/recap
```

| 参数 | 用法 |
|---|---|
| `--input` 或 `--history` | 指向完整 CSV、插件支持的工作簿或 flight-history.json。按 [导入字段](../skills/flight-report/references/input-and-options.md) 处理，复用 column_map、机场别名、共享航班核验和机体补充资料。 |
| `--year` | 必填，按起飞机场当地日期筛选，再按 UTC 顺序播放。缺少完整日期或起飞时刻时需补全。 |
| `--dark-mode` | 暗黑模式将白昼日照降至 55%。普通模式保留 100%。日照调整从晨昏线向白昼一侧逐渐生效，夜面、城市灯光、星空和航迹不受影响。 |
| `--globe-brightness` | 设置白昼日照比例，范围为 0 至 1，包含两端。可单独使用，也可覆盖暗黑模式的默认值。例如 `--dark-mode --globe-brightness 0.7` 保留 70% 日照。实际比例记录在 `video-audit.json` 的 `globe_brightness` 字段。开场调色在首段回放前淡出。全景与跟随镜头使用同一套光照，跟随强度不改变地表颜色、日照强度或夜间灯光。 |
| `--camera` | 默认 auto。按所选里程来源计算每段距离。低于 800 公里使用全景，800 公里起轻微跟随，1,500 公里起加大跟随幅度，1,500 至 3,000 公里的航班收窄起降和巡航之间的缩放幅度，达到 3,000 公里后完整跟随。镜头起降拉近、巡航拉远，缩放幅度随里程连续增加。时间紧张时优先保留长航段飞行时间。overview 固定使用全景，follow 对所有航段使用完整跟随。 |
| `--city-labels` / `--no-city-labels` | 默认只在跟随镜头显示沿途中文城市名。可显式开启全景标注或完全关闭沿途标注。起降机场保持原有标签。浅色小圆点标出城市点位，中文名紧随其下，起降机场使用金色光点。城市按地理点位投影，根据地图比例、遮挡与可用空间筛选，不计入行程统计。 |
| `--orientation` | landscape（默认横屏）或 portrait（竖屏）。竖屏的 720p、1080p、4K 分别为 720×1280、1080×1920、2160×3840。横竖屏共用时间轴，分别使用独立输出目录。 |
| `--resolution` | 720p、1080p（默认）或 4K。 |
| `--distance-source` | export 用原始公里数，tpm 用城市对 TPM，export-then-tpm 仅补缺。命令行优先于配置，均未指定时用 export。 |
| `--tpm-cache` | 指定带来源的缓存。默认离线。显式使用 `--online-tpm` 并指定缓存路径后会将缺失城市对提交日航，按每英里 1.609344 公里逐段四舍五入。日航计算器未披露历史版次。 |
| `--weather-cache` / `--online-weather` | 可选全球历史机场气温缓存与显式联网授权（默认完全离线）。优先查询 [IEM ASOS/METAR](https://mesonet.agron.iastate.edu/request/download.phtml) 机场实测观测，缺失站点以 [Open-Meteo](https://open-meteo.com/)（CC BY 4.0，仅个人非商业免费层）ERA5/逐小时分析兜底。覆盖国内与国际全部航线，若同时提供 `--annual-report` 则优先采用全球气象温差。 |
| `--birthday` | MM-DD（允许 02-29）按出发地日期匹配当天每一段。可选填 YYYY-MM-DD 来比较人和飞机的年龄。省略时跳过生日和年龄比较。 |
| `--user-id` | 可选封面用户 ID 或昵称（≤ 40 字），仅在明确提供时显示于开场封面；命令行优先于配置中的 `user_id`。不自动推测姓名。 |
| `--duration-source` | report（默认）遵循报告的时长策略。默认实际时长缺失时取同行表定时长。clocks 用两个机场的实际起降时刻、日期和时区复算。跨日不明确时补充 arrival_date。 |
| `--config` | 可选报告配置。机场与航司显示名可分别用 airport_display_names 和 airline_display_names 覆盖。相对素材路径按配置所在目录解析。 |
| `--logo-dir` | 用户明确指定的私人透明标志目录，按航司两位代码命名，支持 `<IATA>.png` 与 `<IATA>.svg`（同时存在时优先 `.png`）。视频优先使用 1∶1–1.6∶1 的独立图形标/尾翼标，禁止白底方块；详见 [标志版式与获取指南](../skills/flight-video/references/logo-guide.md)。仅用于本人本地视频，不据此认定具备公开分发权。 |
| `--award-logo` | 为“年度飞行之最”单独指定透明长版 PNG 或 SVG，自动加外发光。优先使用明确指定的文件，其次查找 `--logo-dir` 里的 `<IATA>-wide.png` 或 `<IATA>-wide.svg`，都没有时沿用普通标志。 |
| `--aircraft-photo` | 按机型指定本地照片，可重复，例如 `--aircraft-photo B738=737.png --aircraft-photo A333=330.png`。支持 PNG、WebP、JPG。推荐透明侧面图，普通照片会保留背景。未指定的机型使用内置剪影。 |
| `--no-logos` | 只显示航司文字，不能与 `--award-logo` 同用。没有指定标志参数时，读取报告已核准的 logos、logo_evidence 和 airline_codes。 |
| `--bgm` / `--no-bgm` | 默认自动使用插件内置公有领域配乐（`assets/audio/default_bgm.ogg`，格里格 *Morning Mood*，Musopen Symphony Orchestra）。可用 `--bgm <路径>` 指定本地自定义音频（支持 FLAC/MP3/WAV/OGG/M4A 等，音频不足时自动循环，超过时精确裁切至画面结束），或在配置中设置 `bgm`；用 `--no-bgm` 或配置 `"bgm": false` 输出静音视频。 |
| `--bgm-fade-in` / `--bgm-fade-out` | 背景音乐开头渐入（默认 `2.0` 秒）与结尾渐出（默认 `3.5` 秒）时长，亦可在配置中设 `bgm_fade_in` / `bgm_fade_out`。短片会自动按片长比例收敛。 |
| `--airport-photo` / `--no-airport-photo` | 可选“年度飞行之最”最常进出港机场实景照片（复用 `flight-report` 的 `scripts/acquire_report_asset.py`，支持 `kind: "airport_photo"` 生成 `airport_photos` 与 `airport_photo_evidence` 配置片段，须含 `source` / `credit` / `license` 及 `accepted_by_user: true` / `rights_confirmed: true`；也可用 `--airport-photo <本地JPG/PNG>` 明确指定仅用于本机视频的私人照片）。可用 `--airport-photo-focus X,Y`（默认 `0.5,0.5`，`0..1`）微调裁剪重心（例如 `Y` 调小偏上取景以避开裁切塔台）。请勿抓取 FR24 / JetPhotos 版权照片；未提供或使用 `--no-airport-photo` 时自动显示三字码徽章。 |
| `--renderer` | `auto`（默认）、`gpu` 或 `cpu`。Windows 上 `auto` 自动尝试零依赖 Direct3D 11 计算着色器（优先独立显卡），失败则平滑回退 CPU；核验文件 `renderer` 记录实际后端。 |
| `--encoder` | `libx264`（默认）、`h264_qsv`（Intel Quick Sync）或 `h264_nvenc`（NVIDIA NVENC）。 |
| `--frame-range` | 可选 `START:END` 半开帧区间，用于快速渲染换季样片或片尾样片等验收短片。 |
| `--no-seasons` / `--no-calendar` / `--no-extra-events` / `--no-stories` | 分别关闭季节分章转场、片尾飞行日历与足迹镜头、全部新增故事和额外彩蛋（仍保持生日按日去重）、仅关闭长故事与回放但保留普通短彩蛋（最长/最短/温差/候机/具体晚到）。 |
| `--pace` | 节奏档位：`compact`（约 `0.55×` 紧凑）、`normal`（默认）、`relaxed`（约 `1.25×` 舒缓）。也可在配置中写 `pace`。被 `--target-duration` 覆盖。 |
| `--target-duration` | 可选目标成片时长（秒，如 `--target-duration 90`），可在配置中写 `target_duration`。引擎按预算反推结构化时间轴缩放，保留可读下限（普通段 ≥ 28 帧、彩蛋段 ≥ 42 帧），触及下限时自动兜底并在核验文件提示可配合 `--no-calendar` / `--no-seasons` 进一步缩短。 |
| `--annual-report` | 可选年度盘点补充 JSON（见 [精简提取提示词](../skills/flight-video/references/annual-report-prompt.txt)）。不增加基础输入要求；仅接入来源与口径明确、能唯一关联航段的字段。已核验的总里程百分位作为主高亮显示于总览页总里程下方（地球/高铁换算移至其下方作次级说明），最大温差/候机记录作为对应航段彩蛋显示（未启用全球历史气象且含国际航段时，航旅纵横温差自动标为“国内最大温差”），同比仅写入核验 JSON 不上屏。 |
| `--output` | MP4 内嵌开场年份与副标题完整显示时的封面，截取片段时也沿用这张封面。`cover_frame` 记录它在完整时间轴上的帧号（从 0 开始）。请选择新目录。保存视频或预览及 video-audit.json。核验文件含航段、时间、预计时长（`duration_seconds`、`min_readable_duration_seconds`、`pace`、`target_duration`、`clamped_to_min_readable`）、统一时间轴 `timeline`、日历、`registration_coverage`、故事取舍 `stories`、性能与生日事件，需与原始记录一样私密保存。 |

## 核验规则

- 画面以起飞时刻和选定的时长推算到达时刻。起飞时刻缺失时允许使用表定出发。估算会在到达时刻前以 `约` 标记，并记录在 segments。航段日期使用暖金色粗体，起降时刻使用清脆白色，两个时区统一以小字号冷灰蓝显示（含夏令时自动适配），到达时刻跨日时以不同颜色上标显示（`+1` / `+2` 暖橙金，`-1` 青碧色）。核验文件用 arrival_local 记录含时区偏移的到达时间，segments 同时记录 `dep_tz`、`arr_tz` 与 `day_shift`。输入到达日期或时刻与推算结果不一致时检查 warnings。
- 机场间绘制示意弧线，累计距离只取选定的里程来源。往返分开统计，同向重复航线逐次加粗，按联盟分色。超过联盟资料核验日期的航段显示灰色，除非配置提供带来源和 checked_on 的更新记录。
- 年度首飞、每 10 段、每 100 小时、每 10 万公里和生日会在航线旁短暂显示。核验文件的 events 记录出场时间。右下角用大号粗体数字标出当前航段，斜杠后是全年总航段数。底部进度条等于画面累计公里数除以全年总公里数。段内按动画进度分配里程。飞机落地时，到达机场的光点亮起，外圈向外扩散约 0.6 秒，中心的暖色光晕在 0.8 秒内淡出。
- 片尾“年度飞行之最”左侧分别按执飞航司、机型代码、进出港合计最多的机场排名；右侧地图展示最常飞单向航线（`A → B` 及次数）。并列时标注并列并展示最先出现的一项，核验文件同时保留 `top_airlines`、`top_models`、`top_routes` 与 `top_airports` 所有并列项。未知航司或机型不增加种类数。飞机侧视图按插件内置机型家族匹配，未收录时仅显示文字；机场实景照片可选传入（未传入时显示三字码徽章）。


## 航线、季节与彩蛋

片尾统一显示总小时数，最多保留一位小数。例如，7 天 16 小时显示为 184，下方标注“小时”。核验文件的 `recap_duration` 记录显示值和单位。

地图机场三字码默认使用 Space Grotesk。地图优先显示暖金色粗体城市名，全片文字统一无描边并采用按字号自适应的柔和底衬阴影，航段信息保留机场名。`map_city_names` 可以指定开场城市名和普通地图地名。同城多机场的航迹和片尾共用机场名，例如 IST 显示“伊斯坦布尔新机场”，需要自定义时使用 `airport_display_names`。机场迁移时优先使用航班当日的机场名。核验文件中每段的 `map_labels` 和 `map_label_sources` 按起降顺序记录名称及来源。可用 `--iata-font 文件路径` 指定字体。星空联盟用银色，天合联盟用深蓝色，寰宇一家用紫色。非联盟航司用金色，待核验航司用灰色。部分航司的[补充核验记录](../assets/data/video_alliance_updates.json)有各自的截止日期。

- **季节分章**：按出发地当地日期分段，默认北半球四季（`1—2 月`、`3—5 月`、`6—8 月`、`9—11 月`、`12 月`，年初与年末冬季分开且只取当年月份）。南半球或显著跨半球样本自动切换为月份分章，也可在配置中设 `season_mode` 为 `auto` / `seasons` / `months` / `off`。跳过空季，全年仅一个时段时省略转场。换季时沿用同一三维地球，左侧航班详情淡出 -> 原位淡入季节和月份 -> 下一段详情淡入，目标 45 帧（大跨度自动平滑延长），不使用黑场或白闪。
- **新彩蛋、注册号覆盖率与年度故事**：事件与故事统一由 `engine/video_stories.py` 筛选并冻结后进入时间轴（不增加必填字段，无注册号或无故事也可正常出片）。`--plan-only` 与 `video-audit.json` 输出 `registration_coverage`（全缺时仅提示“未取得飞机注册号，本次跳过同机重逢”，不阻塞）。自动识别 A 组（首尾同地出发、回到原点/反向航线、同机重逢、原机往返、元旦凌晨实际时刻）与 B 组（同航班号重逢、低频故地重游、双向高频航线节点、连续多段旅程、完整历史里程碑/首次机型家族）。默认按评分门槛（70 分）、年度配额（1–5→1、6–20→2、21–50→3、51–100→4、101+→5）及至少 15 秒间隔筛选；A 组优先。生日按出发地当地日期每日仅祝福一次；每 10 次提示可让位于更高优先事件；历史航线按最近一次完整飞过的时间平滑衰减（当前 `1.00`、刚落地 `0.65` → 较早 `0.28`），当前航线在亮地表加暗边与低透明度外光，封面标题后方自动加固定强度局部深色渐变。
- **镜头转场与日历/总览**：转场时长综合前段结束与后段开始的真实观察方向转角、缩放比、季节阅读需求及可见半球昼夜光照变化幅度取最大值（`0°–180°` 分段线性 `0.65–2.20s`；明显昼夜切换保底 `1.00–1.35s`，同为白天或夜晚不额外延长），不依赖季节开关；大跨度转场采用拉远-转向-收回三段式平滑运动，太阳方向严格自东向西推进并均衡可见地表亮度变化率。故事卡片与季节转场采用“前段淡出 → 空白缓冲 → 新文案淡入”的分阶段切换，保持左上背景渐变稳定与底部栏连续，绝不双组文字重叠。飞行日历扫描结束时在完整 45 帧阅读停留期（另计 14 帧淡出）原位切换为最繁忙月份及航段数并高亮对应格（并列两月同时高亮）。片尾全球总览在 8 秒内按可见机场与航线密度对一圈 360° 做 C1 平滑限速旋转（峰值 ≤ 85°/s），区域总览保持 4 秒小角度（18°–30°）逐度可见性验证并在必要时静止；自动对比推进日照与静态日照并选择航线更可辨识的一方。
- **具体晚到表述**：同时具备实际与表定起降时刻、可核实到达延误 ≥ 60 分钟时，显示“晚到 N 分钟”；仅估算延误时保留“超绝大延误”。

同一段的多个彩蛋会依次错开出现，所有彩蛋与里程碑弹出期间航线均持续流畅绘制，不再中途停顿。核验文件的 segments 包含机龄天数、到达延误分钟数与 `arrival_delay_verifiable`，无法计算时为 null。

- “崭新出厂”指乘机时距首次交付不超过 0.1 年（0 至 36 天）。“飞行博物馆”指首次交付早于乘客出生日期。两项都需要精确到日的首次交付记录。
- “超绝大延误” / “晚到 N 分钟”要求实际到达比表定到达晚至少 60 分钟。用起降时刻和机场时区分别推算实际和表定到达日。缺少表定出发时，取距实际到达不足 12 小时的表定时刻。缺少任一到达时刻或日期有歧义时跳过。跨日长延误要核对到达日期。
- 2026 年最后一段由韩亚实际承运的航班显示“再见韩亚👋”。最后一次进出厦门高崎显示“再见高崎👋”。两者都只针对所选记录，增补航段后会重新确定。
- [2026 年机场变动表](../assets/data/airport_events_2026.json)收录部分客运机场，按机场当地日期判断。首次进出新机场时显示“启航盛乐🛫”这样的提示，停用前最后一次进出旧机场时显示“再见白塔👋”这样的提示。彩蛋用 short_name 指定的简称，航班信息仍用完整名称。呼和浩特白塔和盛乐沿用 HET，地图分别绘制两个位置，航线排名按三字码统计。厦门的告别单列在 farewells 中。各条来源链接见文件。


## 地图地名

航段和年度总览地图共用[地名表](../assets/data/video_map_names.json)。单机场城市显示“广州”“深圳”等城市名。多机场城市显示“北京首都”“北京大兴”等名称，即使当年只去过其中一座机场也会区分。未收录的机场保留原有机场名称。配置中的 `map_city_names` 可以按三字码覆盖默认标签，转场机场如需自动区分新旧位置，请勿为该三字码指定固定名称。

同码转场按出发机场的当地起飞日期、到达机场的当地到达日期分别判断。跨年回顾仍使用对应时期的场址，转场彩蛋只在转场年份触发。2026 年高崎告别为单独的年度彩蛋。[厦门转场表](../assets/data/airport_events_2027.json)采用公告计划日期，相关航段会在核验文件中提示。核验文件的 segments[].map_labels 依次记录两端的地图标签。


## 片尾与日历足迹

“年度飞行之最”右侧地图展示最常飞航线弧线、小飞机编队、两端机场名（如“CAN 广州白云”）及航线次数角标（`最常飞航线 · A → B · N 次`），左侧第三行显示进出港合计最多的机场及圆角实景照片（或三字码徽章）。展示期间其他航线平滑变暗，随后地球一次拉远至右侧并恢复全年航线。

紧接拉远新增 150 帧**日历与足迹**镜头：左侧排成四列三行的月份小格（15 帧淡入、每月 8 帧共 96 帧点亮、39 帧停留并于末段淡出），飞行日按起飞地当地日期去重，同日多段只点亮一次。右侧地球保持朝向，仅点亮前半球机场（背面不透视，年度合计仍包含全部机场），按首现月份点亮并保持微光不重复闪烁。左侧仅突出飞行天数与一句结论（如“12 个月都有飞行记录”；活跃月份少于 6 个时改为突出唯一最繁忙月份，并列则只显示天数）。

最后的总览页在左侧原位淡入，右侧机场点与航线保持不动并恢复主要机场标签，完整显示后定格停留。总览底栏联盟图例按实际文本宽度统一字号居中对齐，将“未加入三大联盟”简写为“非联盟”、“归属待核验”简写为“待核验”（核验文件保留全称）。启用片尾日历与总览时，总览三维地球都会在定格前自东向西平稳转动并同步推进晨昏线：当已飞航点超出默认单半球可见范围（如跨洲/环球航线）时完整旋转一周（默认 7 秒），单半球/区域航线则缓慢轻转 18°–30°（默认 4 秒，保持全部机场始终可见），转回正面后再淡入主要机场标签并静态定格 3 秒。总览以全年累计公里数为主，显示飞行次数、国家和地区数、城市数、小时数、机场数、航司数与机型数。城市按城市代码去重，可用 city_codes 补充归并。国家和地区按机场所在地代码去重。只统计出发和到达地点。

## 航司标志版式与获取

航段左上角优先使用透明图形标或尾翼标。“年度飞行之最”优先使用长版标志。比如在同一个标志目录中放入 `CA.png` 和 `CA-wide.png`，前者用于回放，后者用于国航位居第一的年度统计。详见[标志版式与获取指南](../skills/flight-video/references/logo-guide.md)。

### 窄体机与宽体机

先用 `--plan-only` 查看 `video-audit.json` 中的 `aircraft_awards`。每类的 `flights` 为总次数，`winners` 列出全部并列第一的机型和次数。每款机型的 `airlines` 记录乘坐最多的航司及次数。画面展示最早乘坐的并列机型，并标注“并列”。原有 `top_models` 保留全年所有机型的总榜。

按 `winners` 首项的 `model` 代码匹配照片。只提供窄体机照片时，宽体机仍显示剪影，反之亦然。缺少某一类时自动调整行距。无法识别的机型不参与分类，两类都无法识别时保留原来的机型行。照片和长版标志仅从本地读取，用户无需提供素材也能用默认剪影生成视频。

里程按选定来源汇总，不显示英里。达到 [地球赤道周长约 40,075 公里](https://www.nasa.gov/space-science-and-astrobiology-at-ames/interesting-fact-of-the-month-current/interesting-fact-of-the-month-2020/) 时显示绕地球圈数，低于此值时按 [京沪高速铁路全长 1,318 公里](https://www.nra.gov.cn/ztzl/hd/cxdh/cxcg/kjj/jsjb/201705/t20170502_146895.shtml) 折算单程次数。换算前先判断阈值。核验文件的 comparison 记录基准和显示文字。
