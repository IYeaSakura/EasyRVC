# 远程调用与公网中继

EasyRVC 支持两种远程使用方式：

1. **公网直接部署**：EasyRVC 自己提供登录、API 密钥和完整 `/api`。
2. **本地 + 公网 Relay**：本地不开放入站端口，主动轮询 Relay；Relay 对外提供 API。

推荐个人使用第 2 种：显卡和模型留在本地，公网只暴露轻量转发服务。

---

## 方式一：公网 EasyRVC 直接 API

### 启动

```powershell
$env:EASYRVC_PUBLIC="1"
$env:EASYRVC_ADMIN_PASSWORD="换成一个足够长的随机密码"
$env:EASYRVC_COOKIE_SECURE="auto"   # HTTPS 自动启用 Secure cookie
.\scripts\run.ps1
```

公网模式如果没有设置 `EASYRVC_ADMIN_PASSWORD`，服务会拒绝启动，避免裸露 API。

打开 WebUI 会先出现登录页，输入管理员密码。登录后可在 **关于 → API 密钥** 生成密钥；密钥只显示一次。

也可以命令行生成：

```powershell
.\.venv\Scripts\python.exe scripts\create_api_key.py --name my-script --scopes read,convert
```

### 认证

```http
Authorization: Bearer ezrvc_xxxxxxxxx
```

或：

```http
X-API-Key: ezrvc_xxxxxxxxx
```

浏览器登录使用 HttpOnly session cookie；命令行/脚本建议用 API 密钥。

### 权限

| scope | 能力 |
|---|---|
| `read` | 状态、模型、任务查询、历史、音频下载 |
| `convert` | 转换、TTS、人声分离、取消任务 |
| `admin` | 管理 API 密钥；同时拥有全部权限 |

默认新密钥是 `read,convert`。WebUI 登录会话拥有全部权限。

### 完整 API

公网模式与本地模式的路由完全一致，只是在 `/api/*` 外层加了认证：

```text
POST /api/convert
POST /api/separate
POST /api/tts
GET  /api/jobs/{id}
GET  /api/jobs/{id}/audio
GET  /api/jobs/{id}/segments/{index}/audio
GET  /api/jobs/{id}/stems/{name}
POST /api/jobs/{id}/cancel
GET  /api/system
GET  /api/models
GET  /api/history
GET  /api/history.csv
POST /api/auth/login
GET  /api/auth/status
GET  /api/auth/me
GET  /api/auth/keys
POST /api/auth/keys
DELETE /api/auth/keys/{id}
```

实时变声暂时从 UI 移除（`TODO(realtime)`），远程使用请调用 `/api/convert`、`/api/separate` 和 `/api/tts`。

### 示例

```powershell
$key = "ezrvc_xxx"
curl.exe -H "Authorization: Bearer $key" http://127.0.0.1:7860/api/system

curl.exe -H "Authorization: Bearer $key" `
  -F "file=@song.mp3" -F "model_id=feiyu" -F "device=gpu" `
  -F "keep_accompaniment=true" http://127.0.0.1:7860/api/convert
```

### 反向代理

建议用 Caddy/Nginx 终止 HTTPS，再代理到 `127.0.0.1:7860`：

```caddyfile
voice.example.com {
    reverse_proxy 127.0.0.1:7860
}
```

如果代理没有传 `X-Forwarded-Proto`，把 `EASYRVC_COOKIE_SECURE` 显式设为 `1`。

---

## 方式二：本地 EasyRVC + 公网 Relay

```text
公网客户端
   │  HTTPS + Relay API Key
   ▼
relay.server (公网 8080)
   ▲
   │  本地 agent 主动 HTTPS 长轮询（无入站端口）
   │
local EasyRVC (127.0.0.1:7860) + GPU
```

### 1. 启动 Relay（公网机器）

```powershell
.\.venv\Scripts\python.exe scripts\relay_keys.py
# 把输出的 RELAY_API_KEYS / RELAY_AGENT_TOKEN 写入环境变量

$env:RELAY_API_KEYS="relay_xxx"
$env:RELAY_AGENT_TOKEN="agent_xxx"
$env:RELAY_PUBLIC_URL="https://relay.example.com"
.\scripts\run_relay.ps1
```

