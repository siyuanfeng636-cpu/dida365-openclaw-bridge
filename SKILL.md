---
name: dida365-openclaw-bridge
description: 在 OpenClaw 或类似聊天驱动环境里，用本地脚本桥接滴答清单（Dida365 / TickTick）官方 MCP 的 OAuth 与 Streamable HTTP 调用。适用于当前运行时不能原生直连远程 MCP、需要先生成授权链接、交换授权码、保存 token、再调用 tools/list 或 tools/call 的场景。
---

# Dida365 OpenClaw Bridge

## 目标

- 用一个独立 skill 把滴答官方 MCP 的认证和调用链路打通，方便本地测试。
- 优先走官方 MCP，不改走自建 REST API。
- 把流程收敛为：
  发现 OAuth 元数据 -> 生成授权链接 -> 用户完成网页授权 -> 交换 token -> 初始化 MCP -> 调工具。

## 关键约束

- MCP 端点固定为 `https://mcp.dida365.com`。
- 这是 `Streamable HTTP` 传输，不是旧的 `HTTP+SSE` 方案。
- 服务端响应可能是 `application/json`，也可能是 `text/event-stream`；不要把这两件事混为一谈。
- 只有服务端返回 `Mcp-Session-Id` 时，后续请求才继续带它。
- 这个 skill 提供的是本地桥接测试链路，不承诺 OpenClaw 平台内建自动回调能力。

## 先决条件

- 本机可用 `python3`。
- 如果要真正完成 OAuth 授权码交换，至少需要：
  - `DIDA365_CLIENT_ID`
  - `DIDA365_REDIRECT_URI`
- 如果授权服务器要求机密客户端，再额外提供：
  - `DIDA365_CLIENT_SECRET`

## 工作流

### 1. 发现 OAuth 元数据

- 运行：
  `python3 {baseDir}/scripts/oauth_flow.py discover`
- 这个命令会读取：
  - `/.well-known/oauth-protected-resource`
  - 授权服务器的 `/.well-known/oauth-authorization-server`
- 用它确认授权端点、token 端点和支持的 scope。

### 2. 生成授权链接

- 运行：
  `python3 {baseDir}/scripts/oauth_flow.py auth-url`
- 脚本会：
  - 生成 `state`
  - 生成 PKCE `code_verifier` 和 `code_challenge`
  - 输出浏览器授权链接
  - 把临时状态写入本地缓存文件

### 3. 完成网页授权并交换 token

- 用户在浏览器里完成授权后，把回调完整 URL 或授权码提供回来。
- 优先直接粘贴完整回调 URL：
  `python3 {baseDir}/scripts/oauth_flow.py exchange --callback-url '<redirect-url>'`
- 如果只有 code：
  `python3 {baseDir}/scripts/oauth_flow.py exchange --code '<authorization-code>'`
- 成功后，脚本会把 token 保存到本地缓存文件，供后续 MCP 调用复用。

### 4. 验证授权和列出工具

- 检查本地认证状态：
  `python3 {baseDir}/scripts/oauth_flow.py status`
- 列出工具：
  `python3 {baseDir}/scripts/mcp_client.py tools`
- 调用单个工具：
  `python3 {baseDir}/scripts/mcp_client.py call get_user_preference '{}'`

### 5. 在用户请求里使用

- 用户说“连接滴答”“授权滴答”“重连滴答”时，先走 `oauth_flow.py`。
- 用户说“列出滴答 MCP 工具”“测试连接”“调用只读工具”时，先走 `mcp_client.py tools` 或 `call`。
- 用户说“创建任务”“完成任务”等写操作时，先：
  - 确认已经拿到有效 token
  - 再调用对应工具
  - 如果工具名不确定，先 `tools/list`

## 常用命令

- 发现配置：
  `python3 {baseDir}/scripts/oauth_flow.py discover`
- 生成授权链接：
  `python3 {baseDir}/scripts/oauth_flow.py auth-url`
- 用回调 URL 换 token：
  `python3 {baseDir}/scripts/oauth_flow.py exchange --callback-url '<url>'`
- 刷新 token：
  `python3 {baseDir}/scripts/oauth_flow.py refresh`
- 看当前 token 状态：
  `python3 {baseDir}/scripts/oauth_flow.py status`
- 初始化 MCP：
  `python3 {baseDir}/scripts/mcp_client.py init`
- 列工具：
  `python3 {baseDir}/scripts/mcp_client.py tools`
- 通用调用：
  `python3 {baseDir}/scripts/mcp_client.py call <tool_name> '<json_args>'`

## 输出要求

- 先告诉用户当前处于哪一步：发现、授权、换 token、还是调用工具。
- 如果命中相对时间，回复里补充绝对日期。
- 如果失败，明确说明是：
  - 缺少 `client_id`
  - 授权未完成
  - token 交换失败
  - MCP 初始化失败
  - 工具调用失败

## 参考资料

- 手动测试和 OpenClaw 接入注意事项见：
  [references/openclaw-testing.md](references/openclaw-testing.md)
