# garmin-connect-mcp

[English](README.md) · 中文

**garmin-connect-mcp** 是一个可自行部署、严格只读的 Garmin Connect [MCP（模型上下文协议）](https://modelcontextprotocol.io/) 服务。它把你的佳明健康和运动数据整理成简洁的汇总，方便 AI 助手分析训练与恢复情况，并内置了用于日常分析的健康教练 Skill。

默认使用 **Garmin Connect 官方 Personal API**，同时支持 **国际区（`connect.garmin.com`）** 和 **中国区（`connect.garmin.cn`）**。只需配置 Personal API Key，无需提供佳明账号密码。如果中国区账号暂时没有 Personal API Key，也可以选用基于 `garminconnect>=0.3` 的备用接入方式。

本服务不会创建、上传或修改佳明的活动、训练计划或账号数据。向佳明发送的 POST 请求仅用于将 Personal API Key 换成短期访问令牌。

本项目为独立项目，与 Garmin 无隶属关系，也未获得 Garmin 官方认可。

## 目录

- [功能介绍](#功能介绍)
- [MCP 工具](#mcp-工具)
- [快速开始](#快速开始)
- [接入 AI 客户端](#接入-ai-客户端)
- [训练目标](#训练目标)
- [自定义 Skill 和提示词](#自定义-skill-和提示词)
- [安全与隐私](#安全与隐私)
- [开发](#开发)
- [开源协议](#开源协议)

## 功能介绍

- **官方双区接入**：同一套 Personal API 同时支持 `https://personal.connectapi.garmin.com` 和 `https://personal.connectapi.garmin.cn`。访问令牌保存在内存中，会在过期前 60 秒刷新，并在收到 HTTP 401 时重新获取令牌后重试一次。
- **六个按使用场景划分的精简 MCP 工具**：分别提供健康概览、单日详情、训练列表、训练详情、时间段对比和账号状态，无需为每个 API 端点单独提供工具。
- **本地 SQLite 缓存**：包含今天的数据默认缓存 600 秒，可通过 `GARMIN_CACHE_TTL_SECONDS` 调整；过去日期的数据会永久缓存，从而减少对佳明的重复请求。
- **可选的内存 FIT 解析**：安装 `fit` 扩展后，`get_workout_detail(..., include_fit=True)` 会将活动 ZIP 下载到内存，提取运动类型、时长、距离、平均心率、最大心率和训练效果。ZIP 和 FIT 文件都不会写入磁盘，缓存中只保存精简汇总。默认 `include_fit=False`，不会下载 FIT 文件。未安装该扩展时，仍会返回正常的训练数据，`fit` 字段显示 `missing_dependency`。
- **训练负荷指标**：`compare_periods` 可对比两个时间段的 `distance_km`、`duration_min`、`session_count` 和 `training_load`。本项目的训练负荷是对各次具备所需数据的训练计算 `duration_min * (avg_hr / resting_hr)` 后求和，是一种简单透明的估算，与佳明自己的训练负荷指标不同。
- **个人训练准备度评分**：`readiness` 将最近一天的可用数据与你自己近 14 天的个人基线进行比较，参考静息心率、HRV（如有）、睡眠时长、身体电量和压力，返回 0–100 分、与基线的差值、关键信号和建议训练强度。

  | 等级 | 分数 | 建议 |
  | --- | --- | --- |
  | 🟢 绿灯 | 75–100 | `push`：按计划训练，或适度提升强度 |
  | 🟡 黄灯 | 50–74 | `moderate`：降低强度或训练容量 |
  | 🔴 红灯 | 0–49 | `recover`：优先恢复 |

- **内置健康教练 Skill**：[`garmin-health-coach`](skills/garmin-health-coach/SKILL.md) 会根据增肌、减脂或传统力量训练目标，用中文或英文生成结构化报告。
- **三个原生 MCP 提示词（Prompts）**：可在支持 MCP Prompts 的客户端中使用。

  | 提示词 | 用途 |
  | --- | --- |
  | `daily_readiness(account=None)` | 评估今天的训练准备度，建议训练强度、容量和 RPE。 |
  | `weekly_training_review(account=None)` | 复盘近 7 天的训练量、训练负荷和恢复情况，并与前 7 天对比。 |
  | `recovery_check(days=7, account=None)` | 分析睡眠、压力、身体电量、静息心率和 HRV，给出恢复建议。 |

## MCP 工具

| 工具 | 说明 |
| --- | --- |
| `get_health_overview(days=7, account=None)` | 获取多日睡眠、静息心率、HRV、压力、身体电量和步数汇总，以及 `readiness`；如已配置本地目标，还会返回 `profile`。 |
| `get_daily_detail(date, account=None, include_raw=False)` | 获取某一天的详细数据。设置 `include_raw=True` 会额外返回经过脱敏的原始数据。 |
| `list_workouts(days=14, activity_type=None, account=None)` | 获取训练列表，包括时间、类型、时长、距离、配速、平均心率和卡路里，可按运动类型筛选。 |
| `get_workout_detail(activity_id, account=None, include_splits=True, include_fit=False)` | 获取单次训练详情，可附带分段数据和 FIT 汇总。 |
| `compare_periods(start_a, end_a, start_b, end_b, account=None)` | 对比两个日期范围内的健康、恢复和训练情况。 |
| `list_accounts()` | 查看已配置的账号和缓存状态，不暴露凭证。 |

日期格式为 `YYYY-MM-DD`。`account` 可设为 `global`（官方 Personal API，两个地区都适用）或 `cn`（可选的 `garminconnect` 中国区备用接入）。省略时使用默认账号。

## 快速开始

需要 **Python 3.12 或更高版本**以及 [uv](https://docs.astral.sh/uv/)。克隆或下载本仓库后，在仓库根目录打开终端。

### 1. 安装

```powershell
uv venv
uv pip install -e ".[dev]"
```

可选扩展可单独安装，也可一起安装：

```powershell
# 可选：中国区备用接入（garminconnect）
uv pip install -e ".[dev,china]"

# 可选：内存 FIT 解析（fitparse）
uv pip install -e ".[dev,fit]"

# 安装全部功能
uv pip install -e ".[dev,china,fit]"
```

如果不使用 uv，请参阅[使用 pip 安装](#使用-pip-安装)。

### 2. 配置佳明访问

复制示例配置：

```powershell
# Windows PowerShell
Copy-Item .env.example .env
```

```bash
# macOS / Linux
cp .env.example .env
```

在对应地区的 Garmin Connect 网页版设置中创建 **Personal API Key**，然后填入 `.env`。

**国际区账号**

```dotenv
GARMIN_PERSONAL_API_KEY=<YOUR_PERSONAL_API_KEY>
GARMIN_PERSONAL_API_BASE_URL=https://personal.connectapi.garmin.com
GARMIN_DEFAULT_ACCOUNT=global
```

**中国区账号（推荐使用官方 Personal API）**

```dotenv
GARMIN_PERSONAL_API_KEY=<YOUR_CHINA_PERSONAL_API_KEY>
GARMIN_PERSONAL_API_BASE_URL=https://personal.connectapi.garmin.cn
GARMIN_DEFAULT_ACCOUNT=global
```

> **关于账号名称：** `global` 代表官方 Personal API，**两个地区都使用这个名称**。使用中国区 Personal API Key 时，请保持 `GARMIN_DEFAULT_ACCOUNT=global`。`cn` 账号专用于另一个 `garminconnect` 备用接入方式。你也可以用 `GARMIN_PERSONAL_API_REGION=cn` 代替基础地址；如果明确设置了 `GARMIN_PERSONAL_API_BASE_URL`，则以它为准。

**可选：中国区备用接入**

安装 `china` 扩展后，进行如下配置：

```dotenv
GARMIN_CN_EMAIL=<YOUR_GARMIN_CN_EMAIL>
GARMIN_CN_PASSWORD=<YOUR_GARMIN_CN_PASSWORD>
GARMIN_DEFAULT_ACCOUNT=cn
```

该适配器通过第三方 `garminconnect>=0.3` 库，以 `is_cn=True` 登录 `connect.garmin.cn`，并将令牌保存在本地。如果没有配置 Personal API Key、默认账号保持不变，并且已配置备用凭据或存在已保存的令牌，服务也会自动使用这一备用方式。

### 配置项说明

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `GARMIN_PERSONAL_API_KEY` | 空 | 官方 Personal API Key。 |
| `GARMIN_PERSONAL_API_REGION` | `com` | `com` 或 `cn`。 |
| `GARMIN_PERSONAL_API_BASE_URL` | 根据地区生成 | 明确指定 Personal API 基础地址，优先于地区设置。 |
| `GARMIN_CN_EMAIL`、`GARMIN_CN_PASSWORD` | 空 | 仅用于可选的中国区备用接入。 |
| `GARMIN_CN_TOKEN_PATH` | `./garmin_cn_tokens.json` | 中国区备用接入的令牌文件。 |
| `GARMIN_DEFAULT_ACCOUNT` | `global` | `global` 使用官方 Personal API，`cn` 使用中国区备用接入。 |
| `GARMIN_TIMEZONE` | `Asia/Hong_Kong` | 用于确定当前日期的时区。 |
| `GARMIN_CACHE_DB` | `./garmin_cache.db` | 本地 SQLite 缓存文件。 |
| `GARMIN_CACHE_TTL_SECONDS` | `600` | 包含今天的数据的缓存有效期。 |
| `GARMIN_PROFILE_PATH` | `./profile.json` | 可选的本地训练目标配置文件。 |
| `MCP_TRANSPORT` | `stdio` | `stdio` 或 `streamable-http`。 |
| `MCP_HTTP_BEARER_TOKEN` | 空 | 使用 `streamable-http` 时必填。 |
| `MCP_HTTP_HOST`、`MCP_HTTP_PORT` | `127.0.0.1`、`8765` | HTTP 监听地址和端口。 |

修改 `.env` 后，请重启 MCP 服务或客户端。

### 3. 测试与运行

```powershell
uv run pytest
uv run garmin-mcp
```

测试完全离线运行，不需要佳明凭证。未安装可选的 `fit` 扩展时，部分 FIT 测试会跳过。使用默认的 `stdio` 传输方式时，`uv run garmin-mcp` 会等待 MCP 客户端通过标准输入发送请求；通常由 AI 客户端自动启动。

### 使用 pip 安装

```powershell
# Windows
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest
```

```bash
# macOS / Linux
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m pytest
```

## 接入 AI 客户端

本地 `stdio` 客户端请保持 `MCP_TRANSPORT=stdio`。服务会从工作目录读取 `.env` 和 `profile.json`，因此配置中需要填写仓库的绝对路径；`uv run --directory` 会在仓库根目录启动服务。Windows 下的 JSON 路径请使用正斜杠，例如 `C:/Users/you/garmin-connect-mcp`。如果桌面客户端找不到 `uv`，请将 `command` 设为 `uv` 可执行文件的绝对路径。

### Antigravity：一键安装 MCP 和 Skill

在仓库根目录中，可以先预览改动，再执行安装：

```powershell
uv run python scripts/install_connectors.py --client antigravity --repo "<REPO_PATH>" --with-skill --dry-run
uv run python scripts/install_connectors.py --client antigravity --repo "<REPO_PATH>" --with-skill
```

将 `<REPO_PATH>` 替换为本地仓库路径。如果你已在仓库根目录，PowerShell 中可改用不带引号的 `(Get-Location).Path`，macOS/Linux 中可使用 `"$PWD"`。

安装脚本会完成以下操作：

- 将 `garmin-connect` 添加到 `~/.gemini/config/mcp_config.json`（Windows：`%USERPROFILE%\.gemini\config\mcp_config.json`），并保留其他 MCP 服务。
- 添加 `--with-skill` 后，将 Skill 复制到 `~/.gemini/config/skills/garmin-health-coach/SKILL.md`。
- 覆盖已有文件前，生成带时间戳的 `.bak` 备份。

可通过 `--config` 和 `--skill-path` 指定其他目标路径。安装后重启 Antigravity，让它调用 `list_accounts` 或分析你的健康状态。详情也可参阅 [integrations/antigravity/README.md](integrations/antigravity/README.md)。

### Cursor / Grok / Claude Desktop

将以下 `stdio` 配置合并到客户端的 MCP 设置中，并替换为你自己的路径：

```json
{
  "mcpServers": {
    "garmin-connect": {
      "command": "uv",
      "args": ["run", "--directory", "/absolute/path/to/garmin-connect-mcp", "garmin-mcp"]
    }
  }
}
```

- **Cursor**：`~/.cursor/mcp.json`，或项目中的 `.cursor/mcp.json`。
- **Grok**：支持 `mcpServers` 格式的 Grok 客户端可使用相同的 JSON。Grok Bot 连接远程 MCP 服务，请使用下方的[远程 HTTPS 接入方式](#远程-https)。
- **Claude Desktop**：打开开发者设置，编辑 `claude_desktop_config.json`。

不要把 API Key 写进客户端配置，服务会从 `.env` 中读取。对于 Antigravity 以外的客户端，如果它支持 Skill，可将 [skills/garmin-health-coach/SKILL.md](skills/garmin-health-coach/SKILL.md) 复制到对应的 Skill 目录；也可以直接使用内置的 MCP 提示词。

### Gemini Web

使用 [integrations/gemini-web/mcp-superassistant.template.json](integrations/gemini-web/mcp-superassistant.template.json)，配合 **MCP-SuperAssistant-G** 浏览器扩展：

1. 将模板复制为本地配置文件，并替换其中的 `<REPO_PATH>`。
2. 使用该配置启动扩展的本地代理（`mcp-superassistant-proxy`）。
3. 在浏览器中启用 MCP-SuperAssistant-G 并连接本地代理，然后在 Gemini Web 中调用 `list_accounts`。

### 远程 HTTPS

在 `.env` 中设置以下内容。`MCP_HTTP_BEARER_TOKEN` 为必填项，未设置时 HTTP 服务不会启动。

```dotenv
MCP_TRANSPORT=streamable-http
MCP_HTTP_HOST=127.0.0.1
MCP_HTTP_PORT=8765
MCP_HTTP_BEARER_TOKEN=<LONG_RANDOM_TOKEN>
```

生成令牌：

```powershell
uv run python -c "import secrets; print(secrets.token_urlsafe(32))"
```

运行 `uv run garmin-mcp`，并通过 HTTPS 隧道或反向代理提供访问。客户端连接 `https://<YOUR_PUBLIC_HOST>/mcp`，携带请求头 `Authorization: Bearer <LONG_RANDOM_TOKEN>`。没有有效令牌的请求会收到 HTTP 401。Cloudflare Tunnel、Caddy 和 Nginx 的配置方法见 [integrations/remote-http/README.md](integrations/remote-http/README.md)。

## 训练目标

Skill 通过 `goal` 支持三种可选模式：

| `goal` | 目标 | 训练建议 |
| --- | --- | --- |
| `bulking` | 增肌 | 注重渐进超负荷和肌肥大训练组；黄灯或红灯时减少辅助训练量，避免过量有氧。 |
| `cutting` | 减脂并保持肌肉 | 尽量保持力量训练重量、控制容量，搭配 Zone 2 有氧或日常步数；恢复不佳时将 HIIT 换成低强度活动。 |
| `strength` | 传统力量训练 | 主项每组 3–5 次，组间充分休息；黄灯时改为技术组或速度组，红灯时避免尝试大重量。 |

### 通过 profile.json 设置默认目标

复制示例文件：

```powershell
# Windows PowerShell
Copy-Item profile.example.json profile.json
```

```bash
# macOS / Linux
cp profile.example.json profile.json
```

编辑 `profile.json`：

```json
{
  "goal": "bulking",
  "weekly_sessions_target": 4,
  "notes": "侧重肌肥大和恢复，避免过量有氧。"
}
```

- `goal`：可填写 `"bulking"`（增肌）、`"cutting"`（减脂）或 `"strength"`（传统力量训练）。
- `weekly_sessions_target`：每周目标训练次数，填写正整数。
- `notes`：训练偏好，例如重点训练部位、可用器械或需要避免的动作。

`profile.json` 是可选文件，已被 Git 忽略。每次调用 `get_health_overview` 或 MCP 提示词时，服务都会重新读取该文件，并且只把以上三个字段提供给 AI，因此修改后无需重启。示例文件中的 `available_goals` 仅作说明，不会发送给 AI。请不要在 `notes` 中填写个人隐私或医疗信息。

### 在对话中临时切换

直接在消息中说明本次目标：

- “按减脂模式检查我今天的健康状态。”
- “按传统力量模式看今天能练多狠？”
- “按增肌模式给我今天的训练建议。”

对话中指定的目标仅对本次请求优先生效，不会修改 `profile.json`。如需长期更改默认目标，请编辑该文件。如果对话和配置文件都没有指定目标，Skill 会给出通用建议，并提示可选的模式。

### 新增或修改模式

编辑 [skills/garmin-health-coach/SKILL.md](skills/garmin-health-coach/SKILL.md) 的第 3 部分，可以调整现有模式在绿灯、黄灯和红灯下的建议，也可以新增一个模式，例如为 `endurance`（耐力训练）编写单独的建议。然后把 `profile.json` 中的 `goal` 设为该名称，并按下文重新同步 Skill。`goal` 字段接受任意非空字符串，具体的训练指导规则由 Skill 定义。

## 自定义 Skill 和提示词

### garmin-health-coach Skill

Skill 是一个普通的 Markdown 文件：[skills/garmin-health-coach/SKILL.md](skills/garmin-health-coach/SKILL.md)。

- **触发词**：修改文件顶部 YAML 元数据中的 `description`，添加“今天恢复得怎么样”“should I rest today”等说法。除非同时修改安装脚本，否则请保留 `name: garmin-health-coach`。
- **分析步骤**：修改第 1–3 部分，调整调用的工具、日期范围或数据解读方式，例如扩大训练记录的时间范围。
- **输出格式**：修改第 4 部分，调整报告的章节、长度、语言或详细程度。

修改后，重新同步到 Antigravity：

```powershell
uv run python scripts/install_connectors.py --client antigravity --repo "<REPO_PATH>" --with-skill
```

安装脚本会备份之前安装的 Skill。如果客户端仍在使用旧指令，请新建一个会话。建议直接修改仓库中的文件，这样便于保留版本记录。

### 原生 MCP 提示词

提示词模板位于 [src/garmin_mcp/server.py](src/garmin_mcp/server.py)，即使用 `@mcp.prompt()` 装饰的 `daily_readiness`、`weekly_training_review` 和 `recovery_check` 三个函数。修改它们返回的文本，即可调整分析指令或报告格式。每个提示词都会通过 `_profile_prompt_context()` 附上本地目标配置。

如需新增提示词，再定义一个带 `@mcp.prompt()` 的函数，使用不重复的名称、带类型标注的参数和说明文档字符串。修改后重启 MCP 客户端或服务，并运行 `uv run pytest` 检查改动。

### 准备度与训练负荷计算

`compute_readiness()` 和训练负荷计算位于 [src/garmin_mcp/training.py](src/garmin_mcp/training.py)。如果修改了评分阈值或计算逻辑，请同步更新 [tests/test_readiness.py](tests/test_readiness.py) 或 [tests/test_training.py](tests/test_training.py)，并确保 Skill 与新阈值一致。

## 安全与隐私

- **只读访问佳明数据**：服务只读取健康和运动数据，不会上传训练，也不会修改你的佳明账号。
- **本地私密文件**：[.gitignore](.gitignore) 已排除 `.env`、`profile.json`、SQLite 数据库（`*.db`、`*.db-wal`、`*.db-shm`、`*.sqlite`）、令牌文件（`*tokens*.json`）和 `.fit` 文件。请勿提交这些文件，也不要在客户端配置中填写真实凭证。
- **凭证处理**：服务不会记录或返回 API Key、密码或令牌。仓库只跟踪示例文件 `.env.example` 和 `profile.example.json`，请勿在其中填写真实个人信息。
- **本地存储未加密**：SQLite 缓存包含个人健康数据，请保护好自己的电脑。如需清除缓存，请先停止服务再删除缓存文件。
- **AI 客户端会收到所请求的数据**：MCP 工具返回的数据会发送给你连接的 AI 客户端。请使用可信的客户端和模型，仅在需要时启用 `include_raw`。
- **远程访问安全**：远程 HTTP 必须设置 `MCP_HTTP_BEARER_TOKEN`。请让服务继续监听 `127.0.0.1`，并且只通过 HTTPS 对外提供访问。如果密钥或令牌泄露，请及时更换。

训练准备度评分和教练报告仅提供一般性的运动指导，不能替代医疗建议。

## 开发

```powershell
uv run pytest
```

GitHub Actions 会在 Python 3.12 和 3.13 上运行离线测试（[.github/workflows/ci.yml](.github/workflows/ci.yml)）。测试使用模拟响应和合成数据。

| 路径 | 内容 |
| --- | --- |
| `src/garmin_mcp/server.py` | MCP 工具、提示词和传输方式 |
| `src/garmin_mcp/config.py` | 环境配置和本地训练目标 |
| `src/garmin_mcp/providers/` | 官方 Personal API 和可选的中国区适配器 |
| `src/garmin_mcp/cache.py` | SQLite 缓存 |
| `src/garmin_mcp/normalizer.py` | 佳明数据标准化 |
| `src/garmin_mcp/fit.py`、`src/garmin_mcp/training.py` | FIT 解析、训练负荷和准备度 |
| `skills/garmin-health-coach/SKILL.md` | 内置健康教练 Skill |

项目规范见 [SPEC.md](SPEC.md)，已核对的官方 API 端点见 [VERIFICATION.md](VERIFICATION.md)。

## 开源协议

本项目采用 [MIT 开源协议](LICENSE)。Copyright (c) 2026 Qibin Yang.
