# Dida365 OpenClaw Bridge 测试说明

## 定位

这个 skill 是一个本地桥接测试包，不是假定 OpenClaw 已经原生支持远程滴答 MCP 的完整托管接入。

它更适合下面两类情况：

- 想先验证滴答官方 MCP 的 OAuth 和 `tools/call` 是否能跑通
- 当前运行时没有一键远程 MCP 配置入口，只能先靠脚本打通链路

## 推荐测试顺序

1. 先发现 OAuth 元数据

```bash
python3 scripts/oauth_flow.py discover
```

2. 如有需要，覆盖回调地址

默认回调地址是：

```bash
http://127.0.0.1:8789/callback
```

如果你的运行时有自己的回调入口，再设置：

```bash
export DIDA365_REDIRECT_URI='https://your-runtime.example.com/oauth/callback'
```

3. 动态注册客户端

```bash
python3 scripts/oauth_flow.py register-client
```

4. 生成授权链接

```bash
python3 scripts/oauth_flow.py auth-url
```

5. 浏览器完成授权后，粘贴完整回调 URL

```bash
python3 scripts/oauth_flow.py exchange --callback-url 'http://127.0.0.1:8789/callback?code=xxx&state=yyy'
```

6. 检查 token 状态

```bash
python3 scripts/oauth_flow.py status
```

7. 列出 MCP 工具

```bash
python3 scripts/mcp_client.py tools
```

8. 调一个只读工具做验证

```bash
python3 scripts/mcp_client.py call get_user_preference '{}'
```

## 关于 OpenClaw

- `skills.entries.*` 更适合给已有 skill 注入 `env` 或启停配置，不等于“仅靠一段 JSON 就创建一个 skill”。
- 如果你要在 OpenClaw 里测试这个 skill，本质上还是要让运行时能够访问这个 skill 目录，并且让脚本可执行。
- 如果你的 OpenClaw 运行环境本身已经有远程 MCP 配置能力，优先用平台能力；这个 skill 主要是桥接和排障备份。

## 缓存文件

脚本默认会写两个本地文件：

- `~/.openclaw/dida365-openclaw-bridge-auth.json`
- `~/.openclaw/dida365-openclaw-bridge-session.json`

前者保存 OAuth 元数据、state、PKCE 和 token；后者保存 MCP `Mcp-Session-Id`。

## 已知限制

- 这个 skill 不自动接收浏览器回调，需要用户把回调 URL 或 code 粘贴回来。
- 脚本不会自动在 OpenClaw 平台内部注册远程 MCP 服务。
- 这个 skill 默认会自动尝试动态客户端注册；如果滴答后端未来收紧注册规则，才需要改成复用现成客户端。
