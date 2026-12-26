# PictTrace · 溯影

> 带 Web 界面与 Docker 镜像的图片溯源 + 同帧视频检索系统，支持 **x86_64 (amd64) Linux** 与 **ARM64 (aarch64) Linux**。

PictTrace 把人工"以图搜图 → 翻图集/笔记 → 下载候选视频 → 逐帧比对 → 留证报告"的完整流程自动化。上传一张图片后，系统会并行检索 **28 个平台/渠道**，对图片与视频帧执行严格同图判定（默认阈值 0.85），命中后保留截图、时间点、来源链接与可复现报告，不把"风格相似"误判为出处。

> 设计原则：**宁可标"疑似/待验证"，也不伪造命中**。只有综合分 ≥ 阈值的同图/同帧才会进入"命中结果"；介于 `阈值 - 疑似区间宽度` 与 `阈值` 之间的候选进入"疑似待验证"；其余进入"候选排行"留档。

---

## v1.1.1 更新：B 站长视频与字幕线索修复

- **B 站 UP 主全量投稿枚举**：识别到检索词命中 UP 主后，按 `pubdate` 翻页枚举全部投稿（实测 315 条），不再停留在默认排序前 12 条。
- **弹幕文字线索定位时间点**：把 OCR 字幕片段（如「防卡 威都」）与 B 站弹幕做模糊匹配，直接生成精确时间窗；中文标题线索优先于 `zNyxblewup` 这类系列内常见玩家名。
- **精确时间窗直接抽帧**：弹幕已定位时间点时，只扫描该窗口，不再追加无关的 Storyboard 窗口。
- **B 站 412 抗封禁**：搜索接口带退避重试；失败时回退到搜索页 HTML 候选，并用移动端视频页解析 `cid`/MP4 直链。
- **强线索命中后提前结束**：高置信命中已验证后停止扫描剩余低优先级视频。
- **实测**：TNT 截图 → `BV1xGCZzaEMC`《【Spoke/熟】《我的世界》万人大战：末地VS下界》→ 03:53:14（13994.4s），准确度 0.8698。

---

## v1.1.0 更新：只输入一张图片，系统自己找线索

- **主流程彻底改为“只传图”**：新建任务页只保留图片上传与可选标题；关键词/描述收进折叠的“可选补充线索”，不填也自动完成 OCR → 线索提取 → 多平台检索。
- **截图/视频截图自动 OCR（RapidOCR ONNX）**：自动读画面文字、过滤“333人在看”这类 UI 噪声、拆开粘连的平台后缀（如 `uGoldMcbilibili` → `uGoldMc`），对拉丁 ID 自动回查 B 站作者并纠错（实测 `uGoldMc` → `AuGoldMC`）；纯插画无可读文字时才回退到默认题材关键词包。
- **视频深搜不再整片下载**：对 B 站长视频先拉 storyboard 拼图做时间窗预筛，再只对可疑窗口用 ffmpeg 远程抽 5fps 帧做精细匹配；短预告直接抽帧。支持视频时间窗、最大扫描时长（默认 6 小时）配置。
- **匹配更抗裁切、抗黑边、抗压缩**：自动检测黑边/UI 侧栏/白边生成多 ROI 变体；模板匹配 + 感知哈希双门控（`template ≥ 0.68` 且 `hash_sim ≥ 0.62`），视频粗筛门控 + 峰值附近多尺度细化；长视频粗筛 ~2ms/帧，命中后精扫到 25fps。
- **结果按准确度从高到低排列，并明确“在哪里找到”**：结果卡显示第几名、准确度等级（精确同图/高置信/疑似）、平台、检索词、搜索结果的第几位、作者、原帖链接；任务接口回填 `query/extra/source/subscores`，报告同步输出 OCR 线索与纠错记录。
- **检索覆盖更公平**：堆糖/搜狗图片按查询均分候选配额，避免第一条泛化关键词吃满 80 条导致其余关键词没跑；默认启用 24 个免认证平台；B 站搜索改 JSON API + 首页 Cookie 预热，规避 412。
- **版本**：`app/config.py` 与 `pyproject.toml` 均为 `1.1.0`；`/api/health` 返回 `ocr: true`、`storyboard_prefilter: true`。

---

## 界面预览

| 新建溯源 | 任务详情 |
| --- | --- |
| ![新建溯源](docs/screenshots/new_task.png) | ![任务详情](docs/screenshots/task_detail.png) |

| 候选排行 | 设置 |
| --- | --- |
| ![候选排行](docs/screenshots/candidates.png) | ![设置](docs/screenshots/settings.png) |

| 平台说明（28 个） | 任务队列 |
| --- | --- |
| ![平台说明](docs/screenshots/platforms.png) | ![任务队列](docs/screenshots/tasks.png) |

---

## 目录

