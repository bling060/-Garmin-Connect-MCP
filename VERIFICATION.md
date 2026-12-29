# Garmin Connect Personal API 验证报告

- **验证日期**：2026-12-29（Asia/Hong_Kong）
- **上游比对基准**：`garmin/connect-personal-api-python` `main` 分支（v1.1.0，commit `958ef5883ba3b74f1b27a5c00dafc4e96351e723`，2026-11-20）
- **支持的官方 Base URL**：
  - 国际区（默认 / `GARMIN_PERSONAL_API_REGION=com`）：`https://personal.connectapi.garmin.com`
  - 中国区（`GARMIN_PERSONAL_API_REGION=cn` 或显式 `GARMIN_PERSONAL_API_BASE_URL`）：`https://personal.connectapi.garmin.cn`
- **只读约束**：全部接口均为只读（无写、上传、删除、推送操作）
- **隐私约束**：本报告仅记录 HTTP 状态码与字段名/结构路径，不包含任何 API Key、JWT Token、`userProfilePk`、`uuid` 或个人指标数值。

## 1. 端点路径与 `.cn` 线上实测状态

本次使用本地 `.env`（未提交）对 `https://personal.connectapi.garmin.cn` 完成了只读 schema 探测（注意：CN 账号的 Personal API Key 请求 `.com` 会返回 HTTP `404`，请求 `.cn` 全部正常返回 HTTP `200`）。

| # | 方法与路径 | 参数 / Header | 官方客户端比对 | `.cn` 实测 HTTP 状态 | 响应顶层结构 |
| --- | --- | --- | --- | --- | --- |
| 1 | `POST /personalapitoken-service/personal-api/personal-api-key/token` | `Authorization: ApiKey <key>`, `Accept: */*` | 一致 | **200**（`text/plain`） | 纯文本 JWT（含 `exp` claim） |
| 2 | `GET /usersummary-service/v2/dailysummaries` | `startDate`, `endDate` | 一致 | **200** | `{"data": [{...}]}`（v2 嵌套对象数组） |
| 3 | `GET /sleep-service/sleep/dailySleep` | `date` | 一致 | **200** | 扁平对象（顶层含 `sleepTimeSeconds`、`sleepScores` 等） |
| 4 | `GET /sleep-service/sleep/dailySleepSummariesByDate` | `startDate`, `endDate` | 一致 | **200** | 对象数组（元素结构同 `dailySleep`，另含 `dailyNapDTOS`） |
| 5 | `GET /hrv-service/hrv/{date}` | 路径参数 `{date}` | 一致 | **200** | `{"hrvSummary": {...}, "hrvReadings": [...]}` |
| 6 | `GET /hrv-service/hrv/daily/{start}/{end}` | 路径参数 `{start}`, `{end}` | 一致 | **200** | `{"hrvSummaries": [{...}]}` |
| 7 | `GET /usersummary-service/stats/stress/daily/{start}/{end}` | 路径参数 `{start}`, `{end}` | 一致 | 未单独探测（日汇总已含 `stress`） | — |
| 8 | `GET /wellness-service/wellness/bodyBattery/reports/daily` | `startDate`, `endDate` | 一致 | 未单独探测（日汇总已含 `bodyBattery`） | — |
| 9 | `GET /wellness-service/wellness/dailyHeartRate` | `date` | 一致 | 未单独探测（日汇总已含 `heartRate`） | — |
| 10 | `GET /activitylist-service/activities/search/activities` | `start`, `limit`, `startDate`, `endDate`, `activityType` | 一致 | **200** | 活动对象数组 `[{...}]` |
| 11 | `GET /activity-service/activity/{activity_id}` | 路径参数 `{activity_id}` | 一致 | 未单独探测 | — |
| 12 | `GET /activity-service/activity/{activity_id}/workouts` | 路径参数 `{activity_id}` | 一致 | 未单独探测 | — |
| 附 | `GET /userprofile-service/userprofile/settings`（auth probe） | 无 | 一致 | 未单独探测 | — |

## 2. Token 交换与刷新机制核对

经实测 `.cn` token 端点及核对 `src/garmin_mcp/providers/personal_api.py`：
- **响应格式**：返回 `HTTP 200` 与 `Content-Type: text/plain` 纯文本 JWT，过期时间取自 JWT payload `exp` claim。
- **提前刷新**：保留 `REFRESH_SKEW_SECONDS = 60`（到期前 60s 主动刷新）。
- **401 重试**：保留 `get_json()` / `get_bytes()` 遇 HTTP 401 强制换新 token 并单次重试的逻辑。
- **双区域路由**：在 `config.py`、`personal_api.py`、`server.py` 与 `.env.example` 中新增 `GARMIN_PERSONAL_API_BASE_URL`（优先级最高）和 `GARMIN_PERSONAL_API_REGION=com|cn`（分别解析至 `.com` 与 `.cn`）。

## 3. 实测 v2 嵌套 Schema 与 `normalizer.py` 映射变更

### 3.1 `GET /usersummary-service/v2/dailysummaries`（`normalize_daily`）