Relay 只存任务和文件，不加载 RVC 模型；CPU/磁盘即可。

### 2. 启动本地 Agent

确保本地 EasyRVC 已在 `127.0.0.1:7860` 运行：

```powershell
$env:RELAY_URL="https://relay.example.com"
$env:RELAY_AGENT_TOKEN="agent_xxx"
.\scripts\run_agent.ps1
```

Agent 会：

1. 上报本机模型列表；
2. 每 20 秒长轮询领取任务；
3. 下载输入音频到临时目录；
4. 调用本地 `/api/convert` 或 `/api/tts`；
5. 上报进度；
6. 把 WAV/MP3/分段上传回 Relay。

本地不需要开放任何公网端口。

### 3. 客户端调用 Relay

Relay 的客户端 API 与 EasyRVC 基本一致：

```text
POST /api/convert
POST /api/separate
POST /api/tts
GET  /api/jobs/{id}
GET  /api/jobs/{id}/audio
GET  /api/jobs/{id}/segments/{index}
GET  /api/jobs/{id}/stems/{name}
POST /api/jobs/{id}/cancel
GET  /api/system
GET  /api/models
GET  /api/history
GET  /api/stats
```

认证：

```http
Authorization: Bearer relay_xxx
```

示例：

```powershell
curl.exe -H "Authorization: Bearer relay_xxx" `
  -F "file=@song.mp3" -F "model_id=feiyu" -F "device=gpu" `
  https://relay.example.com/api/convert
```

Agent 端接口（只给本地 agent 使用）：

```text
POST /agent/register
GET  /agent/poll?wait=20
GET  /agent/jobs/{id}/input
POST /agent/jobs/{id}/heartbeat
POST /agent/jobs/{id}/progress
POST /agent/jobs/{id}/complete
POST /agent/jobs/{id}/fail
```

### 4. 断线与取消

- Agent 每 20 秒上报一次心跳，下载输入/推理/上传结果期间都在上报；
- 超过 `RELAY_AGENT_STALE_S`（默认 120 秒）没有心跳，`claimed` 和 `running` 的任务都会重新排队；
- 任务被重新分配后，原 Agent 的进度/完成请求收到 409，本地任务会被取消；
- 客户端 `POST /api/jobs/{id}/cancel` 后，Agent 的后续完成请求会被拒绝；
- Relay 默认单 Agent 语义；多个 Agent 也可以部署，任务由先领取者处理。

### 5. 安全

- 公网必须使用 HTTPS；
- `RELAY_API_KEYS` 和 `RELAY_AGENT_TOKEN` 不要提交到 Git；
- Relay 的客户端密钥目前来自环境变量，适合个人/小团队；需要多用户配额时可在 Relay 前再加一层网关；
- 本地 EasyRVC 可以继续保持 `EASYRVC_PUBLIC=0`，只监听 `127.0.0.1`；
- 公网 EasyRVC 模式请设置强密码，并优先使用 API 密钥而不是共享管理员密码。

---

## 配置速查

| 变量 | 作用 |
|---|---|
| `EASYRVC_PUBLIC=1` | 开启 EasyRVC 登录/密钥 |
| `EASYRVC_ADMIN_PASSWORD` | 管理员密码 |
| `EASYRVC_COOKIE_SECURE` | `auto` / `1` / `0` |
| `EASYRVC_SESSION_HOURS` | 浏览器会话有效期 |
| `RELAY_API_KEYS` | Relay 客户端密钥，逗号分隔 |
| `RELAY_AGENT_TOKEN` | Agent 注册/领取任务令牌 |
| `RELAY_PUBLIC_URL` | Relay 对外 URL |
| `RELAY_DATA` | Relay SQLite 和文件目录 |
| `RELAY_MAX_RESULT_MB` | Agent 回传结果上限，默认 400 |
| `RELAY_AGENT_STALE_S` | 心跳超时后任务重新排队，默认 120 |
| `RELAY_URL` | Agent 连接的 Relay URL |
| `EASYRVC_URL` | 本地 EasyRVC URL |
| `EASYRVC_API_KEY` | 本地 EasyRVC 也开公网模式时 Agent 使用的密钥 |

更完整的示例见 [remote.env.example](remote.env.example)。
