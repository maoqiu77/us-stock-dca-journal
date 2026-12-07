<a id="中文"></a>

<h1 align="center">持仓手记 · 量化分析</h1>

<p align="center">
  <strong>把投资研究和决策过程，留在自己的工作台。</strong><br>
  持仓 · 行情 · AI 研究 · 量化分析 · 交易复盘
</p>

<p align="center">
  <a href="https://github.com/maoqiu77/us-stock-dca-journal/releases"><img alt="Release" src="https://img.shields.io/github/v/release/maoqiu77/us-stock-dca-journal?display_name=tag&style=flat-square&color=E76F51"></a>
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/github/license/maoqiu77/us-stock-dca-journal?style=flat-square&color=0A7F5A"></a>
  <img alt="Next.js" src="https://img.shields.io/badge/Next.js-16-111111?style=flat-square&logo=nextdotjs&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-0.115+-009688?style=flat-square&logo=fastapi&logoColor=white">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.12+-3776AB?style=flat-square&logo=python&logoColor=white">
  <img alt="Dual Mode" src="https://img.shields.io/badge/Dual--mode-Local_SQLite_%7C_Cloud_Multi--user-7C3AED?style=flat-square">
</p>

<p align="center">
  <a href="#中文">中文</a> · <a href="#english">English</a>
  <br>
  <a href="#核心能力">功能介绍</a> · <a href="#双模式与云端部署">双模式与云端部署</a> · <a href="#产品界面">界面预览</a> · <a href="#下载与运行">本地安装</a> · <a href="#隐私与数据边界">隐私安全</a> · <a href="#开发指南">开发指南</a>
</p>

---

这是一款面向美股个股与 ETF 的投资研究与交易复盘工作台，采用**单仓库双模式**架构：

- **本地模式（`APP_MODE=local`，默认）**：单用户免登录，私有账本与密钥全部留在本机 `storage/local/` SQLite 中。
- **云端多用户模式（`APP_MODE=cloud`）**：支持 Docker Compose 自部署，集成 Firebase 登录、PostgreSQL 16 租户强隔离、多协议 BYOK（自带密钥）加密存储、Redis 共享行情缓存、ARQ 后台异步量化任务、移动端响应式布局与 PWA 添加到主屏幕。

<p align="center">
  <a href="docs/screenshots/overview.png"><img src="docs/screenshots/overview.png" alt="持仓手记总览界面" width="100%"></a>
</p>
<p align="center"><sub>桌面工作台 · 总览、多市场看板、AI 日历、量化分析与交易记录</sub></p>

> [!NOTE]
> 本 README 描述 `main` 分支的源码现状。历史 Releases 中的安装包对应其发布时的桌面本地版本，云端多用户与量化 v6 升级可直接基于 `main` 源码运行或使用 Docker Compose 部署。

> [!WARNING]
> 本项目用于研究与复盘，不连接券商账户执行交易，也不会自动下单。量化结果与 AI 内容不构成投资建议。

## 核心能力

| 观察与记录 | 研究与复盘 |
| --- | --- |
| **📊 资产总览**<br>查看持仓成本、浮动盈亏、今日变动、技术状态与新用户起步引导；仅在部分标的缺报价时展示覆盖提示。 | **✨ AI 投资助手**<br>围绕持仓、标的与新闻连续对话，发送前预览资料范围并冻结快照，支持快速分析与自主研究。 |
| **📈 多市场看板**<br>管理美股、场内 ETF 和场外基金自选，查看数据来源、实时报价与 K 线图（移动端防纵向滑屏误触）。 | **🧠 量化分析（v6 内核）**<br>可复算量化风险画像 + SEC EDGAR 财报回退 + 多角色分批并行研判、多空辩论与风险复核；云端异步后台运行。 |
| **🧾 交易记录**<br>手动录入交易或上传多张券商截图（确认后再写入流水 / 校准检查点），自动维护 FIFO 成本。 | **🗓️ AI 日历与复盘**<br>按日期回看对话、手记、投资判断与投资政策，在总览/日历页按需提醒到期复盘。 |

