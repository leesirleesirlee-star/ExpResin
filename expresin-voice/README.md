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

## 播放语速

### 播放与麦克风调度

语音播放期间前端会暂时门控麦克风上行，避免扬声器回声被上游 server VAD
误判为用户插话。此时点击麦克风按钮会显示「打断回答」，先取消当前 response
再开放麦克风；回答结束且播放队列清空后自动恢复聆听。

服务端同时保留三层保护：

- 播放中的 `speech_started` 先标记为疑似回声，过短的轮次不进入 `thinking`；
- 取消 response 后的晚到音频包直接丢弃；
- 本轮结束的 cancelled/failed 统一回到 `listening`，并按 response id
  忽略旧 response 的晚到事件。

前端播放器默认使用 `1.25x` 语速，代码位于
`expresin-portal/src/data/stepfunRealtime.js` 的 `PLAYBACK_RATE`。
播放端使用 WSOLA 波形相似搜索与 Hann 交叠，只压缩时间轴，不改变音调。
修改语速后需要刷新页面或重新连接语音会话。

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
