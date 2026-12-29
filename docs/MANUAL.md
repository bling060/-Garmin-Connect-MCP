# Garmin Connect MCP 使用说明与技术说明书（v0.2）

> **定位**：可自行部署、严格只读的 Garmin Connect [MCP（Model Context Protocol）](https://modelcontextprotocol.io/) 服务。将佳明健康与运动数据整理为紧凑结构提供给 AI 助手，用于每日训练准备度评估、睡眠与恢复分析、周期训练负荷复盘。
>
> **免责声明**：本项目为独立开源工具，与 Garmin 无隶属关系；所有生理评分与训练建议仅作一般健身参考，不替代专业医疗诊断。

---

## 一、核心特性与系统架构

### 1.1 核心能力

- **严格只读设计**：不提供任何创建、上传、修改或删除佳明数据的接口；仅对 Token 交换端点发起一次 `POST` 请求以换取短期访问令牌。
- **双区灵活接入**：
  - 官方 **Garmin Connect Personal API**：原生支持国际区（`personal.connectapi.garmin.com`）与中国区（`personal.connectapi.garmin.cn`），且支持通过 `GARMIN_PERSONAL_API_KEY` + `GARMIN_CN_PERSONAL_API_KEY` **同时挂载双官方账号**。
  - 中国区回退适配器：未申请官方 Key 时，可选装 `garminconnect>=0.3`（`is_cn=True`）接入 `connect.garmin.cn`。
- **单日粒度缓存 + 防延迟同步滑动窗口**：
  - 按单日拆分落盘至本地 SQLite（WAL 模式 + 并发锁），不同日期范围查询自动合并缺失子区间并复用已有缓存。
  - 今日数据默认短 TTL（600s），近 3 天滑动窗口默认中等 TTL（1800s），避免手表次日延迟同步导致残缺数据被永久锁死；空响应永不永久缓存。
- **全链路并发与 404 容错降级**：使用 `asyncio.gather` 并行拉取各子接口；HRV、睡眠、压力、电量等可选子接口遇到 HTTP 404 时降级为空并在 `warnings` 中提示，不中断主查询。
- **个人基线训练准备度（Readiness）**：基于 14 天个人基线与生理绝对底线（含慢性缺觉、Garmin 睡眠需求缺口、夜间睡眠压力与近 48h 有氧/力量负荷）输出绿/黄/红灯评分。
- **多形态传输**：默认本地 `stdio`（零端口暴露）；可选 `streamable-http` 远程模式（Bearer Token 鉴权、`/healthz` 健康检查与每 IP 滑动限流）。

### 1.2 系统分层架构

```mermaid
flowchart TD
    Client["AI 客户端 (Antigravity / Cursor / Claude / Gemini Web / Grok)"]
    Transport["传输层 (stdio 本地管道 / Streamable HTTP + Bearer + 限流)"]
    Tools["MCP 工具与提示词层 (6 只读工具 + 3 内置 Prompts + Skill)"]
    Service["GarminService 编排层 (并发拉取 / 最小缺口合并 / 404 降级)"]
    Norm["归一化与算法层 (动态时区 / 高价值字段提取 / Readiness / 负荷拆解)"]
    Cache["SQLite 单日缓存 (WAL 模式 / 3 天滑动 TTL / 过期自动清理)"]
    P1["GlobalPersonalApiProvider (官方 .com / .cn + Token 异步锁)"]
    P2["ChinaGarminProvider (garminconnect 回退 + 并发限流 + 429 退避)"]

    Client --> Transport
    Transport --> Tools
    Tools --> Service
    Service --> Norm
    Service --> Cache
    Service --> P1
    Service --> P2
```

---

## 二、快速安装与配置（使用说明）

### 2.1 运行环境

- **Python 3.12+**
- 推荐使用 **[uv](https://docs.astral.sh/uv/)**（也支持标准 `venv` + `pip`）

### 2.2 安装依赖

在仓库根目录 `<REPO_PATH>` 下执行：

```powershell
# 使用 uv（推荐）
uv venv
uv pip install -e ".[dev]"

# 可选扩展：
uv pip install -e ".[dev,china]"      # 中国区 garminconnect 回退适配器
uv pip install -e ".[dev,fit]"        # 内存 FIT 摘要解析（fitparse）
uv pip install -e ".[dev,china,fit]"  # 全部可选功能
```

不使用 `uv` 时：

```powershell
# Windows
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

# macOS / Linux
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
```

### 2.3 配置 `.env`

复制模板文件（切勿将真实 `.env` 提交到版本库）：

```powershell
# Windows PowerShell
Copy-Item .env.example .env

# macOS / Linux
cp .env.example .env
```

根据你的账号形态选择对应配置模板：

#### 场景 A：仅国际区官方 Personal API（`connect.garmin.com`）

```dotenv
GARMIN_PERSONAL_API_KEY=<YOUR_COM_PERSONAL_API_KEY>
GARMIN_PERSONAL_API_REGION=com
GARMIN_DEFAULT_ACCOUNT=global
```

#### 场景 B：仅中国区官方 Personal API（`connect.garmin.cn`）

```dotenv
GARMIN_PERSONAL_API_KEY=<YOUR_CN_PERSONAL_API_KEY>
GARMIN_PERSONAL_API_REGION=cn
GARMIN_DEFAULT_ACCOUNT=global
```

#### 场景 C：同时使用国际区（`.com`）与中国区（`.cn`）双官方 Key

```dotenv
GARMIN_PERSONAL_API_KEY=<YOUR_COM_PERSONAL_API_KEY>
GARMIN_PERSONAL_API_REGION=com
GARMIN_CN_PERSONAL_API_KEY=<YOUR_CN_PERSONAL_API_KEY>
GARMIN_DEFAULT_ACCOUNT=global
```

> 此时 `account="global"` 访问 `.com`，`account="cn"` 直接走中国区官方 Personal API（`personal.connectapi.garmin.cn`），无需安装 `garminconnect`。

#### 场景 D：中国区账号回退（无官方 Key，使用 `garminconnect`）

先安装 `.[china]` 扩展，再配置：

```dotenv
GARMIN_CN_EMAIL=<YOUR_CN_EMAIL>
GARMIN_CN_PASSWORD=<YOUR_CN_PASSWORD>
GARMIN_CN_TOKEN_PATH=./garmin_cn_tokens.json
GARMIN_DEFAULT_ACCOUNT=cn
```

> [!TIP]
> `.env` 解析器支持引号包裹与行内 `#` 注释；若密码中包含 `#` 或 `=`，请使用双引号包裹（例如 `GARMIN_CN_PASSWORD="abc#123=def"`）。所有相对路径默认锚定到 `.env` 所在目录（找不到时回退到项目根目录），不会因启动目录不同而静默失效。

### 2.4 全量环境变量速查表

| 环境变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `GARMIN_PERSONAL_API_KEY` | 空 | `global` 账号的官方 Personal API Key。 |
| `GARMIN_PERSONAL_API_REGION` | `com` | `global` 账号路由区域：`com` 或 `cn`。 |
| `GARMIN_PERSONAL_API_BASE_URL` | 按 region 推导 | 显式覆盖 Personal API 基地址（优先级高于 `REGION`）。 |
| `GARMIN_CN_PERSONAL_API_KEY` | 空 | `cn` 账号专用中国区官方 Personal API Key（设置后优先于 `garminconnect`）。 |
| `GARMIN_CN_EMAIL` / `GARMIN_CN_PASSWORD` | 空 | 中国区回退适配器登录凭据。 |
| `GARMIN_CN_TOKEN_PATH` | `./garmin_cn_tokens.json` | 中国区回退适配器本地 Token 持久化路径。 |
| `GARMIN_DEFAULT_ACCOUNT` | `global` | 默认路由账号（`global` 或 `cn`）；未显式传参且 `global` 未配置时，若 `cn` 可用则自动回退。 |
| `GARMIN_TIMEZONE` | `Asia/Hong_Kong` | IANA 时区名，统一作用于“今日”日期判定与全部输出时间戳。 |
| `GARMIN_CACHE_DB` | `./garmin_cache.db` | 本地 SQLite 缓存数据库路径。 |
| `GARMIN_CACHE_TTL_SECONDS` | `600` | 今日数据及空响应的缓存有效期（秒）。 |
| `GARMIN_CACHE_RECENT_DAYS` | `3` | 防手表延迟同步的近 N 天滑动窗口（含今日）。 |
| `GARMIN_CACHE_RECENT_TTL_SECONDS` | `1800` | 近 N 天内历史日期（如昨、前日）的缓存有效期（秒）。 |
| `GARMIN_PROFILE_PATH` | `./profile.json` | 本地训练目标配置文件路径（非敏感）。 |
| `MCP_TRANSPORT` | `stdio` | 传输模式：`stdio` 或 `streamable-http`。 |
| `MCP_HTTP_BEARER_TOKEN` | 空 | `streamable-http` 模式必填的高强度 Bearer Token。 |
| `MCP_HTTP_HOST` / `MCP_HTTP_PORT` | `127.0.0.1` / `8765` | HTTP 监听地址与端口（建议始终保持 `127.0.0.1`）。 |

### 2.5 配置本地训练目标（可选 `profile.json`）

```powershell
Copy-Item profile.example.json profile.json
```

```json
{
  "goal": "bulking",
  "weekly_sessions_target": 4,
  "notes": "侧重肌肥大与恢复，可在 bulking / cutting / strength 之间切换"
}
```

- 仅读取 `goal`、`weekly_sessions_target`、`notes` 三个非敏感字段，其余键会被静默忽略。
- 每次调用 `get_health_overview` 或 Prompt 时实时读取，修改后**无需重启服务**。
- 可在对话中临时指定目标（如“按减脂模式看今天能练多狠”），单次优先生效且不修改文件。

---

## 三、多 AI 客户端接入指南

### 3.1 Google Antigravity（推荐）

**方式一：一键安装脚本（含内置健康教练 Skill）**

```powershell
# 先预览变更，不修改磁盘
uv run python scripts/install_connectors.py --client antigravity --repo "<REPO_PATH>" --with-skill --dry-run

# 确认无误后安装（自动备份原文件为 .bak）
uv run python scripts/install_connectors.py --client antigravity --repo "<REPO_PATH>" --with-skill
```

**方式二：手动配置**

编辑 `%USERPROFILE%\.gemini\config\mcp_config.json`（macOS/Linux：`~/.gemini/config/mcp_config.json`），在 `mcpServers` 中合并：

```json
{
  "mcpServers": {
    "garmin-connect": {
      "command": "uv",
      "args": ["run", "--directory", "<REPO_PATH>", "garmin-mcp"]
    }
  }
}
```

> [!NOTE]
> Windows JSON 配置中请使用正斜杠（如 `C:/path/to/garmin-connect-mcp`）。请勿将任何 API Key 或密码写入客户端配置 JSON。

### 3.2 Cursor / Claude Desktop / Grok（本地 stdio）

使用与上文相同的 `mcpServers` JSON 片段：
- **Cursor**：`~/.cursor/mcp.json` 或项目 `.cursor/mcp.json`
- **Claude Desktop**：开发者设置中的 `claude_desktop_config.json`
- **Gemini Web**：使用 `integrations/gemini-web/mcp-superassistant.template.json` 配合 `MCP-SuperAssistant-G` 本地代理

### 3.3 远程 HTTPS 部署（Streamable HTTP）

适用于远程客户端（Grok Bot、Gemini Web Custom Apps 等）：

1. 生成高强度随机 Token：
   ```powershell
   uv run python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```
2. 在 `.env` 中启用 HTTP 模式：
   ```dotenv
   MCP_TRANSPORT=streamable-http
   MCP_HTTP_HOST=127.0.0.1
   MCP_HTTP_PORT=8765
   MCP_HTTP_BEARER_TOKEN=<LONG_RANDOM_TOKEN>
   ```
3. 启动服务：`uv run garmin-mcp`
4. 通过 **Cloudflare Tunnel**、**Caddy** 或 **Nginx** 提供 HTTPS 反代（Nginx 需配置 `proxy_buffering off;` 与 `proxy_http_version 1.1;`）。
5. 端点与安全机制：
   - **MCP 端点**：`POST https://<YOUR_PUBLIC_HOST>/mcp`，请求头携带 `Authorization: Bearer <LONG_RANDOM_TOKEN>`（缺失或错误返回 `401`）。
   - **存活探针**：`GET /healthz` 返回 `200 {"status":"ok","version":"0.2.0"}`。
   - **基础限流**：内置按客户端 IP 的滑动窗口限流（默认 120 次/分钟），超限返回 `429 {"error":"rate_limited"}`。

### 3.4 接入后验证

重启/重连客户端后，在对话中让 AI 调用 `list_accounts(probe=True)`，确认：
- `server_version` 为 `0.2.0`；
- 目标账号 `configured: true` 且 `auth: "ok"`；
- `cache: "ok"`。

---

## 四、MCP 工具与提示词接口说明书

所有 6 个工具均声明了 MCP 只读注解（`readOnlyHint=True`, `destructiveHint=False`, `idempotentHint=True`, `openWorldHint=True`）。日期统一采用 `YYYY-MM-DD`。

### 4.1 `get_health_overview`

获取多日健康概览、平均值、14 天基线训练准备度 `readiness` 及本地 `profile`。

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `days` | `int` | `7` | 回溯天数（1–90）；传入 `start_date`+`end_date` 时自动按起止日期计算。 |
| `account` | `str \| null` | `null` | `global` / `cn`（支持别名 `intl`、`china`、`garmin.com`、`garmin.cn`）。 |
| `start_date` | `str \| null` | `null` | 可选自定义起始日（`YYYY-MM-DD`）。 |
| `end_date` | `str \| null` | `null` | 可选自定义结束日（`YYYY-MM-DD`）。 |
| `refresh` | `bool` | `false` | 设为 `true` 跳过缓存强制刷新请求窗口。 |

**核心返回字段**：
- `averages`：`steps`、`resting_hr`、`hrv_ms`、`sleep_min`、`avg_stress`
- `readiness`：`date`、`level`（`green`/`yellow`/`red`）、`score`（0–100）、`recommended_intensity`（`push`/`moderate`/`recover`）、`baseline_days`、`baseline_deltas`、`signals`
- `profile`（可选）：`goal`、`weekly_sessions_target`、`notes`
- `warnings`（仅异常降级时出现）：如 HRV 接口 404 的局部降级提示
- `daily`：已自动过滤无指标空壳日期的逐日列表，含 `daily` 与 `sleep` 摘要

### 4.2 `get_daily_detail`

单日全维度拆解（6 路并发拉取每日汇总、睡眠、HRV、压力、电量、心率）。

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `date` | `str` | **必填** | 目标日期（`YYYY-MM-DD`）。 |
| `account` | `str \| null` | `null` | 账号名。 |
| `include_raw` | `bool` | `false` | 是否附加精简后的原始响应（日常无需开启）。 |
| `refresh` | `bool` | `false` | 是否绕过缓存强制回源。 |

**`daily` 与 `sleep` 结构化字段字典**：
- **`daily`**：`steps`, `steps_goal`, `floors_ascended`, `distance_km`, `resting_hr`, `hr_min`, `hr_max`, `avg_stress`, `max_stress`, `stress_rest_pct`, `stress_high_pct`, `body_battery_high`, `body_battery_low`, `body_battery_latest`, `body_battery_charged`, `body_battery_drained`, `active_kcal`, `total_kcal`, `moderate_intensity_min`, `vigorous_intensity_min`, `respiration_avg`, `spo2_avg`, `hrv_ms`, `hrv_status`
- **`sleep`**：`duration_min`, `deep_min`, `light_min`, `rem_min`, `awake_min`, `deep_pct`, `rem_pct`, `awake_count`, `score`, `avg_hr`, `avg_stress`, `avg_respiration`, `sleep_need_min`, `next_sleep_need_min`, `start_time`, `end_time`

### 4.3 `list_workouts`

获取指定时间区间内的运动记录列表，支持自动翻页。

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `days` | `int` | `14` | 回溯天数（1–180）。 |
| `activity_type` | `str \| null` | `null` | 运动类型过滤（如 `running`、`strength_training`、`cycling`）。 |
| `account` | `str \| null` | `null` | 账号名。 |
| `start_date` / `end_date` | `str \| null` | `null` | 可选自定义历史起止日期。 |
| `limit` | `int` | `50` | 返回条数上限（1–200），超过 50 自动向官方 API 分页拉取。 |
| `refresh` | `bool` | `false` | 强制刷新缓存。 |

**说明**：若上游可能仍有更多未拉完记录，返回结果会包含 `"truncated": true`，可适当缩小区间或提高 `limit`。

### 4.4 `get_workout_detail`

单次运动详情、分段（`splits`）与可选的内存 FIT 会话摘要。

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `activity_id` | `str` | **必填** | 活动 ID（来自 `list_workouts`）。 |
| `account` | `str \| null` | `null` | 账号名。 |
| `include_splits` | `bool` | `true` | 是否拉取计圈/动作分段（超过 24 项保留前 24 项并标注 `*_truncated_from`）。 |
| `include_fit` | `bool` | `false` | 仅官方 Personal API 支持：在内存中解压 FIT 并补齐缺失字段，不落盘。 |
| `refresh` | `bool` | `false` | 强制刷新缓存。 |

### 4.5 `compare_periods`

并发对比两个时间段（Period A vs Period B）的恢复指标、运动容量与训练负荷变化。

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `start_a`, `end_a` | `str` | **必填** | 基线周期 A 起止日期。 |
| `start_b`, `end_b` | `str` | **必填** | 对比周期 B 起止日期。 |
| `account` | `str \| null` | `null` | 账号名。 |
| `refresh` | `bool` | `false` | 强制刷新缓存。 |

**返回**：`metrics`（含 `period_a`、`period_b`、`delta`、`delta_pct`）与 `training`（含 `distance_km`、`duration_min`、`session_count`、`training_load`，存在力量训练时额外拆分 `strength_session_count`、`strength_duration_min`、`cardio_duration_min`）。

### 4.6 `list_accounts`

查看账号配置、服务版本与本地缓存健康状态（不暴露任何凭证）。

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `probe` | `bool` | `false` | 设为 `true` 时实时发起轻探针校验 API Key / Token 是否有效。 |

### 4.7 内置 MCP Prompts 与健康教练 Skill

- **MCP Prompts**：`daily_readiness`（今日准备度）、`weekly_training_review`（周训练负荷复盘）、`recovery_check`（深度恢复排查）。
- **内置 Skill**（`skills/garmin-health-coach/SKILL.md`）：安装到 Antigravity 后，可直接通过自然语言触发：
  - “检查我的健康状态”
  - “今天能练多狠？（增肌/减脂/传统力量）”
  - “复盘本周训练”
  - “我最近恢复情况怎么样？”

---

## 五、核心技术机制说明书

### 5.1 单日粒度缓存与滑动 TTL 策略

| 数据类别 | 缓存有效期 | 设计意图 |
| :--- | :--- | :--- |
| **今日数据**（`date >= today`） | `GARMIN_CACHE_TTL_SECONDS`（默认 600s） | 保证当日步数、电量与压力保持准实时更新。 |
| **近 N 天历史**（默认昨日、前日） | `GARMIN_CACHE_RECENT_TTL_SECONDS`（默认 1800s） | 防止手表次日延迟同步导致残缺数据被永久锁死。 |
| **空响应 / 空信封**（如 `[]`、`{"data":[]}`） | 同今日短 TTL（永不永久缓存） | 避免设备尚未同步或接口暂时为空时固化空结果。 |
| **超过 N 天前的非空历史数据** | 永久（`expires_at = NULL`） | 大幅降低 Garmin 上游调用频次，支持跨窗口（如先查 14 天再查 7 天）零回源复用。 |

- **并发与维护**：SQLite 启用 `WAL` 与 `busy_timeout=5000`，以 `RLock` 保护读写；每累计 50 次写入自动清理过期条目。

### 5.2 准备度（Readiness）评分模型说明

基准分 **80 分**，最终截断至 **0–100 分**（`≥75` 绿灯 `push`、`50–74` 黄灯 `moderate`、`<50` 红灯 `recover`）：

| 维度 | 加/扣分规则 | 防偏差机制 |
| :--- | :--- | :--- |
| **静息心率** | 较 14d 基线 `+5/+3/+1.5 bpm` 扣 `22/10/4`；`-2 bpm` 加 `6` | 无基线时若绝对值 `≥85 bpm` 扣 `12` 兜底 |
| **HRV（可选）** | 较基线降 `15%/8%` 扣 `20/10`；升 `8%` 加 `8` | 缺失或设备不支持时静默跳过不扣分 |
| **睡眠与睡眠债** | `<6h` 扣 `18`；低于基线 `60/30 min` 扣 `10/4`；`≥7.5h` 加 `8` | **连续 ≥3 晚 `<7h`** 额外扣 `8`；低于 Garmin `sleep_need_min` `≥90 min` 额外扣 `8`，杜绝低基线洗白 |
| **Body Battery** | 峰值 `<45` 或降 `20` 扣 `18`；`<65` 或降 `10` 扣 `8`；`≥85` 加 `8` | 优先取清晨/日内峰值，缺失时回退最新值 |
| **日间/夜间压力** | 日均 `≥55` 或 `+15` 扣 `15`；`≥42` 或 `+8` 扣 `6`；`≤25` 加 `5` | 若夜间睡眠压力 `≥25` 扣 `6`，且 `≥22` 时禁止早间低压力加分，消除早晚漂移 |
| **近 48h 训练负荷** | 有氧/总时长 `≥150m`、次数 `≥3` 或 `TE≥4.0` 扣 `7` | 单独识别力量/抗阻训练（`≥120m` 或 2 次且 `≥100m`）扣 `6`，弥补力量训练低 TE 盲区 |

### 5.3 训练负荷（Training Load）口径

- **心率负荷**：对具备时长、平均心率与静息心率的训练累加 `duration_min × (avg_hr / resting_hr)`（优先取当日静息心率，缺失时用周期均值）。
- **力量/有氧拆分**：当周期内存在 `strength`/`weight`/`resistance`/`crossfit`/`hiit`/`bootcamp` 类型训练时，额外输出 `strength_session_count`、`strength_duration_min` 与 `cardio_duration_min`，避免仅看心率负荷低估抗阻训练量。

---

## 六、故障排查与安全隐私规范

### 6.1 常见错误码速查

| 错误码 `code` | 常见原因 | 处理方式 |
| :--- | :--- | :--- |
| `not_configured` | 未填写 API Key 或中国区账号凭据 | 检查 `.env` 配置并重启 MCP 服务。 |
| `auth_failed` | Personal API Key 填错、过期或区域选错（如 `.cn` Key 连了 `.com`） | 核对 `GARMIN_PERSONAL_API_REGION=cn` 或重新生成 Key。 |
| `auth_expired` / `mfa_required` | 中国区回退适配器登录过期或触发二次验证 | 删除旧 token 文件重新完成一次交互登录，或改用官方 Personal API Key。 |
| `rate_limited` | 触发 Garmin 上游 HTTP 429 限流 | 稍候几分钟重试；减少开启 `refresh=true` 的频率。 |
| `missing_dependency` | 未安装可选扩展 `garminconnect` 或 `fitparse` | 执行 `uv pip install -e ".[china]"` 或 `".[fit]"`。 |
| `internal_error` | 未预期运行异常 | 查看 MCP 客户端的 `stderr` 日志获取脱敏堆栈信息。 |

### 6.2 升级后不生效排查

若更新代码后工具返回缺少新字段（如 `readiness` 或 `server_version`），通常是因为 AI 客户端仍保持着旧版常驻 `stdio` 进程：
1. 重启客户端或重载 MCP 服务列表；
2. 调用 `list_accounts()` 确认返回 `"server_version": "0.2.0"`。

### 6.3 安全与开源使用规范

- **严禁提交私密文件**：确保 `.env`、`profile.json`、`*.db`、`*.db-wal`、`*.db-shm`、`*tokens*.json`、`*.fit`、`*.bak` 始终处于 `.gitignore` 覆盖下且不随源码打包分发。
- **审慎开启 `include_raw=true`**：原始 Garmin 响应中可能包含账号数字 ID（`userProfilePk`）、设备 ID（`deviceId`）与记录 UUID，日常分析建议保持默认 `include_raw=false`。
- **本地缓存清理**：`garmin_cache.db` 以明文 SQLite 存储历史健康数据；如需清理，先停止 MCP 服务再删除 `garmin_cache.db`（含 `-wal`/`-shm` 伴生文件）。
