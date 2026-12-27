---
name: flight-video
description: Generate a local annual flight recap MP4 or preview from a FlightAtlas history or Umetrip export. Use for 年度飞行回顾视频、三维地球航线动画、飞行总结视频 and flight milestone animations. Use flight-report for static passports.
---

# Flight Atlas 年度视频

使用插件原有脚本和版式。片尾第四项统一显示总小时数，最多一位小数，整数省略小数部分，标签固定为“小时”。不要换算成天数或添加 d、h。航迹和片尾地图共用机场标签，同城多机场要保留机场名，例如 IST 显示“伊斯坦布尔新机场”。开场仍显示城市名。仅在用户明确要求时指定机场别名，不要根据输入表格中的城市简称自动生成显示名配置。预检时核对 `video-audit.json` 中的 `recap_duration`、航段的 `map_labels` 和 `map_label_sources`。

首次准备渲染时，如果用户没有指定中文字体，也没有明确跳过安装，先在插件根目录运行 `python engine/video_fonts.py`。若 MiSans Regular 或 Bold 显示 missing，询问「要安装 MiSans 以使用示例中的中文字体吗？也可以跳过，使用本机中文字体。」只在用户同意并接受[小米官方授权条款](https://hyperos.mi.com/font/download)后从官网获取，优先安装到当前用户，再次运行检测。用户也可以提供两个 TTF 文件，通过 `--font` 和 `--bold-font` 使用，无需安装。用户跳过后不重复询问。已有可用中文字体时继续渲染，不因缺少 MiSans 中断。

从本技能目录向上两级找到插件根目录。先读 [视频参数与素材](../../docs/video.md)，调用该目录下的 `scripts/generate_video.py`。用户只要视频时跳过护照身份、签名和照片栏目。

如需跨年机场重访，使用包含往年出发和抵达记录的历史文件，仍用 `--year` 限定统计年度。生日月日可触发生日提示。只有完整出生日期和准确的飞机首次交付日才能比较机龄，不要猜测出生年份。

1. 仅制作视频时默认使用[视频快速提取](references/quick-extraction.md)。全量归档和静态报告参照[完整导入](../flight-report/references/data-extraction.md)。由 Agent 准备好提示词并保存原始回复。
   - **先识别已有输入，来源不明才问是否有航班记录**（Excel / CSV / `flight-history.json` / 表格文本）。
   - **有现成记录**：先区分全量、年度和增量。增量先按下方合并流程处理，确认基准与冲突后再读取合并历史并 `--plan-only` 预检，先列出缺失的**必要数据**（如完整日期/起飞时刻/时长/里程/共享实际承运）询问处理方式（Agent 出定向提示词 / 用户补充截图 / 授权公开查询），再询问**非必要数据**是否添加（生日、封面 ID、注册号/交付日彩蛋、表定时刻具体晚到文案、全球历史机场气温 `--weather-cache`/`--online-weather`、航旅纵横年度盘点补充数据、航司标志）。增量更新按 [增量更新](../flight-report/references/incremental-update.md) 合并。
   - **没有现成记录**时，确认年份及是否需要年度盘点。运行 `scripts/video_extract.py`，正常只需全年清单、整份动态和可选年度盘点。50 段目标最多 3 次，实测另外记录续传和补查次数。禁止固定拆成小批。按输出文件直接提供原生提示词，缺机型或注册号才按需补查。用户要求归档时使用 V3 按来源一次覆盖并复用清单。只有核验文件时先找回原始输入。
2. 按出发地当地日期选择年份。未给出年份且无法从上下文判断时询问。按用户指定的画面方向、分辨率、生日和里程来源运行。竖屏或 9∶16 使用 `--orientation portrait`，默认横屏 16∶9。默认低于 800 公里使用全景，800 公里起轻微跟随并显示沿途中文城市名，1,500 公里起加大跟随幅度，达到 3,000 公里后完整跟随。缩放幅度随里程连续增加。全景用 `--camera overview`，全景同时显示中文城市名可加 `--city-labels`，隐藏沿途城市用 `--no-city-labels`。用户要求暗黑模式或深色地球时加 `--dark-mode`，默认保留 55% 白昼日照。用户指定白昼日照比例时用 `--globe-brightness`（0 至 1，例如保留 70% 填 0.7），该值优先。未指定时普通模式保留 100%。夜面与城市灯光保持原样。预检、预览和成片使用同一日照设置和方向，横竖两版分别写入新目录。生日只给月日时传 MM-DD，只有用户明确提供完整生日用于年龄比较时才传 YYYY-MM-DD。未给生日时省略。不要推测出生年份。若用户明确提供封面昵称/ID，可通过 `--user-id`（或配置 `user_id`）展示于开场封面，不自动推测姓名。需要多种分辨率时分别导出到新目录。保留同一份输入和统计口径。
3. 用 `--plan-only` 检查 7.2 秒开场的首个出发城市（`departure_city`）、统计、时间、注册号覆盖率（`registration_coverage`）、筛选故事（`stories`）、配乐设置（`bgm`，默认内置公有领域管弦乐配乐 `default_bgm.ogg`，支持 `--bgm <路径>` 自定义或 `--no-bgm` 静音）与**预计成片时长**（控制台与 `video-audit.json` 会输出 `duration_seconds`、`min_readable_duration_seconds`、`pace`、`target_duration`、`clamped_to_min_readable`），检查共享航班、里程空缺、时区和联盟覆盖。如需仅关闭长故事保留普通短彩蛋使用 `--no-stories`；关闭全部故事与额外彩蛋使用 `--no-extra-events`（仍保持生日按日去重）。**在开始预览或正式渲染前**，明确告知用户预计成片时长及当前航段最短可读下限（例如“默认节奏预计 2 分 58 秒，最短可压缩至约 1 分 18 秒”），并询问用户保持默认还是改用 `--pace compact|relaxed` 或指定 `--target-duration <秒>`（航段很少或默认超过 2 分钟时尤其主动提示）。遇到冲突时列出具体航段。未经用户选择不切换时长或里程口径。仅在用户授权后在线补查 TPM 或使用 `--online-weather` 联网查询历史机场气温。首次下载 NASA 贴图前确认已有授权。航旅数据、配置、标志和视频均保存在本机。
   - 核对 `video-audit.json` 中的 `aircraft_awards`。按窄体机、宽体机分别说明第一名的具体机型、跨航司总次数及该机型最常乘坐的航司。并列时说明全部并列项，画面展示最早乘坐的一项。没有对应类别时跳过该行。
   - 用户提供飞机照片时，先核对机型，再按各组 `winners[0].model` 传入 `--aircraft-photo B738=plane.png`，多张可重复指定。优先使用透明侧面图，普通照片会保留背景。未提供的机型直接使用内置剪影，无需等待用户补图。不要把私人素材写入插件或发布包。
   - “年度飞行之最”优先使用用户提供的透明长版航司标志，可用 `--award-logo` 单独指定，也可在标志目录放入 `<IATA>-wide.png` 或 `<IATA>-wide.svg`。脚本为长版标志加外发光。缺少长版时沿用普通标志，航段左上角继续使用小图标。
4. 优先复用已核准且适合深色背景的标志或用户指定的私人透明目录（`--logo-dir` 支持 `<IATA>.png` 与 `<IATA>.svg`）。“年度飞行之最”左侧机场栏可选复用 `flight-report` 的 [素材获取与授权流程](../flight-report/references/research-and-assets.md)（`scripts/acquire_report_asset.py`，`kind: "airport_photo"`，写入 `airport_photos` 与 `airport_photo_evidence`），或通过 `--airport-photo` / `--no-airport-photo` 指定本机照片或强制使用三字码徽章（请勿自动抓取 FR24 / JetPhotos 版权照片；私人照片必须保存在插件目录外且不随发布包分发；正式渲染前须展示裁剪后的卡片预览供用户复核）。若用户没有现成图标库或存在缺失/宽版白底字标，按 [标志版式与获取指南](references/logo-guide.md) 说明缺失航司，经用户同意后按版式标准与公开渠道协助获取，或使用 `--no-logos`。若用户提供年度补充数据，先核对年份，通过 `--annual-report` 传入。补充数据不可用时说明原因并继续。用 `--preview` 检查标志、季节转场、彩蛋、日历与片尾。除非只要求预览，继续用相同选项去掉预览参数，输出至另一个新目录。
5. 核对 MP4 帧数、分辨率、实际渲染后端（`renderer`）及核验文件。给出视频和核验文件的本地链接，说明估算时长、未核验联盟或素材缺失等实际限制。航线是示意弧线。不要上传记录、发布视频或把私人素材打进插件。