**桌面端 + 手机端 + PWA**：桌面端提供侧边栏工作台；移动端自动切换为 5-Tab 底部药丸导航与分组式「我的」抽屉，支持 `standalone` PWA 添加到主屏幕、安全区适配与 `≥44px` 触控热区。公开行情不可用时，页面显示明确的不可用状态或带原始观察时间的真实缓存，不会在生产路径混入示例数据。

## 双模式与云端部署

前后端分别通过 `APP_MODE` 与 `NEXT_PUBLIC_APP_MODE` 切换运行模式，保持本地免登录体验 100% 兼容：

| 能力模块 | 本地模式（`APP_MODE=local`，默认） | 云端多用户模式（`APP_MODE=cloud`） |
| --- | --- | --- |
| 用户认证 | 免登录单用户（`local-default`） | Firebase Auth（Google 一键登录 + 邮箱密码注册/登录 + 忘记密码） |
| 数据库 | 本地 SQLite（`storage/local/app.db`） | PostgreSQL 16 + Alembic 顺序迁移（所有私有表按 `user_id` 强隔离） |
| AI 密钥与协议 | 本机分服务商保存 | 多渠道 BYOK（OpenAI 兼容 / Anthropic 原生 / Gemini 原生），Fernet 密文存储 + 场景路由 |
| 量化分析执行 | 本机执行 | Redis + ARQ 独立 Worker 后台异步执行（锁屏/关闭页面不中断，支持取消与恢复） |
| 行情共享缓存 | 本地缓存 | Redis + PostgreSQL 跨用户共享缓存（Singleflight 防击穿 + 陈旧缓存兜底 + 频率限制） |
| 数据备份与恢复 | 本机完整备份下载 + 浏览器草稿导出 | 单用户 JSON/CSV 导入导出 + 服务端 `deploy/backup_db.sh` 每日只写备份到私有 GCS 桶 |
| 本地维护入口 | 保留 GitHub 检查更新 | 自动隐藏并禁用（服务端返回 `403`） |

### 云端容器化部署（Docker Compose + Caddy）

仓库内置生产编排文件 `docker-compose.prod.yml`、自动 HTTPS 反向代理 `deploy/Caddyfile`、环境变量模板 `.env.cloud.example` 与 GCS 定时备份脚本 `deploy/backup_db.sh`：

```bash
umask 077
cp .env.cloud.example .env.cloud
chmod 600 .env.cloud
# 填写域名、数据库密码、Fernet 主密钥及 Firebase 配置（严禁提交 .env.cloud）
docker compose --env-file .env.cloud -f docker-compose.prod.yml config --quiet
docker compose --env-file .env.cloud -f docker-compose.prod.yml up -d --build --wait
```

日常无损升级请先执行备份，再拉取代码并重建 `web / api / worker`，**严禁对生产环境执行 `down -v`**。完整的容器网络边界、Alembic 迁移守卫、本地 Compose 验收及 GCE + GCS 每日定时备份（含桶级 `Object Creator` + `Object Viewer` 权限、关闭并行分片上传与 `/snap/bin` cron `PATH`）详见 [云端部署与运维说明](deploy/README.md)。

## 产品界面

以下截图展示桌面端核心工作区（使用隔离空账本与默认自选；行情为截图时的公开数据，可能变化或不可用）：

<table>
  <tr>
    <td width="50%"><strong>多市场看板</strong><br><sub>自选、行情与数据来源集中查看</sub></td>
    <td width="50%"><strong>AI 日历</strong><br><sub>研究、对话和手记按日期回看</sub></td>
  </tr>
  <tr>
    <td><a href="docs/screenshots/market-board.png"><img src="docs/screenshots/market-board.png" alt="多市场看板"></a></td>
    <td><a href="docs/screenshots/ai-calendar.png"><img src="docs/screenshots/ai-calendar.png" alt="AI 日历"></a></td>
  </tr>
</table>

