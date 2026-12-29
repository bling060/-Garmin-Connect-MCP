# Gemini Web 与远程 Streamable HTTP 接入指南

本文档覆盖两种面向浏览器端与远程客户端的接入方式：
1. **本地 Gemini Web**：通过 **MCP-SuperAssistant-G** 浏览器扩展与本地代理接入 stdio 服务；
2. **远程 HTTPS 客户端**（Grok Bot、Gemini Web Custom Apps 等）：通过 `streamable-http` + Bearer Token 鉴权暴露受保护的只读 MCP 端点。

---

## 一、本地 Gemini Web（MCP-SuperAssistant-G 代理）

如果你只在本机浏览器中使用 Gemini Web，推荐使用本地代理方式，无需将端口暴露到公网：

1. 确认已在 `<REPO_PATH>` 完成依赖安装并配置本地 `.env`（参考仓库根目录 `README.md`）。
2. 复制模板 [mcp-superassistant.template.json](../gemini-web/mcp-superassistant.template.json) 到本地工作位置（切勿提交含个人路径的配置），将 `<REPO_PATH>` 替换为本地仓库绝对路径：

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

3. 启动 MCP-SuperAssistant-G 的本地代理（`mcp-superassistant-proxy`），指向上述配置文件。
4. 在浏览器中启用 **MCP-SuperAssistant-G** 扩展并连接本地代理地址，随后在 Gemini Web 中调用 `list_accounts` 验证连通性。

---

## 二、远程 HTTPS（Streamable HTTP + Bearer Token）

适用于 **Grok Bot**、**Gemini Web Custom Apps** 以及其它支持远程 MCP Streamable HTTP 协议的客户端。

### 1. 生成高强度随机 Bearer Token

切勿使用弱口令，也不要把真实 Token 写入模板或提交到 Git：

```powershell
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

### 2. 配置 `.env` 并启动本地 HTTP 服务

在仓库本地 `.env` 中加入以下配置（将 `<MCP_HTTP_BEARER_TOKEN>` 替换为上一步生成的随机值）：

```env
MCP_TRANSPORT=streamable-http
MCP_HTTP_HOST=127.0.0.1
MCP_HTTP_PORT=8765
MCP_HTTP_BEARER_TOKEN=<MCP_HTTP_BEARER_TOKEN>
```

启动服务：

```powershell
uv run garmin-mcp
```

> 默认仅监听本机回环地址 `127.0.0.1:8765`，且 `BearerAuthMiddleware` 会拦截所有未携带正确 `Authorization: Bearer <MCP_HTTP_BEARER_TOKEN>` 请求头的访问并返回 HTTP `401`。

### 3. 通过 HTTPS 隧道或反向代理暴露

#### 方案 A：Cloudflare Tunnel（快速且无需公网 IP）

临时测试隧道：

```powershell
cloudflared tunnel --url http://127.0.0.1:8765
```

长期使用建议创建命名 Tunnel 并在 `ingress` 中将自定义域名转发到 `http://127.0.0.1:8765`，由 Cloudflare 自动终止 TLS（HTTPS）。

#### 方案 B：反向代理（Caddy / Nginx）

若已有带 HTTPS 证书的服务器，可将 `https://<YOUR_PUBLIC_HOST>/mcp` 反向代理至 `http://127.0.0.1:8765/mcp`：
- **Nginx**：建议配置 `proxy_buffering off;`、`proxy_http_version 1.1;`，避免缓冲流式响应。
- **Caddy**：`reverse_proxy 127.0.0.1:8765` 默认支持自动 HTTPS 与流式传输。

### 4. 在远程客户端中填写连接信息

在 **Grok Bot**、**Gemini Web Custom Apps** 或其它支持 Streamable HTTP 的 MCP 客户端中配置：

- **Transport**：`Streamable HTTP`
- **Endpoint URL**：`https://<YOUR_PUBLIC_HOST>/mcp`
- **Authentication / Header**：`Authorization: Bearer <MCP_HTTP_BEARER_TOKEN>`

### 5. 鉴权与安全检查

验证未携带 Token 时应返回 `401`：

```bash
curl -i "https://<YOUR_PUBLIC_HOST>/mcp"
```

安全建议：
- 始终通过 HTTPS 暴露，不要在公网明文传输 Bearer Token；
- `MCP_HTTP_HOST` 保持为 `127.0.0.1`，仅由隧道或反代转发；
- 定期轮换 `MCP_HTTP_BEARER_TOKEN` 与 `GARMIN_PERSONAL_API_KEY`；
- 严禁提交 `.env`、`*.db` 或 `*tokens*.json`。
