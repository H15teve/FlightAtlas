<h1 align="center">FlightAtlas</h1>

<p align="center">用航旅纵横的飞行记录，生成可更新的飞行护照、统计图和年度飞行视频。</p>
<p align="center">
  <a href="#年度飞行视频">年度视频</a> ·
  <a href="#报告效果">报告效果</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#可以调整什么">可选设置</a> ·
  <a href="plugins/flight-atlas/docs/data-extraction.md">数据提取教程</a> ·
  <a href="https://github.com/H15teve/FlightAtlas">GitHub</a>
</p>

## 年度飞行视频

把这句话发给 Codex 或 Antigravity 即可开始。

> 用 Flight Atlas 生成 2026 年飞行回顾，横屏 4K，目标时长 2 分钟，封面写 John Appleseed。使用记录中的里程，先给我看关键帧。

### 六洲飞行回顾 · 60 秒横屏示例

[![下载 2026 年六洲飞行回顾 4K 横屏视频](plugins/flight-atlas/assets/video-demo-cover.jpg)][six-continents]

[下载 4K 横屏视频（MP4，约 268 MiB）][six-continents]。这段视频用 15 个模拟航段串联六大洲，覆盖三大航空联盟，全程 108,124 公里。香港国际机场天际走廊夜景由 H15teve 拍摄。

[six-continents]: https://github.com/H15teve/FlightAtlas/releases/download/v0.2.4/FlightAtlas-2026-Six-Continents-4K.mp4

### 横屏预览 · 16∶9

![2026 年六洲飞行回顾横屏预览，依次为航段回放、年度飞行之最、飞行日历与足迹和年度飞行回顾](plugins/flight-atlas/assets/video-preview-landscape.jpg)

### 竖屏预览 · 9∶16

![2026 年六洲飞行回顾竖屏预览，依次为航段回放、年度飞行之最、飞行日历与足迹和年度飞行回顾](plugins/flight-atlas/assets/video-preview.jpg)

横竖屏预览与上方视频使用同一份 2026 年六洲记录。第一张画面在航班信息旁显示国泰航空的小图标，第二张“年度飞行之最”使用国泰航空的横版标志，分别展示最常乘坐的窄体机和宽体机。本例使用内置机型剪影。

航司标志和机场照片仅用于示例展示，插件不提供可复用的原图。生成自己的视频时，可以提供有权使用的素材，或让助手协助查找和核对来源。省略素材时，视频显示航司名称和机场三字码。

开场从太平洋上空转向首个出发城市，年份逐字滚动为地名。回放时，镜头随航程长短调整跟随幅度，显示当地时间、航段序号和累计里程。1,500 至 3,000 公里的航段采用较缓的缩放。飞机保留发光效果，去掉描边。航线由起降机场推算，沿途城市只作地理参照。

### 视频做多长合适？

建议至少留出 **航段数 × 2 + 25 秒**。可以粗略地给每个航段留 2 秒，再为开场、转场和片尾统计合计留 25 秒。长途航班或彩蛋较多时，建议再多留一些时间。

| 全年航段数 | 按公式估算 | 建议先试 |
| ---: | ---: | ---: |
| 15 | 55 秒 | 1 分钟 |
| 30 | 1 分 25 秒 | 1 分 30 秒 |
| 52 | 2 分 9 秒 | 2 分 20 秒 |

这个公式供选时长时参考。渲染前，插件还会按实际行程计算最短可读时长。如果指定的时长低于这个值，插件会自动延长视频。

### 年度飞行之最

视频按具体机型分别统计最常乘坐的窄体机和宽体机。例如，波音 737-800 和 737-900 分开计数。同一机型的次数合计所有航司，核验文件还会列出你乘坐该机型最多的航司。全年只坐过一类飞机时，画面只显示这一类。

默认使用内置机型剪影。你可以只给其中一款机型提供照片，另一款仍用剪影。建议使用已经抠好背景的透明 PNG。航段回放使用小图标，“年度飞行之最”可以单独使用带外发光的透明长版航司标志。

> 先帮我查最常乘坐的窄体机和宽体机，以及对应的航司。用我提供的飞机照片和长版航司标志，缺照片的机型保留剪影，先给我看横竖屏预览。

