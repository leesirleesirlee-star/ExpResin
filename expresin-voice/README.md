# ExpResin Voice Lab（实时语音桥）

实时语音网关（默认端口 8010）。它不复制实验业务逻辑，只负责把浏览器的
麦克风与播放接到上游实时语音服务，并把「当前页面」的上下文和业务工具注入
会话：

- 上游：豆包 Seeduplex 全双工实时对话（`doubao_server.py`）；
- 票据：登录态换一次性 ticket，浏览器永远拿不到上游 Key；
- 页面意识：`pages.py` 为每个页面提供画像、表单状态与工具白名单；
- 业务工具：读取草稿进度、把原话写进表单、科研推理、跳页；
- `Vue /jarvis` 与小语音球共用同一套玻璃球、字幕和会话状态。

## 上游与计费

- 默认上游：豆包 Seeduplex 实时对话（`DOUBAO_WS_URL`，
  默认 `wss://openspeech.bytedance.com/api/v3/duplex/realtime/dialogue`）。
- 音频约定：上行 16 kHz 单声道 PCM16、20 ms 帧；下行 24 kHz PCM16。
- 计费以火山引擎控制台的模型与套餐为准；会话在浏览器断开时立即关闭。
- `stepfun_server.py`（StepAudio）保留回滚：限免已于 2026-11-23 12:00 结束，
  正式模型按会话分钟计费，非必要不启用。

## 目录

```text
expresin-voice/
├─ doubao_server.py   # 豆包 Seeduplex 桥：票据、VAD、字幕、工具、跳页（默认）
├─ pages.py           # 页面画像、提示词拼装、工具裁剪、open_page
├─ portal_client.py   # 桥访问 Portal API 的窄客户端
├─ stepfun_server.py  # StepAudio 桥（回滚保留，前端协议一致）
├─ tests/             # 票据、页面画像、工具测试
├─ agent.py           # 旧 LiveKit + Grok Voice Agent（回滚参考）
├─ token_server.py    # 旧 LiveKit 令牌桥（回滚参考）
├─ requirements.txt
└─ .env.example
```

## 环境

- Python **3.12**
- 已安装 `expresin-voice/.venv`
- 仓库根目录 `.env` 已有 ExpResin/DeepSeek 配置
- 火山引擎语音服务账号与 `DOUBAO_API_KEY`（回滚时才需要 `STEPFUN_API_KEY`）

把 `DOUBAO_API_KEY` 写入仓库根目录 `.env`。
不要把真实密钥写进前端 `VITE_*` 变量或提交到 Git。

## 启动

### 1. Portal 后端

```powershell
python -m uvicorn server.app:app --app-dir expresin-pipeline --port 8000
```

### 2. 语音桥（豆包）

```powershell
cd expresin-voice
.\.venv\Scripts\python.exe doubao_server.py
```

### 3. Portal 前端

```powershell
cd expresin-portal
& "<Node 目录>\npm.cmd" install
& "<Node 目录>\npm.cmd" run dev
```

登录后打开：

```text
http://127.0.0.1:5173/#/jarvis
```

## 浏览器到上游的实际链路

```text
浏览器麦克风
  → 16 kHz PCM16 / 20 ms 帧
  → ws://127.0.0.1:8010/api/voice/stream（一次性票据 + 当前页面）
  → doubao_server（页面画像 + 工具白名单 + 上游连接）
  → wss://openspeech.bytedance.com/api/v3/duplex/realtime/dialogue
  → 24 kHz PCM 下行
  → 浏览器 Web Audio 播放 / 字幕 / 打断
```

浏览器不能给 WebSocket 设置 `Authorization` 头，因此：

1. 前端用登录态 `POST /api/voice/session` 换取一次性票据，并带上当前页面；
2. 票据默认 120 秒过期，只能使用一次；
3. 桥用服务端 `DOUBAO_API_KEY` 连接上游；
4. 前端永远拿不到上游 Key。