- [功能总览](#功能总览)
- [系统架构](#系统架构)
- [快速开始（Docker）](#快速开始docker)
- [本地开发与测试](#本地开发与测试)
- [使用指南](#使用指南)
- [匹配算法与验收标准](#匹配算法与验收标准)
- [平台清单与凭证](#平台清单与凭证)
- [设置项说明](#设置项说明)
- [API 摘要](#api-摘要)
- [命令行客户端](#命令行客户端)
- [数据目录与备份](#数据目录与备份)
- [安全与合规](#安全与合规)
- [已知限制与排障](#已知限制与排障)
- [验证记录](#验证记录)
- [扩展新平台](#扩展新平台)

---

## 功能总览

- **Web 界面**：原生单页应用（深色玻璃拟态、响应式），含新建溯源、任务队列、任务详情、设置、平台说明 5 个页面，无外部 CDN 依赖。
- **双输入**：拖拽/选择本地图片（JPG/PNG/WebP/GIF/AVIF，≤60MB），或填写公网图片 URL 由服务端下载。
- **28 个内置平台适配器**：
  - 以图搜图 9 个：Yandex、SauceNAO、IQDB、trace.moe、百度识图、ascii2d、Google Lens (SerpAPI)、Bing Visual Search、TinEye API；
  - 图片搜索 2 个：搜狗图片、Yandex 图片；
  - 社交/社区 8 个：堆糖、花瓣、微博、小红书、抖音、B站、Pixiv、Bing 站点检索（知乎/贴吧/Lofter/Pinterest/X/Reddit 等）；
  - 全网搜索 1 个：Bing 全网检索（RSS）；
  - 视频 1 个：YouTube（yt-dlp）；
  - 图库/Booru 7 个：yande.re、Danbooru、Zerochan、Konachan、Gelbooru、Safebooru、e-shuushuu。
- **深度检索**：
  - 中文默认关键词 + 英文/日文关键词（含 Booru 标签语义），可自定义关键词、图片描述与标签；
  - 可选 OpenAI 兼容 Vision 模型自动看图扩词（默认关闭）；
  - 展开图集/笔记全部配图：堆糖帖子、小红书笔记配图、抖音图集、微博多图、Pixiv 多页、Booru 条目；
  - Bing 站点 Dork 扩展：`site:zhihu.com`、`site:tieba.baidu.com`、`site:lofter.com`、`site:pinterest.com`、`site:x.com`、`site:reddit.com` 等，可自定义站点列表；
  - B站 `view + playurl` 解析视频直链，抖音 share 页解析图集/视频，X/Twitter 经 fxtwitter 解析；
  - 反查 + 关键词 + 图库 + 视频多路融合，候选统一去重、下载、打分、排序。
- **严格匹配引擎**：
  - aHash / dHash / pHash / wHash 感知哈希、HSV+RGB 颜色直方图、多尺度模板匹配（正向 + 反向裁剪）、ORB 特征证据；
  - 图片与视频帧分别计分；输出分项分数便于复核；
  - 命中、疑似、普通候选三级分流；支持生成目标图/命中图对比拼图。
- **视频逐帧检索**：
  - 抽帧率强制 ≥ 5 fps；`step = floor(fps / video_fps)` 保证 OpenCV 常规读取的有效抽帧率不低于设定值；
  - 粗扫命中峰值后，对峰值附近 ±2 秒做原生全帧精扫（`refined=true`）；
  - OpenCV 失败时用 ffmpeg 抽帧兜底；支持时长、帧数、候选数量上限与任务取消；
  - 命中截图命名 `命中_平台_视频号_时间点.png`（例如 `命中_bilibili_BV1xxx_00-37.png`），报告与界面给出精确到秒的时间点。
- **任务系统**：SQLite（WAL）持久化任务/候选/命中/日志/设置；后台调度线程池；可配置任务并发、平台并发、下载并发；失败任务可重试、运行中可取消；服务重启时中断任务标记失败。
- **报告与留证**：Markdown/JSON 报告、ZIP 证据包（报告 + 命中截图 + 对比图 + 命中元数据）、追加式 `溯源日志.md`、界面内复制摘要/链接/截图路径、截图灯箱放大。
- **安全**：非 root 容器（uid 10001）、可选 HTTP Basic Auth、Cookie/API Key 仅保存在本地 SQLite 且接口返回脱敏为 `********`、默认禁止访问内网/回环 URL（防 SSRF）、上传校验（大小/图片解码）、报告与静态页 XSS 转义。
- **自动化**：完整 REST API + 纯标准库 CLI 客户端 + 多架构 GitHub Actions 工作流。

---

## 系统架构

```
┌────────────────────────────────────────────────────────────────────┐
│  Browser (原生 SPA: index.html + app.css + app.js)                  │
│  新建溯源 / 任务队列 / 任务详情(7 tabs) / 设置 / 平台说明              │
└──────────────────────────────┬─────────────────────────────────────┘
                               │ HTTP JSON / multipart
┌──────────────────────────────▼─────────────────────────────────────┐
│  FastAPI (app/main.py)  — 可选 Basic Auth / 静态资源 / 媒体文件        │
│    ├─ API: tasks / assets / settings / platforms / reports / export │
│    └─ 装饰: target_preview_url, report_urls, 命中截图 URL               │
├────────────────────────────────────────────────────────────────────┤
│  TaskQueue (app/queue.py)  — 进程内 dispatcher + worker 线程 + 取消    │
├────────────────────────────────────────────────────────────────────┤
│  Pipeline (app/pipeline.py)                                         │
│    加载目标图 → 生成检索词 → 并行执行平台适配器 → 候选去重/展开          │
│    → 下载/比对图片 → 下载/抽帧/比对视频 → 判定 hit/suspect/candidate   │
│    → 生成对比图/截图 → 报告(MD/JSON) → 追加日志 → 完成                │
├──────────────────────────────┬─────────────────────────────────────┤
│  Adapters (28)               │  Core                               │
│  app/adapters/*.py           │  matcher.py  哈希/模板/颜色/ORB       │
│  BaseAdapter 统一契约          │  media.py    探测/抽帧/精扫/截图      │
│  HttpClient 每主机限速/重试     │  keywords.py 关键词/Vision 扩词       │
│  reverse / search_engines /  │  reporting.py MD/JSON/日志/导出        │
│  social / video / booru /    │  db.py       sqlite3 WAL              │
│  dork / pixiv_youtube        │  security.py SSRF/脱敏/校验            │
└──────────────────────────────┴──────────────┬──────────────────────┘
                                              │
                               ┌──────────────▼──────────────┐
                               │  /app/data (volume)         │
                               │  pictrace.db, uploads/,     │
                               │  candidates/, videos/,      │
                               │  frames/, hits/, reports/,  │
                               │  logs/, 溯源日志.md           │
                               └─────────────────────────────┘
```

关键文件：

| 文件 | 职责 |
| --- | --- |
| `app/main.py` | FastAPI 入口、全部 API 路由、Basic Auth、上传/素材、报告与导出 |
| `app/pipeline.py` | 单任务完整执行流程、候选去重、图片/视频比对、命中落库、进度与取消 |
| `app/queue.py` | 任务调度器与 worker、并发控制、中断任务恢复 |
| `app/matcher.py` | 指纹、颜色直方图、多尺度模板匹配、反向裁剪、ORB、综合评分与分项 |
| `app/media.py` | 图片读取/归一化、视频探测、OpenCV 抽帧、±2s 精扫、ffmpeg 兜底、截图绘制 |
| `app/adapters/*.py` | 28 个平台适配器与 `BaseAdapter` / `SearchContext` / `HttpClient` |
| `app/keywords.py` | 选项归一化、检索词构建、可选 Vision 扩词 |
| `app/reporting.py` | Markdown/JSON 报告、追加日志、ZIP 证据包 |
| `app/db.py` | SQLite schema 与 CRUD（settings/tasks/logs/candidates/hits） |
| `app/security.py` | URL 校验、SSRF 防护、secret 脱敏、图片/文件名校验 |
| `app/static/*` | 原生单页前端（无构建步骤） |
| `scripts/pictrace_cli.py` | 纯标准库 CLI 客户端（run/status/export/platforms/health） |
| `tests/*.py` | unittest 单元测试与集成测试 |

---

## 快速开始（Docker）

### 方式一：Docker Compose（推荐）

```bash
cd pictrace
docker compose up -d --build
# 打开 http://localhost:8000
docker compose logs -f --tail=200 pictrace
```

- 默认把容器 8000 映射到宿主机 8000，数据持久化在命名卷 `pictrace_data:/app/data`。
- 修改端口：`PICTRACE_PORT_HOST=8080 docker compose up -d`。
- 容器内以 `pictrace`（uid/gid 10001）运行；若你改成宿主机目录挂载（如 `./data:/app/data`），请先授权：

```bash
mkdir -p data && sudo chown -R 10001:10001 data
```

### 方式二：直接 docker build / run

```bash
docker build -t pictrace:1.0.0 .
docker run -d --name pictrace \
  -p 8000:8000 \
  -v pictrace_data:/app/data \
  --restart unless-stopped \
  pictrace:1.0.0
```

可选环境变量：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `PICTRACE_DATA_DIR` | `/app/data` | 数据目录（SQLite、上传、截图、报告） |
| `PICTRACE_PORT` | `8000` | 容器内监听端口（同时用于 HEALTHCHECK） |
| `PICTRACE_AUTH_USER` / `PICTRACE_AUTH_PASSWORD` | 空 | 同时设置后对 Web 与 API 启用 HTTP Basic Auth；`/api/health` 保持公开 |
| `PICTRACE_ALLOW_PRIVATE_URLS` | `0` | 设为 `1` 才允许抓取内网/回环地址（仅在可信内网使用） |
| `PICTRACE_DB_PATH` | `<data>/pictrace.db` | 自定义 SQLite 文件路径 |
| `PICTRACE_FFMPEG` / `PICTRACE_FFPROBE` / `PICTRACE_YTDLP` | PATH 自动查找 | 覆盖二进制路径 |

### 多架构构建（x86_64 + ARM64）

镜像基于 `python:3.12-slim-bookworm`，所有 Python 依赖（FastAPI/uvicorn/httpx/Pillow/OpenCV-headless/NumPy/lxml/yt-dlp 等）均提供 `cp312` 的 `x86_64` 与 `aarch64` manylinux wheel。已在本机核对 `requirements.txt` 的 ARM64 wheel 全部可解析。

```bash
# 1) x86 主机交叉构建并推送到镜像仓库（同时生成 amd64 + arm64 manifest list）
docker buildx create --name pictrace-builder --use
docker buildx inspect --bootstrap
docker buildx build \
  --platform linux/amd64,linux/arm64 \
  -t registry.example.com/team/pictrace:1.0.0 --push .

# 2) 只构建本机架构并加载到本地 docker
docker buildx build --platform linux/amd64 --load -t pictrace:1.0.0 .

# 3) 仅交叉构建 arm64 并加载（x86 主机需要 binfmt/QEMU，构建较慢）
docker buildx build --platform linux/arm64 --load -t pictrace:1.0.0-arm64 .

# 4) 在 ARM64 Linux 主机（如香橙派 5 Pro/6 Plus、树莓派 4/5 64 位系统）原生构建
docker build -t pictrace:1.0.0 .
docker run -d --name pictrace -p 8000:8000 -v pictrace_data:/app/data pictrace:1.0.0
```

Makefile 快捷目标：

```bash
make build          # 构建本机架构镜像
make up / down      # docker compose up -d --build / down
make buildx PUSH=1  # 多架构构建并推送（REGISTRY_IMAGE=yourrepo/pictrace:1.0.0）
make build-arm64    # 交叉构建并 --load arm64（需 QEMU）
make build-amd64    # 构建并 --load amd64
```

ARM 平台说明：

- 支持 **ARM64 / aarch64** Linux；不支持 32 位 ARMv7（依赖在 PyPI 无对应 wheel）。
- 本项目的目标设备若是 **RISC-V（如 SpacemiT K1 / 香橙派 RV2）**，不属于 Linux ARM64，官方镜像暂不覆盖（NumPy/OpenCV 无 riscv64 PyPI wheel，需要自行在板端编译）。
- ARM 板卡建议 ≥4GB 内存、≥2 核；逐帧视频扫描是 CPU 密集任务，低配板卡建议在设置里降低 `video_max_seconds`、`video_max_total` 与并发，优先用"快速"预设。
- 首次启动后可访问 `/api/health` 查看 `arch` 字段确认架构与 ffmpeg/yt-dlp 可用状态。

### 验证容器

```bash
curl -fsS http://localhost:8000/api/health
docker exec pictrace python scripts/pictrace_cli.py --base-url http://127.0.0.1:8000 health
```

---

## 本地开发与测试

要求：Python 3.11/3.12、ffmpeg/ffprobe、Node（仅用于 JS 语法检查）。`yt-dlp` 为可选（缺省时 YouTube 通道标记不可用，其余 27 个平台正常）。

```bash
cd pictrace
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
make dev                 # http://127.0.0.1:8000，数据目录 ./data
# 或：
PICTRACE_DATA_DIR=./data python -m uvicorn app.main:app --host 0.0.0.0 --port 8000

make lint                # compileall + node --check + pip check
make test                # python3 -m unittest discover -s tests -v
```

不安装 Docker 也能直接开发运行；不建议在 Windows 原生 Python 上跑（路径与 ffmpeg 依赖未做 Windows 适配，推荐 WSL2/Docker）。

---

## 使用指南

### 1. 新建溯源

1. **目标图片**：选择"本地上传"拖拽图片，或切到"图片 URL"填公网地址。上传后显示缩略图与自动标题（可改）。
2. **检索关键词（可选）**：每行一条，未填时使用设置里的默认关键词（中文女头词 + 英文 + 日文共 9 条）。图片描述可自动生成额外查询与"…原图 出处"查询。
3. **平台范围**：按类别筛选（全部/以图搜图/图片搜索/社区平台/网页检索/视频/图库）；支持全选/清空/推荐（默认 18 个）。带"需凭证"徽标的平台建议先在设置里配置 Cookie 或 API Key。
4. **扫描深度与匹配参数**：
   - 右上角预设：`快速 / 标准 / 深度 / 极致`；
   - 可逐项调整阈值、疑似区间宽度、每通道页数/结果数/关键词数、并发、是否视频扫描、抽帧率（最低 5）、单视频最长秒数、每平台视频候选、整任务视频上限、Booru 英文标签、Bing 站点列表。
5. 点击 **开始全平台溯源** → 自动跳到任务详情页轮询进度。

| 预设 | 页数 | 每平台结果 | 每平台关键词 | 图集展开 | 视频扫描 | 单视频秒数 | 每平台视频 | 总视频 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 快速 quick | 1 | 40 | 3 | 开（≤5） | **关** | 180 | 2 | 8 |
| 标准 standard | 2 | 80 | 6 | 开（≤15） | 开 | 300 | 5 | 20 |
| 深度 deep | 3 | 160 | 10 | 开（≤25） | 开 | 600 | 12 | 40 |
| 极致 extreme | 5 | 300 | 16 | 开（≤40） | 开 | 1200 | 25 | 80 |

预设只填充表单参数，任务创建后即固化，不会随之后改设置而变化。

### 2. 任务详情

- 顶部：任务状态、进度条、阈值、视频开关、目标图尺寸与 pHash；操作：重试、复制摘要、导出证据 ZIP、Markdown 报告。
- 统计卡：图片已比对、命中 ≥阈值、疑似/待验证、视频扫描、最高综合分、通道完成数。
- 标签页：
  - **命中结果**：仅 ≥ 阈值的同图/同帧。图片命中显示来源页/原图/截图/分项分数条；视频命中显示 `命中时间点 00:37（37.00 秒）`、"打开视频时间点"（B站带 `?t=37`）、视频直链与截图。点击截图可灯箱放大。
  - **疑似待验证**：分数落在 `[阈值 - 区间, 阈值)` 的候选，明确标注待验证，不冒充命中。
  - **视频扫描**：所有实际扫描过的视频候选、最佳帧时间点、时长、查询词与命中截图。
  - **候选排行**：按综合分排序的图片候选表，含预览、平台、分数、标题/来源、作者、检索词与判定。
  - **通道状态**：各平台状态（完成/失败/跳过）、耗时、产出数、错误摘要与执行查询。
  - **运行日志**：带时间戳的结构化日志。
  - **报告**：渲染 Markdown 报告；API 可获取 Markdown/JSON。

### 3. 设置页

- 扫描默认参数、并发与网络（超时/延迟/UA/代理）、视频扫描默认值、Booru 标签、Bing 站点、默认关键词；
- 各平台 Cookie 与 API Key（已保存的敏感项显示 `********`，留空不修改，勾选"清除"才清空）；
- 可选 Vision 模型：OpenAI 兼容 `base_url`、`api_key`、`model`，开启后根据目标图生成额外语种/场景检索词；
- 报告与日志：自动追加 `溯源日志.md` 开关与日志文件名。
- 保存后立即对新任务生效；敏感值不会在 `GET /api/settings`、日志或报告中回显。

### 4. 平台说明页

显示每个平台的 ID、名称/描述、类别、支持类型（图片/视频）、默认启用、是否需要凭证、当前是否可用与原因（例如"未配置 serpapi_key"、"未安装 yt-dlp"）。

---

## 匹配算法与验收标准

### 图片评分

```
score = 0.64 * 模板匹配分
      + 0.28 * 感知哈希相似度
      + 0.08 * 颜色直方图相似度
      (+ 最多 0.03 ORB 特征加分，仅当特征匹配显著时)
```

- 感知哈希相似度：aHash/dHash/pHash/wHash（64 bit）逐位比较，综合为 0~1；
- 模板匹配：多尺度归一化相关系数（`TM_CCOEFF_NORMED`）取最大值；
- 反向裁剪：把候选图按比例裁剪后再与目标图匹配，抵抗"截图带边框/文字/拼图"场景；
- 颜色直方图：HSV + RGB 联合相似度；
- 分项写入候选 `subscores`，界面与报告展示，便于人工复核。

### 视频帧评分

```
frame_score = 0.68 * 模板匹配分
            + 0.24 * 反向裁剪哈希相似度
            + 0.08 * 颜色直方图相似度
```

### 判定规则

| 判定 | 条件 | 说明 |
| --- | --- | --- |
| `verified`（命中） | `score >= threshold`（默认 0.85） | 视为"同一张图 / 同一帧"；允许缩放、压缩、加滤镜、加边框、加文字、改色调 |
| `suspect`（疑似/待验证） | `threshold - suspect_margin <= score < threshold` | 仅作为线索，不当作命中 |
| `candidate` | 低于疑似区间 | 留档排行，便于排查漏检 |

- 不接受"风格相似 / 同画师其他作品 / 同题材头像"作为命中；
- 阈值可在设置或单任务中调整，范围 0.5~0.995；默认 0.85，建议不要低于 0.80。

### 视频抽帧与命中留证

1. ffprobe 读取视频时长、原生 fps、分辨率；超过 `video_max_seconds` 的视频标记超长跳过（日志说明）。
2. 设定 `video_fps = max(5, 用户设置)`；OpenCV 读取步长 `step = max(1, floor(source_fps / video_fps))`，确保有效抽帧率不低于 5fps（30fps 源 → 每 6 帧取 1 帧；25fps 源 → 每 5 帧取 1 帧）。
3. 粗扫：逐帧比对，记录最高分与峰值时间；实时输出进度（每 N 帧更新）。
4. 精扫：若峰值进入疑似区间以上，对峰值前后 ±2 秒从视频头重新定位到该区间，**逐帧（每帧）** 比对，取全局最高分；`refined=true` 表示经过了精扫。
5. 若 OpenCV 无法打开（编码缺失等），回退为 ffmpeg 按 `fps=video_fps` 抽帧到 `frames/<task_id>/` 再比对。
6. 命中截图保存到 `hits/命中_{平台}_{视频号}_{MM-SS}.png`（时间点四舍五入到秒），同时在命中记录中保存 `timestamp_sec`（精确到 0.01 秒）与最佳分数。
7. 报告中对视频命中给出精确到秒的 `mm:ss` 时间点、来源链接与截图相对路径；B站链接自动追加 `?t=<秒>`。

> 说明：受 `video_max_seconds`、`video_max_total`、平台只提供低清预览流等因素影响，视频检索是有限深度的抽样验证；报告会记录实际扫描的视频数与跳过原因。若怀疑长视频中含目标帧，应在设置里调大时长上限后重试。

---

## 平台清单与凭证

"默认"列表示新任务默认勾选。带凭证的平台未配置时仍可尝试（小红书/抖音容易触发登录/风控），设置对应 Cookie 或 API Key 后可用性会提升。

| ID | 名称 | 类别 | 类型 | 需凭证 | 默认 | 备注 |
| --- | --- | --- | --- | --- | --- | --- |
| `yandex_reverse` | Yandex 以图搜图 | 反查 | 图片 | 否 | 是 | 上传图片反查；可能遇到验证码 |
| `saucenao` | SauceNAO | 反查 | 图片 | 可选 `saucenao_api_key` | 是 | 有 Key 用 API，无 Key 回退 HTML 解析（过滤占位图） |
| `iqdb` | IQDB | 反查 | 图片 | 否 | 是 | 二次元图库反查，限速较严 |
| `trace_moe` | trace.moe | 反查 | 图片/视频 | 否 | 是 | 动画镜头反查，返回动画/集数/时间点与预览视频 |
| `baidu_reverse` | 百度识图 | 反查 | 图片 | 否 | 是 | 上传接口，接口变动时可能失效并记日志 |
| `ascii2d` | ascii2d | 反查 | 图片 | 否 | 否 | 二次元图片反查（色合检索/特征检索） |
| `google_lens_api` | Google Lens (SerpAPI) | 反查 | 图片 | 是 `serpapi_key` | 否 | **仅支持公网 image_url**；本地图片会跳过并提示 |
| `bing_visual_api` | Bing Visual Search | 反查 | 图片 | 是 `bing_visual_search_key` | 否 | Azure Visual Search API，上传文件字节 |
| `tineye_api` | TinEye API | 反查 | 图片 | 是 `tineye_api_key` | 否 | 官方付费 API |
| `sogou_images` | 搜狗图片 | 图片搜索 | 图片 | 否 | 是 | 关键词图片搜索 |
| `yandex_images` | Yandex 图片 | 图片搜索 | 图片 | 否 | 是 | 中/英/日关键词图片搜索 |
| `duitang` | 堆糖 | 社区 | 图片 | 否 | 是 | 搜索 + 进入帖子展开全部配图；历史目标图命中过两次搬运帖 |
| `huaban` | 花瓣 | 社区 | 图片 | 否 | 是 | 花瓣采样搜索 |
| `weibo` | 微博 | 社区 | 图片/视频 | 可选 `weibo_cookie` | 是 | 移动端搜索接口；Cookie 可提高成功率 |
| `xiaohongshu` | 小红书 | 社区 | 图片/视频 | 推荐 `xiaohongshu_cookie` | 是 | 搜索 + 笔记弹层展开全部配图；触发扫码/频繁验证会自动跳过，不绕过 |
| `douyin` | 抖音 | 视频 | 图片/视频 | 可选 `douyin_cookie` | 是 | 搜索结果解析 share 页：图集多图、视频直链/aweme_id |
| `bilibili` | 哔哩哔哩 | 视频 | 视频 | 可选 `bilibili_cookie` | 是 | 搜索视频/专栏/图集；候选视频经 view + playurl 取直链（带浏览器 UA） |
| `pixiv` | Pixiv | 图片 | 图片 | 可选 `pixiv_cookie` | 是 | 搜索 AJAX（多页插画）；可配 PHPSESSID 等 Cookie |
| `web_dork` | Bing 站点检索 | 网页 | 图片/视频 | 否 | 是 | 站点定向 Dork：知乎/贴吧/Lofter/Pinterest/X/Reddit…（RSS） |
| `bing_web` | Bing 全网检索 | 网页 | 图片/视频 | 否 | 否 | 不限站点的全网检索，噪声较大 |
| `youtube` | YouTube | 视频 | 视频 | 否 | 否 | 搜索 + yt-dlp 解析与下载；依赖 yt-dlp，网络受限时可能失败 |
| `yande_re` | yande.re | 图库 | 图片 | 否 | 是 | JSON API 标签检索，适合二次元插画出处 |
| `danbooru` | Danbooru | 图库 | 图片 | 否 | 是 | 公开 JSON API 标签检索，标注画师/角色标签与 source 原出处 |
| `zerochan` | Zerochan | 图库 | 图片 | 否 | 是 | 标签搜索 + og:image 解析 |
| `konachan` | Konachan | 图库 | 图片 | 否 | 否 | 壁纸向图库 |
| `gelbooru` | Gelbooru | 图库 | 图片 | 可选 `gelbooru_api_key`/`gelbooru_user_id` | 否 | 配置 Key 后 API 更稳定 |
| `safebooru` | Safebooru | 图库 | 图片 | 否 | 否 | 全年龄向图库 |
| `eshuushuu` | e-shuushuu | 图库 | 图片 | 否 | 否 | 页数较少，HTML 解析 |

### 如何配置 Cookie

1. 在桌面浏览器登录对应平台（仅使用你自己的账号）；
2. 打开开发者工具 → Network → 刷新页面 → 任选一个本站 XHR/文档请求 → 复制请求头里的完整 `Cookie` 值；
3. 粘贴到 **设置 → 凭证** 对应栏并保存，例如 `xiaohongshu_cookie`、`douyin_cookie`、`bilibili_cookie`、`pixiv_cookie`、`weibo_cookie`。

Cookie 属于敏感凭据：只保存在你的本地 SQLite，接口不会回显；但请勿在不可信机器上填写，Cookie 过期后需重新获取。出现验证码/扫码/设备验证时，系统会记录"通道跳过/失败"而不会尝试绕过。

### 如何配置 API Key

- `serpapi_key`：SerpAPI（Google Lens 引擎），仅接受公网图片 URL；
- `bing_visual_search_key`：Azure Bing Visual Search；
- `tineye_api_key`：TinEye API；
- `saucenao_api_key`：SauceNAO（可选）；
- `gelbooru_api_key` + `gelbooru_user_id`：Gelbooru（可选）。

---

## 设置项说明

设置保存在数据库 `settings` 表，也作为新任务的默认选项。每项任务创建时把当时的选项固化进任务记录。

| 分组 | 键 | 默认 | 说明 |
| --- | --- | --- | --- |
| 匹配 | `threshold` | 0.85 | 命中阈值（0.5~0.995） |
| 匹配 | `suspect_margin` | 0.10 | 疑似区间宽度（0~0.3），疑似下限 = 阈值 − 宽度 |
| 匹配 | `min_store_score` | 0.30 | 低于此分数的候选不落库，减少噪声 |
| 检索 | `max_pages` | 2 | 每通道最多翻页数（1~10） |
| 检索 | `max_results_per_platform` | 80 | 每平台最多候选数（1~500） |
| 检索 | `max_queries_per_platform` | 6 | 每平台最多使用的检索词数（1~30） |
| 检索 | `expand_notes` | true | 展开图集/笔记全部配图 |
| 检索 | `max_note_expansions` | 15 | 每任务最多展开笔记/帖子数（0~60） |
| 检索 | `dork_queries_per_site` | 3 | 每个 Dork 站点最多查询数（1~5） |
| 检索 | `dork_results_per_query` | 12 | 每条 Dork 查询最多结果数（3~50） |
| 并发 | `platform_concurrency` | 4 | 平台适配器并发（1~16） |
| 并发 | `download_concurrency` | 8 | 候选下载/比对并发（1~32） |
| 并发 | `task_concurrency` | 1 | 同时运行的任务数（1~4，需重启/下次调度生效） |
| 并发 | `adapter_timeout` | 120 | 单平台适配器超时秒数（15~1200） |
| 网络 | `request_timeout` | 20 | 单 HTTP 请求超时（5~120s） |
| 网络 | `request_delay` | 0.4 | 同主机请求间隔（0~5s，每主机串行排程，避免限流） |
| 网络 | `download_timeout` | 25 | 下载超时（5~120s） |
| 网络 | `max_download_mb` | 30 | 单张候选图最大下载体积（1~300MB） |
| 网络 | `max_video_mb` | 250 | 单个视频最大下载体积（10~2000MB） |
| 网络 | `proxy_url` | 空 | 可选 HTTP/SOCKS 代理（httpx 代理 URL） |
| 网络 | `user_agent` | Chrome UA | 请求 UA（B站视频直链需要浏览器 UA） |
| 视频 | `video_enabled` | true | 是否下载候选视频并逐帧比对 |
| 视频 | `video_fps` | 5.0 | 视频抽帧率，强制 ≥5（5~30） |
| 视频 | `video_max_seconds` | 600 | 单视频最长扫描秒数，超长跳过（10~7200） |
| 视频 | `video_max_candidates_per_platform` | 8 | 每平台最多视频候选（0~100） |
| 视频 | `video_max_total` | 30 | 整任务最多视频候选（0~200） |
| 视频 | `video_max_frames` | 6000 | 单视频最多比对帧数（50~50000，作为安全上限） |
| 关键词 | `default_keywords` | 9 行 | 默认检索词（中文/英文/日文） |
| 关键词 | `booru_tags` | `sailor_uniform black_hair short_hair ocean` | Booru 站点标签，空格分隔为 AND |
| 关键词 | `dork_sites` | zhihu/tieba/lofter/pinterest/x/reddit | Bing 站点定向列表 |
| 扩词 | `vision_enabled` | false | 启用 OpenAI 兼容 Vision 自动扩词 |
| 扩词 | `vision_api_base` / `vision_api_key` / `vision_model` | 空 | Vision 接口地址、Key、模型名 |
| 凭证 | 各 `*_cookie` / `*_api_key` | 空 | 见平台清单；接口脱敏 |
| 报告 | `auto_append_log` | true | 自动追加 `溯源日志.md` |
| 报告 | `log_file_name` | `溯源日志.md` | 日志文件名（仅文件名，禁止路径穿越） |

> 修改 `task_concurrency` 后新调度按新值执行；服务端没有重启按钮，必要时 `docker compose restart`。

---

## API 摘要

除非启用 Basic Auth，否则全部接口无需认证（`/api/health` 永远公开）。JSON 错误统一为 `{"detail": "..."}`。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /` | Web 单页应用 |
| `GET /api/health` | 健康检查：版本、架构、ffmpeg/yt-dlp 能力、任务计数 |
| `GET /api/meta` | 平台分类、默认设置、预设、枚举选项 |
| `GET /api/platforms` | 28 平台元数据 + 当前可用性/原因/是否已配置 |
| `POST /api/assets` | 上传图片素材（multipart `file`），返回 `asset_id`、尺寸、哈希、预览 URL |
| `POST /api/tasks` | JSON 创建任务：`image_url` 或 `asset_id`，`title`、`options`、`keywords`、`enabled_platforms` |
| `POST /api/tasks/upload` | multipart 一步创建任务：`file`、`title`、`options`(JSON 字符串)、`keywords` |
| `GET /api/tasks` | 任务列表（`status`/`limit`/`offset`），带目标预览与报告链接 |
| `GET /api/tasks/{id}` | 任务详情：状态、统计、命中、疑似、视频候选、全部候选、通道状态、日志 |
| `POST /api/tasks/{id}/cancel` | 取消排队/运行中的任务 |
| `POST /api/tasks/{id}/retry` | 以相同选项重试（新建任务并返回） |
| `GET /api/tasks/{id}/report?format=md\|json` | 下载 Markdown 或 JSON 报告 |
| `GET /api/tasks/{id}/export` | 下载 ZIP 证据包（MD/JSON 报告 + 命中截图/对比图 + 命中与疑似候选证据文件） |
| `GET /api/settings` / `PUT /api/settings` | 读取/保存设置；敏感项脱敏，`clear_secrets` 可清除 |
| `GET /api/search-log` | 读取追加式溯源日志内容 |
| `GET /media/{file_path}` | 访问上传图、候选图、命中截图、报告等（禁止读取 `.md/.json/.txt` 源文件） |
| `GET /docs` | FastAPI 自动 OpenAPI 文档（启用 Basic Auth 时需登录） |

创建任务示例：

```bash
curl -s -X POST http://127.0.0.1:8000/api/tasks/upload \
  -F "file=@avatar.png" \
  -F 'title=头像溯源' \
  -F 'keywords=水手服 黑短发 少女 海边 插画' \
  -F 'options={"enabled_platforms":["duitang","sogou_images"],"video_enabled":false,"threshold":0.85,"max_results_per_platform":40}'
```

---

## 命令行客户端

`scripts/pictrace_cli.py` 仅依赖 Python 标准库，可放在任意机器上调用 PictTrace 服务（也随镜像打包在 `/app/scripts/`）：

```bash
# 健康检查 / 平台列表
python3 scripts/pictrace_cli.py --base-url http://127.0.0.1:8000 health
python3 scripts/pictrace_cli.py --base-url http://127.0.0.1:8000 platforms

# 上传图片并等待任务完成，导出报告与证据包
python3 scripts/pictrace_cli.py --base-url http://127.0.0.1:8000 run \
  --image ./avatar.png --title "头像溯源" \
  --platforms duitang,huaban,bilibili --no-video \
  --max-results 80 --threshold 0.85 \
  --report-out report.md --zip-out evidence.zip

# 使用图片 URL，启用视频扫描（默认 ≥5fps）
python3 scripts/pictrace_cli.py run --url "https://example.com/a.png" \
  --platforms trace_moe,bilibili --fps 5

# 查询/等待已有任务并导出
python3 scripts/pictrace_cli.py status <task_id> --wait --report-out report.md --zip-out evidence.zip
python3 scripts/pictrace_cli.py export <task_id> --format json --out report.json

# 启用 Basic Auth 时
PICTRACE_AUTH_USER=admin PICTRACE_AUTH_PASSWORD=secret python3 scripts/pictrace_cli.py health
```

`run --no-wait` 只提交任务并返回任务 ID；`--use-default-keywords false` 可关闭默认关键词参与检索。

---

## 数据目录与备份

所有持久化数据位于 `PICTRACE_DATA_DIR`（容器内 `/app/data`）：

```
data/
├── pictrace.db              # SQLite (WAL)：settings/tasks/logs/candidates/hits
├── uploads/                 # 上传的目标素材（图片 + 元数据 json）
├── candidates/<task_id>/    # 下载的候选原图缓存
├── videos/<task_id>/        # 下载的候选视频缓存
├── frames/<task_id>/        # 抽出的关键帧（命中证据）
├── hits/                    # 命中截图与对比图：命中_平台_视频号_时间点.png
├── reports/<task_id>.md|json
├── logs/                    # 按任务日志（如启用）
└── 溯源日志.md               # 追加式检索日志（仅追加，不覆盖历史）
```

- 备份：备份整个数据卷即可（`docker run --rm -v pictrace_data:/data -v $PWD:/backup alpine tar czf /backup/pictrace-backup.tar.gz -C /data .`）。
- 恢复/迁移：停止容器，把备份解压到新卷或目录，保持 uid 10001 可写。
- 清理：停止容器后删除 `data/` 或命名卷会清空所有任务与设置（不可恢复）。
- 临时/测试数据请使用独立的 `PICTRACE_DATA_DIR`，避免污染正式库。

---

## 安全与合规

- **只检索公开可见内容**；不提供登录态破解、验证码绕过、风控规避能力；遇到平台验证请按平台提示自行处理或停用该通道。
- **仅使用你拥有或获得授权的内容**；检索与下载受目标平台服务条款约束，请勿高频滥用（默认 `request_delay=0.4s` + 每主机串行限速）。
- **Basic Auth**：公网部署务必设置 `PICTRACE_AUTH_USER`/`PICTRACE_AUTH_PASSWORD`，并在反向代理上启用 HTTPS。
- **SSRF 防护**：默认禁止访问 `localhost`、私网 IP 与非 http(s) 协议；`PICTRACE_ALLOW_PRIVATE_URLS=1` 仅用于可信内网。
- **凭据保护**：Cookie/API Key 存于本地 SQLite，API 脱敏返回；ZIP 导出与报告不包含凭据；请妥善保护数据卷。
- **容器**：非 root（10001:10001）、`tini` 作为 PID 1、健康检查。
- **版权与署名**：命中只能证明"该页面出现过同一张图/帧"，不等于原作者或授权来源；请结合平台作者信息自行核实并尊重原作者权益。

---

## 已知限制与排障

| 现象 | 原因与处理 |
| --- | --- |
| 小红书通道失败/跳过 | 未登录、Cookie 过期或触发"请求太频繁"/扫码验证。更新 `xiaohongshu_cookie`；仍被风控则暂停该通道，不绕过验证 |
| 抖音/微博/B站返回空 | 平台接口变动或需要 Cookie；先配置对应 Cookie，查看"通道状态"中的错误摘要 |
| Google Lens 提示需要公网 URL | SerpAPI 只能访问公网图片；把目标图上传到图床/对象存储后用"图片 URL"创建任务，或改用其他反查通道 |
| 图片反查被拦截/验证码 | Yandex/百度/Google 等公共入口对数据中心 IP 有验证码；记录日志并跳过，可配置官方 API（Bing Visual Search/TinEye/SerpAPI） |
| 视频候选被跳过 | 超过 `video_max_seconds`、超过 `video_max_total`、下载超过 `max_video_mb`、或直链 403/过期；在日志中查看原因，必要时调大上限并重试 |
| 视频没有命中但肉眼相似 | 默认最低 5fps 抽帧在高速剪辑/短镜头下可能错过；同时确认阈值、时长上限与视频是否被截断；截图只证明采样帧 |
| ARM 板卡构建慢 | 在 x86 上用 buildx + QEMU 交叉构建较慢，建议 CI 构建并推送仓库后在板卡 `docker pull`；或板卡直接 `docker build` |
| ARM 运行慢/内存不足 | 降低平台/下载并发、关闭视频扫描或降低视频上限；宿主机内存 ≥4GB |
| 任务卡在"初始化/下载比对" | 检查网络与平台可达性；查看平台超时（默认 120s，可调高）；取消后重试 |
| 页面打不开 | `docker compose logs` 查看启动日志；确认端口未被占用；`/api/health` 排查 |
| 权限错误 `Permission denied: /app/data` | 宿主机目录挂载时执行 `chown -R 10001:10001 ./data` |
| 报告里是 `running` | 旧版缺陷已修复；报告仅在任务完成后生成并更新状态为 `completed` |
| `yt-dlp` 不可用 | 本地直接运行且未安装时仅 YouTube 通道不可用；执行 `pip install yt-dlp` 或使用 Docker 镜像 |

**本镜像当前环境验证边界**：开发环境没有 Docker 守护进程/docker 命令，因此 `Dockerfile`、`docker-compose.yml`、`Makefile` 与 CI 工作流未在本机实际执行 `docker build`/`docker run`；代码本体、API、匹配引擎、视频逐帧链路、前端与 CLI 均已在本机（x86_64 Python 3.12 + ffmpeg）验证。首次构建若遇网络/基础镜像拉取问题，请检查 Docker 网络与镜像源。

---

## 验证记录

以下为交付前在开发机（x86_64 Linux、Python 3.12.11、ffmpeg/ffprobe 可用、无 Docker）的实测结果：

- `python3 -m compileall -q app tests scripts`、`node --check app/static/app.js`：通过；
- `python3 -m unittest discover -s tests -v`：**29 个测试全部通过**，覆盖：
  - API：健康检查、静态页、28 平台元数据、设置读/写/脱敏/清除、素材上传、空通道任务端到端、上传表单任务、SSRF 拒绝与 404、MD/JSON/ZIP 报告、日志读取、重试；
  - 匹配与媒体：同图精确 1.0；缩放+白边+JPEG 压缩仍 ≥0.85；不同图 <0.80；合成视频 8s 在 4.0s 命中 0.9815 且 `refined=true`；`max_seconds` 截断；取消；对比拼图；
  - 解析器：平衡 JSON、Bing RSS、og:image、fxtwitter、抖音图集/视频/aweme id；
  - 管线视频集成：FakeVideoAdapter + 本地 HTTP 视频，命中视频帧，截图 `hits/命中_fakevideo_vid123_00-04.png`，报告含 `00:04`/作者/标题，日志追加；
- 真实网络冒烟：堆糖真实任务 10 候选约 6s；快速预设 40 候选约 18s；trace.moe 返回 6 候选且视频直链 GET 200；B站搜索返回 6 条干净中文标题、`view+playurl` 取得视频直链（带浏览器 UA 200）；IQDB 0 候选（可能风控/无匹配）；yande.re 0 候选；SauceNAO 过滤占位图；搜狗/Bing Dork 的不相关候选被严格匹配淘汰；
- 无头浏览器端到端（Playwright + Chromium）：28 平台卡片/默认 18 已选/健康状态、设置修改保存与回读（0.85→0.87→0.85）、平台说明 28 行、上传目标图并提交"快速 + 仅堆糖"任务至 100%（40 图比对，0 命中，top 0.6779）、7 个详情标签、任务列表、命中/视频卡片与时间点/灯箱/复制交互（合成测试数据注入验证），Page errors / Console errors / Failed requests 均为空；
- CLI 冒烟：`health`、`platforms`、`run --image 待溯源头像.png --platforms duitang --no-video` 成功，导出 Markdown（8.6KB）与 ZIP 证据包；
- ARM64 依赖核对：`pip download --only-binary=:all: --platform manylinux2014_aarch64 --python-version 3.12 -r requirements.txt` 全部 10 个直接依赖均解析到 aarch64/纯 Python wheel。

**v1.1.0 追加验证（2026-12-25，同一无 Docker 环境）：**

- `python3 -m unittest discover -s tests`：**36 个测试全部通过**（新增 7 个：OCR 粘连 token 拆解、OCR 线索、B 站时长解析、黑边 `find_content_box`、贴图帧命中/无关帧拒绝、默认关键词顺序、报告回填检索词/名次/作者/时间）；
- 真实“只传图、不填关键词”任务（历史头像，平台 = 堆糖 + 搜狗图片 + 花瓣，视频关）：**69 秒完成，140 张图片比对，2 条严格命中**：
  1. `1.0000（极高）` 搜狗图片 → 检索词「水手服 黑短发 动漫女头 海边」→ 搜索结果第 17 位 → 堆糖 `http://www.duitang.com/blog/?id=1519536965`，作者 `iknowimakeucry`，发布 `2024年4月3日 8:39`；
  2. `0.9182（高）` 同词第 20 位 → 堆糖 `http://www.duitang.com/blog/?id=1531615211`，作者 `桃朻`，发布 `2024年7月22日 12:08`；
- 无头 Chromium 实际打开任务详情验证（截图：`运行截图/PictTrace_1.1.0_仅图片输入.png`、`运行截图/PictTrace_1.1.0_自动溯源命中.png`）：首页无主流程关键词输入框；命中卡按分数降序显示排名、准确度等级、“在哪里找到（平台/检索词/第几位）”、作者、发布时间、出处链接与并排对比图；
- B 站截图真实任务（自动 OCR `AuGoldMC` 纠错 → 20 条作者视频 → storyboard 时间窗预筛 + 远程 5fps 抽帧）：当前未命中 ≥0.85 同帧，日志如实记录扫描帧数与 0 命中，不伪造结果；
- 未执行项：当前环境无 `docker`/`podman`，**未实际执行 `docker build`/`docker run`**；仅完成多架构依赖 wheel 核对与 CI 工作流配置（GitHub Actions `linux/amd64,linux/arm64`）。

---

## 扩展新平台

1. 在 `app/adapters/` 新建适配器类，继承 `BaseAdapter`，声明元数据：
   `id`、`name`、`category`、`kinds`、`needs_auth`、`default_enabled`、`description`、`homepage`、`search_modes`、可选 `cookie_setting` / `api_key_setting` / `auth_note`；
2. 实现 `search(ctx) -> list[Candidate]`，使用 `ctx.http`（自带每主机限速、重试、代理、UA）与 `ctx.current_queries()`；需要展开详情的可覆写 `enrich_candidate()`；视频平台覆写 `prepare_video()` 返回 `(direct_url, extra_headers)`；
3. 在 `app/adapters/__init__.py` 注册适配器；
4. 如需新设置项：在 `app/config.py` 的 `DEFAULT_SETTINGS` 增加默认值，敏感项加入 `SECRET_KEYS`；需要单任务选项则在 `app/keywords.py` 的 `SCAN_DEFAULT_KEYS` 与前端表单增加；
5. 前端平台卡片/平台说明表自动从 `/api/platforms` 渲染，无需改 HTML；
6. 在 `tests/` 增加离线解析测试与 Fake 适配器测试，运行 `make test`。

设计约束：适配器只做公开页面/公开 API 的解析；禁止加入绕过验证码、破解登录或伪造请求签名的逻辑；任何不确定的结论必须在日志/报告里标注为疑似。

---

## 版本

**1.1.0** — 只输入图片的自动溯源：RapidOCR 自动线索/纠错、B 站 storyboard 长视频时间窗预筛、多 ROI/门控抗裁切匹配、按准确度排序并展示“在哪里找到（平台/检索词/第几位）”、跨平台回查堆糖作者与发布时间、36 项测试、真实头像命中验证。

**1.0.0** — 首版：28 平台适配器、严格图片/视频帧匹配、任务队列与取消/重试、Web SPA、设置与凭据管理、Markdown/JSON/ZIP 报告与追加日志、REST API、CLI、多架构 Docker/Compose/CI。

> 本仓库未附带开源许可证文件；如需对外分发，请先确认依赖许可证（FastAPI/uvicorn/httpx/Pillow/OpenCV/NumPy/BeautifulSoup/lxml/yt-dlp/ffmpeg 等）并补充合适的 LICENSE。