实测返回对象位于 `data[i]` 下，包含嵌套分组 `movement`、`calories`、`heartRate`、`stress`、`bodyBattery`、`intensityMinutes`、`hydration`、`respiration`、`pulseOx`、`wellnessChronology`。

| 规范化模型字段（`DailySummary`） | 实测 v2 嵌套路径 | 旧版扁平兼容别名 | 实测字段命中 |
| --- | --- | --- | --- |
| `date` | `calendarDate` | `calendar_date`, `date`, `summaryDate` | 命中 |
| `steps` | `movement.steps.value` | `movement.steps`（数字）, `totalSteps`, `steps` | 命中 |
| `distance_km` | `movement.steps.distanceInMeters`（/1000） | `totalDistanceMeters`, `wellnessDistanceMeters`, `totalDistance` | 命中（修复原 `_find` 误取 `floorsAscended.distanceInMeters`） |
| `resting_hr` | `heartRate.restingValue` | `restingHeartRate`, `restingHR` | 命中 |
| `active_kcal` | `calories.burnedActive` | `activeKilocalories`, `activeCalories` | 命中 |
| `total_kcal`（新增） | `calories.burnedTotal` | `totalKilocalories`, `totalCalories` | 命中 |
| `avg_stress` | `stress.avgLevel` | `averageStressLevel`, `avgStressLevel`, `overallStressLevel` | 命中 |
| `max_stress`（新增） | `stress.maxLevel` | `maxStressLevel` | 命中 |
| `body_battery_high` | `bodyBattery.maxValue` | `bodyBatteryHighestValue`, `bodyBatteryHigh` | 命中 |
| `body_battery_low` | `bodyBattery.minValue` | `bodyBatteryLowestValue`, `bodyBatteryLow` | 命中 |
| `body_battery_latest` | `bodyBattery.latestValue` | `bodyBatteryMostRecentValue`, `bodyBattery`（非 dict） | 命中 |
| `body_battery_charged`（新增） | `bodyBattery.chargedValue` | `bodyBatteryChargedValue`, `charged` | 命中 |
| `body_battery_drained`（新增） | `bodyBattery.drainedValue` | `bodyBatteryDrainedValue`, `drained` | 命中 |

### 3.2 `GET /sleep-service/sleep/dailySleep`（`normalize_sleep`）

实测返回扁平顶层对象（不含 `dailySleepDTO` 包装，时间戳为 epoch 毫秒整数，另含 `nextSleepNeed.calendarDate` 与 `sleepNeed.calendarDate`）：
- `date` ← 顶层 `calendarDate`（优先顶层读取，避免误命中 `nextSleepNeed.calendarDate`）
- `duration_min` / `deep_min` / `light_min` / `rem_min` / `awake_min` ← `sleepTimeSeconds` / `deepSleepSeconds` / `lightSleepSeconds` / `remSleepSeconds` / `awakeSleepSeconds`
- `score` ← `sleepScores.overall.value`
- `start_time` / `end_time` ← `sleepStartTimestampGMT` / `sleepEndTimestampGMT`（epoch ms 自动转 `Asia/Hong_Kong` ISO-8601）
- 实测命中全部 9 个字段：`awake_min`, `date`, `deep_min`, `duration_min`, `end_time`, `light_min`, `rem_min`, `score`, `start_time`。

### 3.3 `GET /hrv-service/hrv/{date}` 与 `hrv/daily/{start}/{end}`（`normalize_daily`）

实测单日接口包含 `hrvSummary` 与 `hrvReadings`（`hrvReadings` 中每条含单点 `hrvValue`）：
- 优先从 `hrvSummary.lastNightAvg`（回退 `hrvSummary.weeklyAvg`）读取 `hrv_ms`，避免 `hrvReadings[0].hrvValue` 抢先覆盖夜间均值；
- 优先从 `hrvSummary.status` 读取 `hrv_status`；
- 实测命中全部 3 个字段：`date`, `hrv_ms`, `hrv_status`。

### 3.4 `GET /activitylist-service/activities/search/activities`（`normalize_workout`）

实测返回活动对象数组，顶层字段含 `activityId`, `activityName`, `activityType.typeKey`, `startTimeGMT`, `beginTimestamp`, `startTimeLocal`, `duration`, `elapsedDuration`, `movingDuration`, `distance`, `averageHR`, `maxHR`, `calories`, `aerobicTrainingEffect`（另含嵌套 `summarizedExerciseSets[].duration` 与 `privacy.typeKey`）：
- 改为优先读取顶层 `_first()` 再回退 `_find()`，避免嵌套子对象字段干扰；
- 实测命中全部核心运动字段：`activity_id`, `activity_type`, `avg_hr`, `calories`, `distance_km`, `duration_min`, `max_hr`, `name`, `start_time`, `training_effect`。

## 4. 本地验证与安全检查

- **离线单元测试**：`.\.venv\Scripts\python.exe -m pytest -v` → **40 passed, 2 skipped**（2 个 skipped 为未安装可选 `fitparse` 依赖的 FIT 解析测试；全部测试 100% 离线，使用匿名合成数据）。
- **密钥与工作区检查**：`git status` 不含 `.env`、`*.db`、`*tokens*.json` 或任何密钥/token/PII。