上游域名会轮询解析到十几个地址，其中少数会丢弃 TCP 握手。桥会并发探测
候选地址（每个 1.5 秒）、缓存可达地址 120 秒，并把 TCP 目标钉到该 IP；
Host 头与 TLS SNI 仍然是原域名，因此鉴权与证书不受影响。连接失败会在
页面以 toast 明示，而不是静默无响应。

## 工具调用

桥会按当前页面裁剪工具清单：

| 工具 | 作用 | 边界 |
| --- | --- | --- |
| `get_experiment_status` | 读取草稿、已填字段和缺失字段 | 只读 |
| `record_experiment_details` | 把用户原话交给 `/messages` 抽取并写入草稿 | 不直接写数据库 |
| `ask_deepseek` | 调用 `/reason` 做复杂科研分析 | 不修改字段 |
| `open_page` | 按页面画像跳转（可带 `?session=<id>`） | 只跳已登记页面 |

页面能力决定工具是否出现：识别页、档案页没有 `record_experiment_details`；
所有页面都有 `ask_deepseek` 与 `open_page`。最终创建实验仍必须由用户在页面
点击确认，语音模型没有 `confirm` 工具。

## 键盘输入

豆包全双工只在「听到声音」时触发回答：往上行发送 `response.create` 这类文本
触发事件，上游会直接返回 `4500000 Bad Request`（`unknown event name`，已实测）。
所以小语音球输入框里的打字提问由桥自己跑一轮对话：

1. 用同一个页面画像（`pages.build_instructions`）与同一份按页裁剪的工具清单；
2. 调用 DeepSeek（`.env` 的 `DEEPSEEK_BASE_URL`、`DEEPSEEK_MODEL_FLASH`，
   缺失时退回 `DEEPSEEK_MODEL_PRO`），工具声明从豆包的扁平结构转成 OpenAI 结构；
3. 模型要工具就执行 `_execute_tool`（与语音完全同一套），最多 4 轮，
   跳页同样会推出 `navigate` 事件并刷新上游 `session.update`；
4. 最终答复控制在三句以内，走字幕 `caption`、注入语音上下文，并由豆包 TTS 朗读。

没有 `DEEPSEEK_API_KEY` 时退回 `/portal/assistant/sessions/{id}/reason`：
打字仍能回答，但没有页面工具，也就不能跳页或写表单。

## 延迟

桥会在每轮第一段模型音频到达时计算：

- `first_audio_ms`：用户语音结束或文本提交后，到第一段模型音频的时间；
- `response_ms`：本轮开始到第一段音频的时间。

结果同时写入日志并推送到页面右侧 `FIRST AUDIO`。这比用“感觉延迟”更可靠。

## 播放语速与打断

### 打断（barge-in）

优先使用豆包原生协议；当前账号的 1.2 实测显示 ASR 首字事件可能晚于旧 TTS
结束，因此额外保留桥端 PCM 快速兜底。两个版本的状态机不能混用：

- **Seeduplex 1.2.6.1（当前默认）**：快速路径直接分析浏览器经过 AEC 后上行的
  PCM；连续 4 个有效人声帧（约 80–100ms）就发送 `audio_clear + response.cancel`，
  不等 ASR。`conversation.item.input_audio_transcription.started` 仍作为第二道
  原生兜底，到达时立即清队列，但不再重复取消。阈值由 `DOUBAO_PCM_BARGE_RMS`
  （默认 520）、`DOUBAO_PCM_BARGE_FRAMES`（默认 4）控制；可用
  `DOUBAO_PCM_BARGE_IN=0` 关闭。日志会输出 `pcm barge-in` 及周期性 RMS/阈值。
- **Seed-Realtime 1.3.0.0（账号开通后可选）**：只由 `response.created`、
  `response.canceled`、`response.done` 驱动播放状态；ASR 事件只用于字幕。
  用户开口时服务端主动下发 `response.canceled`，桥立即清空播放队列。
  官方已废弃上行 `response.cancel`，所以该模式下手动停播也只清理本地与桥内队列。

