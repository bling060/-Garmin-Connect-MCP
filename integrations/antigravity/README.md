# Google Antigravity 接入指南（stdio）

本目录提供将 `garmin-connect-mcp`（严格只读）接入 **Google Antigravity** 的配置模板与安装说明。

## 默认配置文件路径

- **Windows**：`%USERPROFILE%\.gemini\config\mcp_config.json`
- **macOS / Linux**：`~/.gemini/config/mcp_config.json`

## 方式一：使用一键安装脚本（推荐）

脚本仅依赖 Python 3.12+ 标准库，写入前会自动为已有 `mcp_config.json` 生成带时间戳的 `.bak` 备份，并完整保留已配置的其它 MCP 服务器条目。

先用 `--dry-run` 预览变更（不会修改任何磁盘文件）：

```powershell
python scripts/install_connectors.py --client antigravity --repo "<REPO_PATH>" --dry-run
```

确认无误后执行安装：

```powershell
python scripts/install_connectors.py --client antigravity --repo "<REPO_PATH>"
```

如需写入非默认路径，可传入 `--config`：

```powershell
python scripts/install_connectors.py --client antigravity --repo "<REPO_PATH>" --config "/path/to/mcp_config.json"
```

## 方式二：手动合并配置

参考 [mcp_config.template.json](./mcp_config.template.json)，将 `garmin-connect` 条目合并到现有 `mcp_config.json` 的 `mcpServers` 对象下（请保留其它已有服务器条目，并将 `<REPO_PATH>` 替换为本地仓库绝对路径，建议使用正斜杠 `/`）：

```json
{
  "mcpServers": {
    "garmin-connect": {
      "command": "uv",
      "args": [
        "run",
        "--directory",
        "<REPO_PATH>",
        "garmin-mcp"
      ]
    }
  }
}
```

## 安装后步骤与安全提示

1. 在 `<REPO_PATH>` 根目录复制 `.env.example` 为 `.env`，填入 `GARMIN_PERSONAL_API_KEY`（国际账号）或中国区账号配置。**请勿将任何 API Key、密码或 Token 写入 `mcp_config.json`。**
2. 重启或刷新 Antigravity 的 MCP 服务列表。
3. 在对话中调用只读工具 `list_accounts` 验证账号配置与本地缓存状态是否正常。
