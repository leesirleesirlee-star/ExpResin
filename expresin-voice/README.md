# ExpResin Voice Lab（StepAudio Realtime PoC）

独立的实时语音验证服务。它**不替换**现有首页，也不复制实验业务逻辑：

- `StepAudio 3 Realtime`：实时语音、服务端 VAD、打断、实时字幕；
- `FastAPI /messages`：沿用现有 DeepSeek 字段抽取、单位校验和草稿保存；
- `FastAPI /reason`：按需 DeepSeek 科研推理，不修改实验字段；
- 本地 WebSocket 桥：保护 StepFun API Key，执行三个业务工具；
- `Vue /voice-lab`：独立验证页，玻璃语音球、字幕和实验草稿同步。

## 当前模型与费用

- 限免预览：`stepaudio-3-realtime-preview`，官方限免至 **2026-11-23 12:00（北京时间）**。
- 正式模型：`stepaudio-3-realtime`，自 **2026-11-23 12:00** 起 **0.65 元/会话分钟**（约 39 元/小时）。
- 用户说话和 Agent 说话的时间都计入；按秒计费，不足 1 秒按 1 秒。
- 会话最长 30 分钟；本桥默认在浏览器端断开时立即关闭上游会话。

## 目录

```text
expresin-voice/
├─ stepfun_server.py  # StepAudio WebSocket 桥、票据、VAD、工具调用、字幕转发
├─ portal_client.py   # 桥访问 Portal API 的窄客户端
├─ tests/             # StepFun 协议/票据/工具测试
├─ agent.py           # 旧 LiveKit + Grok Voice Agent（回滚参考，不参与 StepAudio）
├─ token_server.py    # 旧 LiveKit 令牌桥（回滚参考）
├─ requirements.txt
└─ .env.example
```

## 环境

- Python **3.12**
- 已安装 `expresin-voice/.venv`
- 仓库根目录 `.env` 已有 ExpResin/DeepSeek 配置
- StepFun 开放平台账号、实名认证和余额

把 `expresin-voice/.env.example` 中的 `STEPFUN_API_KEY` 写入仓库根目录 `.env`。
不要把真实密钥写进前端 `VITE_*` 变量或提交到 Git。

## 启动

### 1. Portal 后端

```powershell
python -m uvicorn server.app:app --app-dir expresin-pipeline --port 8000
```

### 2. StepAudio 桥

```powershell
.\expresin-voice\.venv\Scripts\python.exe -m uvicorn stepfun_server:app --app-dir expresin-voice --host 127.0.0.1 --port 8010
```

### 3. Portal 前端

```powershell
cd expresin-portal
& "<Node 目录>\npm.cmd" install
& "<Node 目录>\npm.cmd" run dev
```

登录后打开：

```text
http://127.0.0.1:5173/#/voice-lab
```

## 浏览器到 StepFun 的实际链路

```text
浏览器麦克风
  → 24 kHz PCM16 / 512~1024 帧
  → ws://127.0.0.1:8010/api/voice/stream（一次性票据）
  → stepfun_server
  → wss://api.stepfun.com/v1/realtime
  → StepAudio audio delta
  → 浏览器 Web Audio 播放 / 字幕 / 打断
```

浏览器不能给 WebSocket 设置 `Authorization` 头，因此：

1. 前端用登录态 `POST /api/voice/session` 换取一次性票据；
2. 票据默认 120 秒过期，只能使用一次；
3. 桥用服务端 `STEPFUN_API_KEY` 连接上游；
4. 前端永远拿不到 StepFun Key。

## 工具调用

StepAudio 可以在同一轮语音中调用以下函数：

| 工具 | 作用 | 边界 |
| --- | --- | --- |
| `get_experiment_status` | 读取草稿、已填字段和缺失字段 | 只读 |
| `record_experiment_details` | 把用户原话交给 `/messages` 抽取 | 不直接写数据库 |
| `ask_deepseek` | 调用 `/reason` 做复杂科研分析 | 不修改字段 |

最终创建实验仍必须由用户在页面点击确认。语音模型没有 `confirm` 工具。

## 延迟

桥会在每轮第一次 `response.audio.delta` 时计算：

- `first_audio_ms`：用户语音结束或文本提交后，到第一段模型音频的时间；
- `response_ms`：`response.created` 到第一段音频的时间。

结果同时写入日志并推送到页面右侧 `FIRST AUDIO`。这比用“感觉延迟”更可靠。

## 播放语速

### 播放与麦克风调度

语音播放期间前端会暂时门控麦克风上行，避免扬声器回声被 StepAudio 的 server VAD 误判为用户插话。此时点击麦克风按钮会显示「打断回答」，先取消当前 response 再开放麦克风；回答结束且播放队列清空后自动恢复聆听。

服务端同时保留三层保护：

- 播放中的 `speech_started` 先标记为疑似回声，短于 `STEPFUN_MIN_SPEECH_MS` 的轮次不进入 `thinking`；
- 取消 response 后的晚到 `response.audio.delta` 直接丢弃；
- `response.done` 的 cancelled/failed 统一回到 `listening`，并根据 response id 忽略旧 response 的晚到事件。

前端播放器默认使用 `1.25x` 语速，代码位于
`expresin-portal/src/data/stepfunRealtime.js` 的 `PLAYBACK_RATE`。

播放端使用 WSOLA 波形相似搜索与 Hann 交叠，只压缩时间轴，不改变音调。
修改语速后需要刷新页面或重新连接语音会话。

## 限免结束后的切换

只需要改仓库根 `.env`：

```text
STEPFUN_MODEL=stepaudio-3-realtime
```

不要改代码。若正式模型名称在平台上发生变化，以开放平台模型列表和计费页为准。

## 验证

```powershell
.\expresin-voice\.venv\Scripts\python.exe -m unittest discover -s expresin-voice\tests -v
cd expresin-portal
& "<Node 目录>\npm.cmd" run build
```

没有 `STEPFUN_API_KEY` 时：

- `/api/voice/status` 返回 `configured:false` 和 `missing_env:["STEPFUN_API_KEY"]`；
- 语音页仍可查看玻璃球和动效预览，但不能建立真实语音会话。

## 旧链路

`agent.py` 和 `token_server.py` 是之前的 LiveKit + Grok Voice 实现，保留用于回滚参考；StepAudio 模式不需要 LiveKit，也不需要 xAI Key。