### 视频设置

- **画幅与时长**　默认横屏 1080p。横竖屏均可选 720p、1080p 或 4K。用 `--orientation portrait` 导出竖屏，用 `--target-duration 120` 指定两分钟。
- **暗黑模式**　可以直接说“用暗黑模式生成年度视频”。全景和跟随镜头共用相同的光照设置，镜头缩放不改变地表亮度、饱和度或色调。普通模式保留原有日照，暗黑模式（`--dark-mode`）将白昼日照降至 55%，晨昏线附近平滑过渡，夜面和城市灯光保持不变。想保留 70% 的日照，可指定 `--globe-brightness 0.7`。自定义数值优先。
- **视频封面**　横竖屏 MP4 都内嵌开场年份和标题完整显示时的画面。设置了用户 ID 时，封面也会显示该 ID。部分播放器会自行选取缩略图。
- **片尾统计**　横竖屏都用总小时数表示飞行时长，最多保留一位小数。机场点沿用航迹中的名称，例如 IST 显示“伊斯坦布尔新机场”。
- **个性化内容**　封面 ID、生日和航司标志均可省略。年度盘点提供可核对的里程百分位时，片尾可以显示全国排名。缺少排名时只显示里程换算。
- **字体**　插件自带 Orbitron、Space Grotesk、JetBrains Mono 和得意黑。首次生成视频时，如果缺少 MiSans，助手会询问是否安装。跳过后使用本机可用的中文字体。
- **本地渲染**　用 `--plan-only` 核对统计和时长，用 `--preview` 检查关键帧。Windows 支持 D3D11 加速，也可选 NVENC 或 Quick Sync 编码。里程可用原始记录、TPM 或仅对缺失里程补充 TPM。

[视频指令、依赖、GPU 渲染与气象配置](plugins/flight-atlas/docs/video.md) · [视频航司标志版式与获取指南](plugins/flight-atlas/skills/flight-video/references/logo-guide.md)

## 报告效果

- **MY FLIGHT PASSPORT**：护照样式，展示世界航线、飞行次数、里程、时长和机场数量。
- **FLIGHT ATLAS**：展示制造商与机型、航司与联盟、国内航线、常乘航班、机场统计，以及可选的飞机卡片。

内置28族飞机图标。以后增加飞行记录，更新数据后即可重新生成。

<table>
  <tr>
    <td width="66%" valign="top" align="center"><strong>MY FLIGHT PASSPORT</strong><br><a href="plugins/flight-atlas/docs/previews/flight-passport.png"><img src="plugins/flight-atlas/docs/previews/flight-passport.png" alt="随机化演示的飞行护照：世界航线、圆形国旗、护照字段及累计飞行统计" height="600"></a></td>
    <td width="34%" valign="top" align="center"><strong>FLIGHT ATLAS</strong><br><a href="plugins/flight-atlas/docs/previews/flight-atlas.png"><img src="plugins/flight-atlas/docs/previews/flight-atlas.png" alt="随机化演示的飞行统计图：按代表机型长度缩放的剪影、航司与联盟、国内航线、机场柱图与词云、重复和退出客运飞机卡片" height="600"></a></td>
  </tr>
</table>

点击图片查看大图。示例为重新随机化的240次演示飞行，统计阈值 ≥4，两个飞机卡片栏目均开启；不是作者的真实行程。照片用于演示卡片布局，不对应图中的虚构注册号和状态。图片[素材来源及许可](plugins/flight-atlas/docs/previews/provenance.json)单独记录。

示例飞机照片：Aeroprints.com / CC BY-SA 3.0；两张合成效果图：CC BY-SA 4.0。品牌标志用于识别航司与联盟，不表示合作或背书。

## 快速开始

### 1. 安装

**Codex**

把下面这句话发给 Codex：

> 请安装 https://github.com/H15teve/FlightAtlas 中的 FlightAtlas 插件，并检查 flight-report 和 flight-video 两个技能均可使用。

根据 Codex 提示完成安装确认，必要时重新打开会话。

**Antigravity**

把下面这句话发给 Antigravity：

> 请克隆 https://github.com/H15teve/FlightAtlas 并运行 `python scripts/install_antigravity.py` 安装 FlightAtlas 插件。