启用 1.3 需要同时配置：

```dotenv
DOUBAO_WS_URL=wss://openspeech.bytedance.com/api/v3/realtime
DOUBAO_MODEL=1.3.0.0
```

该链路需要账号具备 `volc.speech.realtime` 资源权限；否则会握手返回 HTTP 403 /
`45000030 requested resource not granted`，此时继续使用默认 1.2.6.1。

两条链路都使用 response id 隔离：`audio` / `audio_clear` / `state` 带当前轮次 id，
被打断轮次的晚到音频直接丢弃；客户端只在新一条 `state=speaking` 时重新打开
接收开关，任何音频包都不能自行恢复播放。

StepFun 回滚链路同样按 response id 隔离；服务端在检测到持续人声
（`STEPFUN_BARGE_DEBOUNCE_MS`，默认 260ms）后主动清队列并取消 response，
不再等 `speech_stopped`（server_vad 判停有 600ms，等它一句话已经播完了）。

### 播放与麦克风调度

全双工（豆包）不门控麦克风上行，用户可以随时插话；半双工（StepFun 回滚）
在播放期间暂时门控上行，避免 server VAD 把扬声器回声当成插话。

### 播放器

播放从「主线程逐段 `AudioBufferSourceNode.start()`」改成 **AudioWorklet 环形缓冲**：
PCM 队列在音频线程消费，路由切换 / WebGL 初始化 / GC 造成的主线程抖动
不会再直接变成断音。AudioWorklet 不可用时自动回退到旧的调度器。

- 1x 语速直通（豆包把语速放在服务端），只有本地变速才走 WSOLA；
- 打断时 18ms 淡出，避免硬切爆音；
- 打断后 UI 立即回到 `listening`，不等桥回包。

前端默认 `1.25x` 语速见 `expresin-portal/src/data/stepfunRealtime.js`
的 `PLAYBACK_RATE`；播放端用 WSOLA 波形相似搜索与 Hann 交叠，只压缩时间轴，
不改变音调。修改语速后需要刷新页面或重新连接语音会话。

### 跳页交接

- 明确命令（“带我去/打开/跳到某页”）在 ASR 终稿到达时由 `pages.detect_navigation_intent`
  直接兜底跳转，不依赖模型首轮是否真的发出 `open_page`；普通问句和否定句不触发，
  2.5s 内的重复导航事件只发一次；
- `session.update` 按官方 demo 显式携带 `session.id`，日志同时打印页面与工具数；
- 页面切换只更新语音桥的页面上下文，不重建 WebSocket / AudioContext / 麦克风；
- 页面提示词与工具更新（`session.update`）如果遇到正在播报，会挂起到本轮
  `response.done` 后再推给上游，避免中途重配造成一次可听见的停顿；
- 前端对同一次跳页的重复 `page` 上报做 1.2s 去重；
- 小语音球的 WebGL 初始化延后到路由过渡后的空闲帧，不和语音抢主线程。


## 桥的选择与回滚

默认启动 `doubao_server.py`。需要回滚到 StepAudio 时，保持端口不变，改启动：

```powershell
.\.venv\Scripts\python.exe -m uvicorn stepfun_server:app --app-dir . --host 127.0.0.1 --port 8010
```

两个桥对前端暴露同一套 JSON 协议与同一套页面画像，切换不需要改前端。

## 验证

```powershell
.\expresin-voice\.venv\Scripts\python.exe -m unittest discover -s expresin-voice\tests -v
cd expresin-portal
& "<Node 目录>\npm.cmd" run build
```

没有 `DOUBAO_API_KEY` 时：

- `/api/voice/status` 返回 `configured:false` 和 `missing_env:["DOUBAO_API_KEY"]`；
- 语音页仍可查看玻璃球和动效预览，但不能建立真实语音会话。

## 旧链路

`agent.py` 和 `token_server.py` 是更早的 LiveKit + Grok Voice 实现，保留用于
回滚参考；当前语音链路不需要 LiveKit，也不需要 xAI Key。
