# 视频航司标志版式与获取指南

当用户没有现成的本地航司图标库时，由 Agent 引导用户确认联网获取权限，并按本指南筛选、校验和保存航司标志。所有获取的文件仅存放在用户指定的**私有本地目录**，严禁写入插件目录或开源发布包。

## 1. 视频标志版式要求

航段回放和“年度飞行之最”使用不同尺寸的标志。回放时用图形标或尾翼标，片尾优先用带航司名称的透明长版标志。长版标志会沿图形和文字添加浅色外发光。

可以用 `--award-logo` 直接指定长版 PNG 或 SVG。使用 `--logo-dir` 时，脚本会查找最常乘坐航司的 `<IATA>-wide.png`，其次查找同名 SVG。例如 `CA.png` 用于国航航段，`CA-wide.png` 用于国航获选的片尾。没有长版文件时沿用普通标志。

| 槽位 | 逻辑尺寸（1280×720） | 4K 渲染尺寸 | 说明 |
| --- | --- | --- | --- |
| 航段左上角 HUD | `38 × 38`（图形区 `30 × 26`） | `114 × 114`（图形区 `90 × 78`） | 紧贴航司全称与航班号左侧 |
| 片尾“年度飞行之最” | `154 × 51` | `462 × 153` | 居中展示于年度最常飞航司行左侧 |

**选图硬性标准**：
- **航段小图标的构图与比例**：优先独立图形标或尾翼标，建议宽高比 **1∶1 至 1.6∶1**（尽量不超过 **2∶1**）；避免使用带长串中英文名称的超宽横版字标（在 `30 × 26` 槽位中会被过度缩小而难以辨认）。
- **透明背景**：必须为透明背景的 PNG（带 Alpha 通道）或 `viewBox` 贴合图形边界的干净 SVG。**禁止**带有白色、浅灰或实心矩形背景块的图像。
- **深色背景可读性**：深色主色调航司（如深蓝、藏青、黑色、深酒红）优先选用官方提供的**深底反白版（dark-background / reversed / white）**或明亮彩色图形标。`generate_video.py` 会对低亮度透明标志自动叠加一层柔和的浅色微光晕作为保底，但原图反白版效果始终最佳。
- **清晰度**：PNG 建议原图宽或高 **≥ 256 px**（推荐 `512 px`），SVG 须为真实矢量路径（非嵌入位图）且预先裁除多余外边距。
- **航段小图标的文件命名**：使用 `--logo-dir` 时，文件必须以航司 **IATA 两位大写代码**命名，支持 `<IATA>.png` 与 `<IATA>.svg`（同时存在时优先 `.png`）。例如 `CA.png`、`MU.svg`、`NH.png`。
- **航司文字已覆盖名称**：视频 HUD 本身已紧邻标志显示航司全称与航班号，因此无需强求图标内含文字。

## 2. 可用公开获取渠道

按以下优先级查找并核对历史品牌与现行品牌是否一致（例如勿混淆历史停运航司与同名新航司）：

1. **航司官方媒体中心 / Brand Kit / Press Kit**（首选）
   - 搜索关键词：`<airline name> brand guidelines / press kit / media library logo SVG`。
   - 官方包通常同时提供独立图形标（symbol / icon）与深底反白版（reversed / dark background），且最准确。
2. **Wikimedia Commons**（单文件许可清晰）
   - 分类入口：
     - `https://commons.wikimedia.org/wiki/Category:SVG_logos_of_airlines`
     - `https://commons.wikimedia.org/wiki/Category:Logos_of_airlines`
     - `https://commons.wikimedia.org/wiki/Category:Aircraft_tailfins`
   - 使用前逐文件核对 Wikimedia 文件页的具体许可与商标声明（注意：仅标注“公有领域/CC”的版权许可**不代表**获得商业商标授权）。
   - 适合配合 `scripts/acquire_report_asset.py` 下载并记录校验哈希，示例允许域名：`allowed_hosts: ["upload.wikimedia.org"]`。
3. **航空开源图标索引仓库**（无官方包时的个人本地备选，按 IATA / ICAO 索引）
   - **Soaring Symbols**：`https://github.com/soaring-symbols/soaring-symbols`
     - 提供统一风格绘制的标准化 SVG 图形标与尾翼标，按 IATA/ICAO 索引，含彩色、单色（`-mono`）及深底适配变体（`-dark`）。
   - **Flyt Wingsuit**：`https://github.com/leonardomoreira/flyt-wingsuit`
     - 按航司区分 `symbol`（透明图形标）、`tail`（尾翼标）与 `logo`（完整版式），提供 SVG/PNG 并按 IATA/ICAO 索引。
   - **Simple Icons**：`https://simpleicons.org`（仓库 `https://github.com/simple-icons/simple-icons`）
     - CC0 单色品牌矢量标，覆盖部分国际航司，反白后适合作为深底备用图形标。
   - *许可边界*：上述社区仓库仅用于**用户本人本地视频**备选，不得仅因可下载就宣称具备公开再分发权，也不得未经用户确认打包进开源仓库。

## 3. Agent 获取与验收流程

1. 先运行 `python scripts/generate_video.py ... --plan-only`，从 `video-audit.json` 或缺失提示中整理全年涉及的全部执飞航司及 IATA 两位代码（优先复用已有 `report-config.json` 中已核准且适合深底的标志）。
2. 若有缺失或仅有宽版白底字标，向用户说明具体缺失航司，并征求用户决定：
   - 授权 Agent 按上述渠道协助查找并下载至指定的私有目录；
   - 由用户自行提供本地目录（`--logo-dir`）；或
   - 明确选择 `--no-logos`（仅显示航司文字）。
3. 获准联网获取后，逐个核对：是否为正确航司、是否图形标/尾翼标且比例合适、是否透明背景、在 `#050e1a` 深底上是否清晰、是否保存来源/许可/哈希记录。
4. 若通过 `report-config.json` 管理，使用 `scripts/acquire_report_asset.py` 生成带 `sha256`、`source`、`credit`、`license`、`accepted_by_user: true`、`rights_confirmed: true` 的配置片段并合并；若用户明确只用于个人本地视频，可直接存入私有 `--logo-dir` 目录（`<IATA>.png` 或 `<IATA>.svg`）。
5. **必跑 `--preview` 目视复核**：检查每一家航司的预览帧，确认无白底方块、无裁切、无拉伸变形、无深色糊成一团。发现问题的个别航司替换或调整后再渲染完整视频。
6. 若用户对某些航司暂未取得合适图标，明确报告未解决项并由用户选择补充或改用 `--no-logos`，不要用纯色块或伪造图形冒充航司标志。