也可以自行克隆仓库并在根目录执行 `python scripts/install_antigravity.py`（更新时加 `--force`）。安装后插件会出现在 Customizations/Plugins 页面。

**使用本地安装包**

解压对应平台的 ZIP，进入 `FlightAtlas` 目录。Codex 用户可让助手从该目录安装本地插件，解压时请保留隐藏的 `.agents` 目录。Antigravity 用户运行 `python scripts/install_antigravity.py`。两个版本都包含 `flight-report` 和 `flight-video`。

下文提到的 Codex 同样适用于 Antigravity。

### 2. 准备飞行数据

**通过对话使用时，全程您只需要做三件事：做选择 → 发送准备好的提示词 → 把千穰助手的回答原样复制发回。**

- **已有自己整理的记录**（Excel / CSV / 历史 JSON）：直接发给 Codex / Antigravity 读取，会先帮您检查缺失的必要数据怎么处理，再问非必要数据是否添加。
- **更新已有报告或视频**：给出上次报告目录或原始记录，并说明这次提供的是新增航班还是完整记录。只有旧视频时需要重新取得目标年的航班记录。
- **没有现成记录**：先选定目标（报告 / 年度视频）和年份范围，Agent 会自动准备好现成提示词，引导您到航旅纵横 **我 → 全部 → 特色服务 → 千穰助手** 发送并把完整回复原样粘回即可。

[图文提取教程](plugins/flight-atlas/docs/data-extraction.md)包含完整[V3 首次全量提示词](plugins/flight-atlas/skills/flight-report/references/extraction-prompt.txt)、入口截图与续传说明。

**[年度视频快速提取](plugins/flight-atlas/skills/flight-video/references/quick-extraction.md)** 默认只查全年清单、整份航班动态和可选年度盘点。50 段正常目标最多三次，实际截断时按缺口续查。完整归档使用 V3，按来源先覆盖全部航段，再补查疑点。 可另从 **行程 → ⋯ → 导出航班行程** 导出 XLS，交给 Codex 辅助核对。XLS 是可选的，不与 CSV 重复计数。

### 3. 生成报告

上传 CSV，告诉 Codex：

> 使用 $flight-report 生成我的飞行报告，先带我选择里程口径、展示栏目和统计阈值。

在 Antigravity 中请说：“使用 flight-report 技能生成我的飞行报告，先带我选择里程口径、展示栏目和统计阈值。”

也可以在技能选择器中选择 **flight-report**，或直接说“用 FlightAtlas 生成我的飞行报告”。

Codex 会询问报告选项、护照字段与签名，检查数据，并协助查找缺失的航司 LOGO 和飞机照片，由你选择采用。完成后获得两张 PNG、可缩放的 SVG 和统计核验文件。

### 实测额度消耗

一次实测中，使用 **GPT-6.1 Sol（Medium）** 处理 **200 条飞行记录**并生成报告，约消耗 **ChatGPT Plus 账户五小时额度的 50%**。

该结果记录的是账户额度消耗比例，未记录实际 token 数。实际消耗会随数据完整度、资料查询量和修改次数变化，供使用前参考。

## 可以调整什么

不需要手写配置。告诉 Codex 你的偏好，它会解释选项并记录选择；以后也可以用自然语言修改。

### 里程怎么算

这项选择决定护照页的**累计飞行里程**。

| 选择 | 怎么处理 | 适合什么情况 |
| --- | --- | --- |
| 航旅纵横原值 | 使用 CSV 中的公里数，缺失项先请你补充 | 希望与自己的航旅纵横数据保持一致 |
| 全部使用 IATA TPM | 按城市对查询票价计算里程，再换算成公里；例如 PEK/PKX 都按北京城市口径 | 希望所有航段使用统一的城市里程口径 |
| 原值优先，缺失查询 TPM | 已有公里数不变，只查询空缺航段 | 想保留原记录，同时补齐缺失里程 |

TPM 不是实际飞行轨迹长度。免费查询使用 JAL 公布的区间里程；Codex 会展示查询结果供你确认，具体依据见[里程说明](plugins/flight-atlas/skills/flight-report/references/data-integrity.md)。

### 要不要展示飞机卡片

