# Garmin Connect Personal API 验证报告

- **验证日期**：2026-12-29（Asia/Hong_Kong）
- **上游比对基准**：`garmin/connect-personal-api-python` `main` 分支（v1.1.0，commit `958ef5883ba3b74f1b27a5c00dafc4e96351e723`，2026-11-20）
- **Base URL**：`https://personal.connectapi.garmin.com`
- **只读约束**：全部接口均为只读（无写、上传、删除、推送操作）

## 1. 端点路径与线上状态核对

| # | 方法与路径 | 参数 / Header | 与官方客户端比对 | 线上实测 HTTP 状态 |
| --- | --- | --- | --- | --- |
| 1 | `POST /personalapitoken-service/personal-api/personal-api-key/token` | `Authorization: ApiKey <key>`, `Accept: */*` | 一致（`constants.py` / `auth.py`） | 未执行（无本地 `.env`） |
| 2 | `GET /usersummary-service/v2/dailysummaries` | `startDate`, `endDate` | 一致（`client.py:get_daily_summaries`） | 未执行（无本地 `.env`） |
| 3 | `GET /sleep-service/sleep/dailySleep` | `date` | 一致（`client.py:get_daily_sleep`） | 未执行 |
| 4 | `GET /sleep-service/sleep/dailySleepSummariesByDate` | `startDate`, `endDate` | 一致（`client.py:get_daily_sleep_summaries`） | 未执行 |
| 5 | `GET /hrv-service/hrv/{date}` | 路径参数 `{date}` | 一致（`client.py:get_daily_hrv`） | 未执行 |
| 6 | `GET /hrv-service/hrv/daily/{start}/{end}` | 路径参数 `{start}`, `{end}` | 一致（`client.py:get_daily_hrv_summaries`） | 未执行 |
| 7 | `GET /usersummary-service/stats/stress/daily/{start}/{end}` | 路径参数 `{start}`, `{end}` | 一致（`client.py:get_daily_stress`） | 未执行 |
| 8 | `GET /wellness-service/wellness/bodyBattery/reports/daily` | `startDate`, `endDate` | 一致（`client.py:get_daily_body_battery`） | 未执行 |
| 9 | `GET /wellness-service/wellness/dailyHeartRate` | `date` | 一致（`client.py:get_daily_heart_rate`） | 未执行 |
| 10 | `GET /activitylist-service/activities/search/activities` | `start`, `limit`, `startDate`, `endDate`, `activityType` | 一致（`client.py:search_activities`） | 未执行 |
| 11 | `GET /activity-service/activity/{activity_id}` | 路径参数 `{activity_id}` | 一致（`client.py:get_activity`） | 未执行 |
| 12 | `GET /activity-service/activity/{activity_id}/workouts` | 路径参数 `{activity_id}` | 一致（`client.py:get_activity_workouts`） | 未执行 |
| 附 | `GET /userprofile-service/userprofile/settings`（auth probe） | 无 | 一致（`client.py:get_user_profile_settings`） | 未执行 |

> **线上实测说明**：当前工作区不存在 `.env`，系统环境变量未设置 `GARMIN_PERSONAL_API_KEY`，且 `~/.config/garmin/connect-personal-api-key` 不存在，因此按任务约定跳过昨日 daily summary 的线上实测请求。若后续在本地配置 `.env`（不提交），可仅记录 HTTP 状态码与顶层/嵌套字段名补齐上表，严禁记录任何用户标识值或 token。

## 2. Token 交换与刷新机制核对

经核对 `src/garmin_mcp/providers/personal_api.py` 与官方 `auth.py`：
- **响应格式**：官方 token 端点返回纯文本 JWT，过期时间来自 JWT payload 的 `exp` claim；`_parse_token_response()` 与 `_jwt_exp()` 已正确解析纯文本 JWT（同时保留 JSON fallback）。
- **提前刷新**：保留 `REFRESH_SKEW_SECONDS = 60`，在到期前 60 秒主动刷新。
- **401 重试**：保留 `get_json()` 遇到 HTTP 401 时强制换新 token 并单次重试的逻辑；二次仍 401 则抛出语义化 `GarminProviderError(code="auth_failed")`。

## 3. `normalizer.py` 结构适配变更

- **发现的差异**：官方 `client.py:get_daily_summaries()` 文档注释及 `tests/test_client.py` 明确指出，`GET /usersummary-service/v2/dailysummaries` 即使查询单日也返回外层带 `"data"` 数组的对象结构：
  `{"data": [{"calendarDate": "YYYY-MM-DD", "movement": {"steps": ...}, ...}]}`。
- **实际改动**：
  - 在 `src/garmin_mcp/normalizer.py` 的 `_as_list()` 解包键列表中新增 `"data"`，修复多日 `build_overview()` 无法拆解 `{"data": [...]}` 列表的问题（原实现会退化为 `[data]` 导致只取第一天）。
  - `normalize_daily()` 通过递归 `_find()` 已能命中 `movement.steps`，无需增加未经实测证实的字段别名。
- **新增离线测试**：
  - `tests/test_normalizer.py::test_v2_daily_summaries_data_envelope_fixture`：验证 `{"data": [...]}` 单日与多日 fixture 的标准化与均值聚合。
  - `tests/test_personal_api.py::test_all_official_personal_api_paths_match_client`：离线验证全部 12 个官方路径、HTTP 方法与查询参数。

## 4. 本地验证结果

- **离线单元测试**：`.\.venv\Scripts\python.exe -m pytest -v` → **20 passed**（全部离线运行，未访问网络）。
- **密钥与工作区检查**：`git status` 中不含 `.env`、`*.db`、`*tokens*.json` 或任何 API Key / Bearer Token。