**量化分析** · 选择标的、日期、研究深度与分析师，查看量化风险画像、多角色研判、参考入场/止损、推翻条件、数据缺口与历史报告。可选的五日结果反思在后续第 5 个交易日后手动生成。

[![量化分析：研究配置、分析师开关与历史报告](docs/screenshots/quant-analysis.png)](docs/screenshots/quant-analysis.png)

## 从观察到复盘

1. **建立观察清单**：在总览和多市场看板查看标的、实时报价与技术状态。
2. **记录自己的决策**：手动录入交易或上传券商截图（发送前核对、确认后再记账）；维护投资判断与个人政策。
3. **开展研究**：在 AI 日历提问并预览发送范围，或在量化分析页发起多智能体公开数据研判。
4. **回看与调整**：按日期查阅对话与手记，结合到期复盘提醒与五日量化反思持续复盘。

## 下载与运行

### 方式一：本地桌面安装包（Releases）

前往 [Releases](https://github.com/maoqiu77/us-stock-dca-journal/releases) 下载稳定版安装包（如 `v1.3.2`）；`v1.3.2-rc.1` 仅作源码归档，不是一键安装包。请不要把 GitHub 自动生成的 `Source code (zip)` 当作安装包。

| 系统 | v1.3.2 安装包 | 启动方式 |
| --- | --- | --- |
| Windows x64 | `stock-trading-platform-next-v1.3.2-windows-x64.zip` | 双击 `启动股票交易平台.exe` |
| macOS Apple 芯片 | `stock-trading-platform-next-v1.3.2-macos-arm64.zip` | 双击 `启动股票交易平台.command` |
| macOS Intel | `stock-trading-platform-next-v1.3.2-macos-x64.zip` | 双击 `启动股票交易平台.command` |

1. 下载与电脑匹配的压缩包并**完整解压**。
2. 双击启动文件，等待浏览器打开 <http://127.0.0.1:3000/>。
3. 使用期间保持控制台或终端窗口开启；关闭窗口会停止本地服务。

如果 macOS 首次阻止运行，请右键启动文件，选择“打开”，再确认一次。本地发布版仅监听 `127.0.0.1:3000`，不向局域网开放私有交易数据。

### 方式二：源码运行最新 `main` 或自部署云端版

- 本地开发运行见下方 [开发指南](#开发指南)。
- 云端多用户 Docker Compose 部署见 [deploy/README.md](deploy/README.md)。

## 隐私与数据边界

> [!IMPORTANT]
> 本地私有运行数据默认写入 `storage/local/`，云端部署配置写入 `.env.cloud`，两者均已被 Git 忽略。公开示例位于 `storage/templates/`。提交代码、导出备份或分享截图前，请确认不含真实账号信息、交易流水、API Key、Cookie 或数据库文件。

| 数据类型 | 本地模式默认位置 | 云端模式存储方式 | 是否可提交 |
| --- | --- | --- | --- |
| 示例自选股、虚构评测数据 | `storage/templates/` | 同左 | 可以（仅限合成数据） |
| 账户、持仓、交易流水、AI 记录 | `storage/local/app.db` | PostgreSQL（按 `user_id` 隔离） | **不可以** |
| AI / FRED API Key | `storage/local/` | PostgreSQL Fernet 密文（仅返回掩码） | **不可以** |
| 量化报告、运行阶段与反思 | `storage/local/quant-analysis/`、本地 SQLite | PostgreSQL（按 `user_id` 隔离） | **不可以** |
| 持仓截图原图 | 不落盘，处理完释放 | 不持久化原图，转发所选视觉模型后释放 | **不可以** |

AI 建议与量化分析遵循严格区分的数据边界与安全约束：

- **AI 建议 / 日历**：每次发送前展示预览范围，仅在用户确认后将对应持仓、交易与手记上下文发送给用户自选的 AI 渠道。
- **量化分析**：只发送标的代码、公开市场数据、公开财报与公开新闻摘要，不发送账户余额、持仓成本或交易流水。
- **云端安全红线**：自定义 Base URL 强制公网 HTTPS 并做 DNS 解析级 SSRF 校验（禁止内网、回环与云元数据地址，且禁用 302 跳转）；全链路日志自动脱敏 Key 与鉴权头；合成 fixture 仅限显式开发/测试注入。

## AI 连接设置（本地模式与云端 BYOK）

- **本地模式**：在「AI 模型配置」中选择预设服务商（DeepSeek、Kimi、GLM、OpenAI、Claude、通义千问、MiniMax、硅基流动或第三方自定义）并填写 API 密钥即可；高级设置支持切换协议（自动检测 / Chat Completions / Responses / Anthropic Messages）与复杂/简单任务模型，密钥按服务商分本机独立保存。
- **云端模式（多格式 BYOK）**：支持同时配置多个自带 AI 渠道，原生适配 `OpenAI 兼容`、`Anthropic 原生` 与 `Google Gemini 原生` 三种协议方言；支持一键测试连接（含中文诊断）、单渠道并发上限控制与 `429 / 5xx` 指数退避重试，并可按 **AI 日历与对话 / 持仓截图识别 / 量化主分析 / 量化轻量总结** 四个场景独立路由与覆盖模型。

识别持仓截图需要启用支持图片的模型/渠道；文字连通测试不验证图片识别能力。

## 量化分析

量化分析支持美股个股与 ETF，并明确区分“可复算数值事实”与“非确定性多角色研判”：

```mermaid
flowchart LR
    A[公开市场数据 / SEC EDGAR / FRED] --> B[指标与量化风险画像]
    B --> C[多分析师分批并行研判]
    C --> D[多空辩论]
    D --> E[交易方案与风险复核]
    E --> F[结构化结论 / 推翻条件 / 数据缺口]
    F --> G[可选：第 5 个后续交易日后手动反思]
```

- **可复算数值层**：除均线、RSI、MACD、布林带、ATR、VWMA 与相对 SPY 收益外，v6 内核新增纯数值计算的**量化风险画像**（年化波动率、20 日波动率、最大回撤及回本日期、1 日 95% VaR / Expected Shortfall、Sharpe / Sortino / Calmar、相对 SPY Beta / 相关性 / R² 与未复权拆股提示）。
- **数据来源与时点保护**：美股基本面新增免 Key 的 **SEC EDGAR** 时点回退（严格按 `filed <= effective_date` 过滤）；历史日期自动禁用当前基本面快照、当前社交情绪与当前 Polymarket；配置 FRED Key 后宏观序列固定历史 vintage，不回退当前修订值。
- **多角色并发与结构化输出**：按渠道 `max_concurrency` 分批并发执行分析师并在取消时及时止损；最终报告校验绝对价格口径并输出目标价、参考入场、止损参考、推翻条件、数据缺口与研究内核溯源信息。快速模式通常约“分析师数量 + 8”次调用，深度模式约“分析师数量 + 18”次调用。
- **云端后台异步执行**：在云端模式下由 ARQ Worker 持久化执行，前端轮询实时进度，锁屏、切换应用或刷新页面均不中断。

多角色研究流程参考了 [TauricResearch/TradingAgents](https://github.com/TauricResearch/TradingAgents) 的角色分工与研究辩论思路，在 Next.js + FastAPI 架构与本项目隐私边界内独立实现。详见 [第三方说明](THIRD_PARTY_NOTICES.md)。

## 技术架构

```mermaid
flowchart LR
    Client["浏览器 / 手机 PWA"] --> Proxy["Caddy 自动 HTTPS（云端）"]
    Proxy --> Web["Next.js 16 + React 19"]
    Proxy --> API["FastAPI (Python 3.12)"]
    Web -. 本地模式直连 .-> API
    API --> LocalDB[("本地模式: SQLite")]
    API --> CloudDB[("云端模式: PostgreSQL 16")]
    API --> Redis[("云端模式: Redis 缓存与队列")]
    Redis --> Worker["ARQ 异步量化 Worker"]
    Worker --> CloudDB
    API --> Public["公开行情 / SEC EDGAR / FRED / 用户 BYOK AI"]
```

| 目录 / 文件 | 职责 |
| --- | --- |
| `apps/web` | Next.js 16、React 19、shadcn/ui（Base UI）、TanStack Query、Lightweight Charts 与 PWA |
| `apps/api` | FastAPI、双模式数据访问与 Alembic 迁移、多协议 LLM 网关、行情共享缓存、量化内核与 ARQ Worker |
| `deploy` & `docker-compose.prod.yml` | 云端生产编排、Caddy 反向代理配置、GCS 数据库定时备份脚本与运维说明 |
| `storage/templates` | 可公开的合成示例与配置模板 |
| `storage/local` | 被 Git 忽略的本地私有运行数据与虚拟环境 |
| `apps/miniprogram` | 开发中的微信小程序，发布与真机验收状态见其文档 |
| `packages` | 桌面端与小程序共享的领域模型、上下文与行情代码 |
| `stock_rotation_v1` | 独立的股票轮动研究与回测原型，不接入主交易流程 |
| `scripts` | 本地启动器、测试入口、发布打包与公开安全检查 |

## 开发指南

开发环境需要 **Python 3.12+** 和 **Node.js 24**。

```bash
# 1. 安装前端依赖与本地基础 API 环境
npm ci
npm run setup:api

# 2. 分别启动本地 API (8000) 与 Web (3000)
npm run dev:api
npm run dev:web
```

`setup:api` 使用 `python3.12` 创建 `storage/local/base-dev-venv`，网页默认访问 <http://127.0.0.1:3000/>，API 默认监听 <http://127.0.0.1:8000/>。本仓库的 `一键打开股票交易平台.command` 使用单独的 Agent 环境，准备方式见 [Agent 运行环境](docs/implementation/ai-journal-agent/RUNTIME_PY312.md)。

### 测试与提交前检查

```bash
# 本地模式全量检查（436 项本地后端 + 前端单测 + ESLint + Next 构建 + 安全/发布/小程序检查）
npm run check

# 云端多用户模式测试（租户隔离、BYOK 加密与 SSRF、协议适配器、共享缓存、异步量化 Worker）
npm run setup:api:cloud
npm run test:api:cloud
```

> 提示：运行 `npm run check` 前请确认本机 `8000` 端口无常驻 API 监听（账本安全测试会校验端口状态）；完整 Agent 环境可运行 `npm run test:api:agent`。离线 AI 上下文评测见 [评测指南](docs/ai-context-evaluation.md)，备份恢复演练见 [U02 备份恢复说明](优化/U02_备份恢复说明.md)。参与贡献请阅读 [贡献指南](CONTRIBUTING.md)，安全漏洞请按 [安全策略](SECURITY.md) 私密报告。

## 其他项目与研究原型

- **微信小程序**：源码位于 `apps/miniprogram`，包含本地持仓、个人手记和备份恢复；云端 AI 与行情依赖独立配置。尚未完成上线验收，参见 [小程序说明](docs/miniprogram/README.md) 和 [验收记录](docs/implementation/chicang-slim/ACCEPTANCE.md)。
- **股票轮动回测 V1**：[研究说明](stock_rotation_v1/README.md) 包含运行方法、数据口径、成本与偏差。它是独立研究脚本，不会自动下单，也不保证回撤上限。

## 维护与许可

本仓库由 [@maoqiu77](https://github.com/maoqiu77) 创建并主要维护，基于 [Apache License 2.0](LICENSE) 开源。

---

<a id="english"></a>

# Chicang Shouji + Quant Analysis

> A dual-mode (local-first SQLite + self-hostable multi-user cloud & PWA) workspace for US stock and ETF research, portfolio journaling, multi-agent quantitative analysis, and trade review.

[中文](#中文) | [English](#english)

Chicang Shouji combines portfolio valuation, multi-market watchlists, trade logging, broker screenshot OCR, an AI research calendar, and multi-role quantitative analysis in one workspace. The repository defaults to zero-login local SQLite mode (`APP_MODE=local`) and also supports full multi-user cloud deployment (`APP_MODE=cloud`) via Docker Compose. It never places trades, and neither quantitative output nor AI responses constitute investment advice.

## Highlights

- **Single-repo dual mode (`APP_MODE=local` | `cloud`):** stays 100% local-first with SQLite by default, or deploys to cloud with Firebase Auth, PostgreSQL 16 tenant isolation (`user_id`), Redis shared market cache, ARQ background workers, and Caddy automatic HTTPS.
- **Desktop, mobile & PWA:** responsive desktop sidebar and mobile 5-tab navigation + drawer, safe-area layout, standalone PWA manifest, touch-safe Lightweight Charts scrolling, and `>=44px` mobile touch targets.
- **Secure multi-format BYOK:** cloud mode supports OpenAI-compatible, native Anthropic, and native Google Gemini providers with Fernet encryption at rest, masked-only API responses, DNS-level SSRF protection, log redaction, and per-scenario routing (`chat`, `vision`, `quant`, `quant_fast`).
- **Quantitative Analysis v6 kernel:** computes reproducible risk metrics (annualized/20d volatility, max drawdown & recovery date, 1-day 95% VaR / Expected Shortfall, Sharpe / Sortino / Calmar, SPY Beta / correlation / R²), keyless point-in-time SEC EDGAR fundamentals fallback, bounded parallel analyst execution, invalidation triggers, data-gap caveats, and optional 5-trading-day reflections.
- **Resilient market data:** production market paths return real observations, timestamped real caches, or an explicit unavailable state—never silent synthetic fallbacks.

## Product interface

See the [screenshots above](#产品界面) for the desktop interface (captured with an isolated empty ledger and default watchlists; quotes are point-in-time public data).

> [!WARNING]
> This project is for research and journaling only. It never places trades, and its quantitative or AI-generated output is not investment advice.

## Local Packages & Cloud Self-Hosting

- **Local desktop releases:** download ready-to-run Windows or macOS archives from [GitHub Releases](https://github.com/maoqiu77/us-stock-dca-journal/releases) (`启动股票交易平台.exe` / `启动股票交易平台.command`, served locally on <http://127.0.0.1:3000/>). Do not use GitHub's automatic `Source code (zip)` as an installer.
- **Cloud multi-user Docker Compose:** copy `.env.cloud.example` to `.env.cloud`, configure your domain, PostgreSQL password, Fernet master key, and Firebase Auth credentials, and run `docker compose --env-file .env.cloud -f docker-compose.prod.yml up -d --build --wait`. See [deploy/README.md](deploy/README.md) for production networking, ordered Alembic migrations, and daily GCS backups (`deploy/backup_db.sh`).

## Privacy & Security Model

Public synthetic examples live in `storage/templates/` and are never used as an automatic production fallback. Local runtime data lives in the gitignored `storage/local/` directory; cloud secrets live in the gitignored `.env.cloud` file.

In cloud mode, all private tables are isolated by `user_id`, user API keys are encrypted with Fernet and redacted from logs, custom endpoints enforce public HTTPS + SSRF checks without following redirects, and broker screenshots are processed without persisting original images. Quant Analysis sends public market/fundamental/news data only and never sends balances, positions, or trade history.

## Development & Verification

Python 3.12+ and Node.js 24 are required.

```bash
npm ci
npm run setup:api
npm run dev:api
npm run dev:web
```

Run checks before opening a pull request:

```bash
# Local full suite (API, web, lint, production build, safety, release readiness, mini program)
npm run check

# Cloud multi-user suite (tenant isolation, BYOK security & adapters, shared cache, async quant)
npm run setup:api:cloud
npm run test:api:cloud
```

See [runtime setup](docs/implementation/ai-journal-agent/RUNTIME_PY312.md) for the optional journal Agent environment, [deploy/README.md](deploy/README.md) for Docker Compose operations, and [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md), and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for contribution, security, and attribution details.

Licensed under the [Apache License 2.0](LICENSE).