这两项决定统计图下方是否增加栏目，可分别开启或关闭。

| 栏目 | 会看到什么 | 需要什么信息 |
| --- | --- | --- |
| 重复乘坐的飞机 | 按注册号统计搭乘次数，展示型号、航司和机龄；搭乘最多的一架加照片 | 注册号；机龄需要首次交付日期，照片需核对机体序列号（MSN） |
| 已退出客运的飞机 | 展示曾经搭乘、后来永久退出客运服务的飞机，包含退役/改货等状态和照片 | 注册号与机体序列号（MSN）、退出客运的可靠记录和照片 |

例如，不感兴趣可以说“关闭退出客运栏目”。需要补资料时，Codex 会询问你自行提供还是让它查询，再由你选择采用；停场或查不到 ADS-B 记录不等于退役。

### 柱状图和常飞航线列多少项

**阈值是进入展示列表的最低次数，不会删掉飞行记录，也不会减少总次数、总里程或总时长。** 默认 ≥3，可以分别设置：

| 设置 | 示例：设为 ≥4 |
| --- | --- |
| 航司柱图 | 只画乘坐至少4次的航司；不足4次的航司仍在下方 LOGO 区展示 |
| 机场柱图 | 只画出发次数加到达次数至少4次的机场；所有机场仍保留在词云里 |
| 常飞航线 | 只列至少飞过4次的单向航线；PEK→PVG 与 PVG→PEK 分开统计 |

重复飞机卡片有独立的最低搭乘次数，默认 ≥2，也可以调整。常乘航班号始终展示 TOP3，不受上述航线阈值影响。

### 护照字段和签名

生成前，Codex 会展示默认值，请你确认或修改出生地、签发地和签发日期；签名自行选择，有效期至随生成日期刷新。这些是纪念报告字段，不是证件信息。

| 字段 | 默认值 |
| --- | --- |
| Place of birth（出生地） | 第一次飞行的出发机场三字码 |
| Place of issue（签发地） | 出发与到达总次数最多的机场三字码 |
| Date of issue（签发日期） | 第一次飞行日期 |
| Valid until（有效期至） | 本次生成日期，更新报告时自动刷新 |
| 签名 | 默认不添加；可提供姓名，显示为花体签名 |

飞行总时长默认累计 CSV 的**实际飞行时长**；某条缺失时，使用该条的表定飞行时长，并在核验文件中记录。

例如，你可以直接说：

> 原表里程优先，缺失再查 TPM；两个飞机栏目都开启；航司和机场柱图 ≥4，单向航线 ≥5；重复飞机 ≥2；签发地用 PVG，签名用 Alex Morgan。

## 更新报告

支持全量或增量更新。有新航班后，可以只导出指定时间范围的新增记录：插件会按上次完整检查日向前回查 7 天，自动生成带清单的增量提示词，见[增量提取示例](plugins/flight-atlas/docs/data-extraction.md#incremental-export)。

把新增 CSV 交给 Codex，说“将这些新记录增量合并到上次报告，沿用上次选项”。首次生成后请保留本地报告目录，其中的 `flight-history.json` 保存已有记录，`report-config.json` 保存选项。Codex 会检查重叠记录、列出冲突，并按合并后的全部历史重新生成两张图，不重复累计。旧版报告没有历史文件时，提供上次完整 CSV 和配置即可初始化；仅有效果图无法恢复历史记录。

同时保留配置引用的本地 LOGO、照片、签名及 TPM 缓存，不要只拷贝两个 JSON 后删除素材。原表和旧报告保留，历史与配置文件只存本地，不提交到公共仓库。

## 进一步阅读

- [数据提取教程](plugins/flight-atlas/docs/data-extraction.md)：面向用户，含插图和完整提示词。
- [Agent 操作指南](plugins/flight-atlas/docs/agent-guide.md)：面向 Codex / Antigravity，含安装、数据准备、核验与生成流程。
- [开发与 CLI](plugins/flight-atlas/docs/development.md)：环境安装、命令行、测试与打包。
- [素材及许可](plugins/flight-atlas/ASSET_NOTICES.md)：代码 MIT，第三方素材分别记录许可。

请将个人行程和生成报告保存在自己的工作目录，不提交到公共仓库。
