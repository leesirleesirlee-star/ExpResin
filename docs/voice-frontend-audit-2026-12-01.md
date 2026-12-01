# ExpResin 前端 + 语音链路审查（2026-12-01）

> 范围：`expresin-portal/src`（路由 / 页面 / 语音组件 / 数据层）、`expresin-voice`（doubao 桥、stepfun 桥、portal client、pages）。
> 目标：解释「切换过程中和对话过程中经常断连」的真实成因，并给出按优先级排序的修复与升级点。
> 结论均来自当前代码阅读；标注「待实测」的条目需要在真机浏览器里复现确认。

---

## 0. 先看结论

### 0.1 为什么之前做了升级，还是会断

上一轮升级解决的是**功能闭环**：语音会话全局化、跨页字幕、音色统一、页面画像、打字走语音链路。这些都对。

但这次审查发现，真正决定「稳不稳」的两件事没有做：

1. **连接生命周期没有状态机。** 后端桥、前端 runtime、页面组件三层各自持有「关闭」的权力，谁都可以单方面断掉连接，且没有「断开后自动恢复」的路径。
2. **协议没有区分「增量」和「全量」。** 上游发的是 delta，前端把它当完整文本覆盖，所以字幕会闪、会只剩最后几个字，用户读作「对话断了」。

再加上一个被忽略的字段：`/api/voice/session` 没有返回 `provider`，导致豆包本来可以走服务端变速，实际却在前端主线程做 WSOLA 时间伸缩。这是「切换页面时语音卡一下」和「语速设置不准」的直接原因。

### 0.2 断连的三个主因（按影响排序）

| # | 主因 | 现象 | 证据 |
|---|---|---|---|
| 1 | 豆包桥 `run()` 用 `asyncio.gather` 等两个 reader 都结束；上游断开时浏览器 WS 不会关闭 | 用户说一句话没反应，过一会才收到 1011；空闲久了必断 | `doubao_server.py` L363-L379 |
| 2 | 上游 WebSocket `ping_interval=None`，浏览器侧也没有心跳 | 静置 30–60 秒后连接被中间设备回收 | `doubao_server.py` L1513-L1519 |
| 3 | 前端 `onClose` 只把状态设成 idle，没有自动重连 | 断一次就得手动重开，用户感知为「经常断」 | `stepfunRealtime.js` L894-L903、`voiceRuntime.js` L239-L244 |

对照证据：同仓库的 legacy 桥 `stepfun_server.py` L504-L517 已经用了 `asyncio.wait(FIRST_COMPLETED)` + 取消另一个任务，L1417-L1418 也开了 `ping_interval=20 / ping_timeout=20`。**豆包桥在这两点上比 legacy 实现退化了。**

### 0.3 对话「卡住」的三个主因

| # | 主因 | 现象 | 证据 |
|---|---|---|---|
| 1 | 工具调用期间不发 `thinking`，`response.created` 直接发 `speaking` | 问复杂问题后 30–75 秒一直显示「正在说」，实际没声音，用户以为断连 | `doubao_server.py` L908-L920、L1119-L1154 |
| 2 | 增量字幕被当完整文本覆盖 | 说话时字幕只闪最后几个字；回复流式时字幕跳变 | `doubao_server.py` L941-L951、L984-L1004；`VoiceLabView.vue` L290-L308；`FloatingVoiceOrb.vue` L700-L720 |
| 3 | 小球的 20 秒回复超时小于后端 45/75 秒的工具链 | 20 秒先报「没有收到回复」，真正的回复回来时已经认领不到气泡 | `FloatingVoiceOrb.vue` L48、L530-L541；`doubao_server.py` L725、L157 |

---

## 1. P0：断连类

### 1.1 桥的 `run()` 在上游断开时不会结束

**证据**：`expresin-voice/doubao_server.py` L363-L379

```python
await asyncio.gather(self._read_browser(), self._read_upstream())
```

`_read_upstream` 在 `ConnectionClosed` 后 `finally: self.closed = True` 并返回；`_read_browser` 仍阻塞在 `await self.ws.receive_text()`。`gather` 默认等两个都完成，所以 `bridge.run()` 不返回，`voice_stream` 也不会 `close` 浏览器 WS。

**后果**：
- 浏览器侧 `ws.readyState` 仍是 OPEN，`StepFunRealtimeClient.ready` 仍是 true，`isLive()` 仍返回 true。
- 用户说话 → 音频仍被接收 → `_send` 到已关闭的上游抛异常 → `_read_browser` 异常退出 → `run()` 才抛 → `voice_stream` 捕获后 `close(1011)`。
- 用户看到的就是「说了一句没反应，然后提示连接已断开」。

**修法**（直接照 legacy 桥的结构抄）：

```python
tasks = [
    asyncio.create_task(self._read_browser(), name="doubao-browser"),
    asyncio.create_task(self._read_upstream(), name="doubao-upstream"),
]
done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
for task in pending:
    task.cancel()
await asyncio.gather(*pending, return_exceptions=True)
# 上游断开时主动关浏览器，让前端立刻进入重连，而不是等下一次发送失败
await self._ui({"type": "error", "message": "语音上游连接已断开，正在恢复"})
await self.ws.close(code=1012)
```

**收益**：从「静默僵死等到下一次说话」变成「1 秒内进入前端重连」，这是断连体验最大的一刀。

---

### 1.2 上游没有保活，浏览器 ↔ 桥也没有心跳

**证据**：`doubao_server.py` L1513-L1519

```python
async with websocket_connect(
    DOUBAO_WS_URL,
    ...
    ping_interval=None,   # ← 关掉了 websockets 自带的 ping
) as upstream:
```

`stepfun_server.py` L1417-L1418 是 `ping_interval=20, ping_timeout=20`。

**后果**：语音对话经常有 30 秒以上的静默（用户思考、看表单、工具调用）。NAT / 网关 / 上游空闲回收会直接掐连接。前端没有心跳，无法在「半开连接」时发现问题。

**修法**：
1. 上游恢复 `ping_interval=20, ping_timeout=20`（先确认豆包是否支持标准 ping；不支持则用应用层心跳）。
2. 浏览器 ↔ 桥增加应用层心跳：前端每 15s 发 `{"type":"ping"}`，桥回 `{"type":"pong"}`；前端 10s 没收到 pong 就主动 `close()` 并进入重连。
3. 若上游确实不支持 ping，桥每 20s 发一个合法的空 `input_audio_buffer.append`（静音帧）保活，避免空闲回收。

**收益**：消灭「放着不动就断」这类最容易被用户归因为「这功能不稳定」的问题。

---

### 1.3 前端没有自动重连

**证据**：
- `stepfunRealtime.js` L894-L903：`_handleClose` 只 `onClose` + `_dispose()`。
- `voiceRuntime.js` L239-L244：`onClose` 只把 `status = 'idle'`、`micOn = false`，然后 `fan('onClose')`。

**后果**：任何一次网络抖动、上游重启、票据过期，都会让用户回到「点麦克风重新开始」。而 `open()` 又要走两次 Portal HTTP + 上游探测，体感就是「断了很久」。

**修法**：在 `voiceRuntime` 里加一个受控的重连状态机：

```js
let generation = 0
let retryTimer = 0
let retryDelay = 800

function scheduleReconnect(reason, { reauth = false } = {}) {
  if (handoff || disposed || retryTimer) return
  voiceRuntime.status = 'reconnecting'
  retryTimer = window.setTimeout(async () => {
    retryTimer = 0
    try {
      // 4401：ticket 一次性，必须重新 POST /api/voice/session
      await open({ sessionId: voiceRuntime.sessionId, page: lastRequest.page, autoMic: voiceRuntime.micOn })
      retryDelay = 800
    } catch {
      retryDelay = Math.min(retryDelay * 1.8, 8000)
      scheduleReconnect(reason, { reauth })
    }
  }, retryDelay)
}
```

要点：
- 重连必须重新拿 ticket（`consume_ticket` 是一次性的）。
- 要区分「用户主动 close」和「意外 close」；`explicitClose` 已经存在，直接复用。
- 重连期间 UI 显示「正在恢复语音…」，不要直接显示「连接中断」。
- 连续失败 3 次再提示用户，并给出「改用键盘」的出口。

**收益**：把「断连 = 会话结束」改成「断连 = 短暂降级」。

---

### 1.4 `close()` 不取消正在进行的 `connecting`

**证据**：`voiceRuntime.js` L189-L283（`connecting` Promise）与 L348-L362（`close()`）。

`close()` 只清 `client`、状态和音色，没有把 `connecting` 置空，也没有让正在 `await instance.connect()` 的流程中止。典型场景：

1. 用户在 `/setup` 点麦克风，`open()` 开始连接（Portal 校验 + 上游探测，可能 2–20 秒）。
2. 用户立刻切到 `/admin`，`App.vue` 的 watch 调 `closeVoiceRuntime()`。
3. `connecting` 完成后仍然执行 `client = instance`，并 `startMic()`。
4. 结果：用户已经离开语音页面，麦克风却在后台采集；`voiceRuntime.status` 被重新写成 `live`。

**修法**：给每次 `open()` 分配 `generation`，`close()` 递增；连接完成后检查 `generation` 是否仍匹配，不匹配就关闭新实例并返回。

```js
let generation = 0
export function close() {
  generation += 1
  // ... 现有清理
}
// open() 内
const mine = ++generation
const instance = new StepFunRealtimeClient(...)
await instance.connect(...)
if (mine !== generation) {
  instance.close()
  return null
}
```

同时 `close()` 要清 `voiceRuntime.pageId / provider / error`，避免下一次打开时短暂显示旧值。

**收益**：消灭「离开页面后麦克风还亮着」「回来后状态错乱」这一类幽灵问题。

---

### 1.5 从语音台手动跳到其它页面，必然断连

**证据**：`VoiceLabView.vue` L657-L669

```js
onBeforeUnmount(() => {
  unbindVoice?.()
  if (!isHandoff()) {
    closeVoice()
    client = null
  }
})
```

`markHandoff()` 只在 `handleVoiceNavigate()`（语音说「去新建实验」）里调用。用户用顶栏/左侧导航手动从 `/jarvis` 点到 `/setup`，`isHandoff()` 为 false，于是 `closeVoice()`。

**后果**：这正是用户说的「切换过程中经常断连」最直观的一条：语音台说得好好，手动切到新建实验页，语音就没了。而产品的目标是「全站可用的页面感知助手」，这个行为和目标矛盾。

**修法**：把生命周期收敛到 `App.vue` 的 `voiceRoutes` 判断，页面组件只解绑回调：

```js
onBeforeUnmount(() => {
  unbindVoice?.()
  unbindVoice = null
  client = null
  // 不再在这里 closeVoice()
})
```

`App.vue` 已经会在离开 `home/setup/recognize/archive/jarvis` 时关闭（L19-L25），这层才是唯一该决定「语音该不该活」的地方。如果担心用户手动离开语音台后麦克风继续采集，应该在 `App.vue` 的 voiceRoutes 之外关闭，而不是在页面卸载时关闭。

**收益**：`/jarvis ↔ /setup ↔ /recognize` 之间手动切换保持同一条连接和上下文。

---

### 1.6 隐藏小球会绕过 runtime 直接关闭共享连接

**证据**：`FloatingVoiceOrb.vue` L940-L953

```js
function hideOrb() {
  ...
  stopMic()
  try {
    voiceClient?.close()
  } catch { /* ignore */ }
  voiceClient = null
  voiceState.value = 'idle'
}
```

`voiceClient` 是 `getVoiceClient()` 拿到的同一个实例。`close()` 设置了 `explicitClose = true`，所以 `voiceRuntime.onClose` 不会触发，`voiceRuntime.status` 仍是 `live`、`micOn` 仍是 `true`。

**后果**：小球隐藏后，runtime 认为自己还活着；再打开时 `isLive()` 又是 false（因为 `client.ready === false`），于是重新 open。中间这段时间 `voiceRuntime.micOn`、`voiceRuntime.status` 都是错的，UI 和语音台会显示不一致。

**修法**：`hideOrb()` 调 `closeVoiceRuntime()`（从 `voiceRuntime.js` 导入），不要直接碰实例。隐藏小球本来就等于「用户主动结束语音」，这是一个语义明确的动作。

**收益**：状态单一来源，不再出现「显示在听但没连接」。

---

### 1.7 `ensureVoiceClient` 会在会话不匹配时复用旧连接

**证据**：`FloatingVoiceOrb.vue` L639-L665

```js
if (
  isVoiceLive() &&
  getVoiceClient() &&
  (!pageSessionId.value || pageSessionId.value === voiceRuntime.sessionId)
) { ... return voiceClient }

if (voiceClient?.ready) return voiceClient   // ← 这里没有比对 session
```

第二段分支在「全局 client 还活着，但当前页面的实验会话已经换了」时会直接返回旧 client，于是语音继续写上一份草稿。虽然后面 `open()` 内部有 session 比对，但这段代码根本不会走到 `open()`。

**修法**：删掉 `if (voiceClient?.ready) return voiceClient`，或者改成：

```js
if (voiceClient?.ready && (!pageSessionId.value || pageSessionId.value === voiceRuntime.sessionId)) {
  return voiceClient
}
```

**收益**：避免「语音说已填好，但左侧表单不动」这种最难排查的错位。

---

## 2. P0/P1：对话过程中「卡住 / 断」

### 2.1 工具调用期间没有 `thinking`，UI 停在 `speaking`

**证据**：
- `response.created` 一到就 `_state("speaking")`：`doubao_server.py` L908-L920。
- 工具调用 `_start_tool_call()` 没有先发 `thinking`：L1119-L1154。
- `_tool_ask_deepseek` 走 `portal.reason`，超时 75 秒：`portal_client.py` L149-L157。

**后果**：用户问「这个配方为什么起泡」，模型决定调用 `ask_deepseek`，桥已经发了 `speaking`，但接下来 30–75 秒没有任何音频。前端 `VoiceLabView` 的 orb 一直转「正在说」，小球也是；用户会认为语音断了，于是重复说话或直接关掉。

**修法**：
1. `_start_tool_call()` 一开始 `await self._state("thinking")`。
2. 前端把 `thinking` 当作合法状态；`thinking` 期间麦克风保持可用（用户可打断）。
3. 工具返回后，如果还要 TTS，再发 `speaking`。
4. 给工具调用加一个前端可见的「正在分析…」提示（`VoiceLabView` 已有 `delegations`，小球没有）。

**收益**：长任务从「像断了」变成「明确在思考」，这是感知层面最大的一处改善。

---

### 2.2 1.2 的 PCM 打断和 ASR 打断是双路径，容易自打断

**证据**：
- `_pcm_barge_detected()`：`doubao_server.py` L548-L587，阈值 `max(520, noise*4)`，连续 4 帧触发。
- `conversation.item.input_audio_transcription.started`：L921-L940，`response_active` 时直接 `_cancel_playback`。

当前默认 `DOUBAO_MODEL=1.2.6.1`，`DOUBAO_NATIVE_RESPONSE_EVENTS=False`，所以这两条路径**同时生效**。

**后果**：
- 外放/耳机漏音/环境噪声达到阈值，助手会说到一半自己停（用户感知为「它怎么不说了」）。
- ASR 已经能判断「用户真的开始说话」，PCM 只是更快但不准的兜底；两者都触发时会对同一个 response 取消两次，`audio_clear` 也会发两次，前端 `micGateUntil` 被反复压 280ms，打断后的开头几个字容易丢。
- 用户主动打断时，`_cancel_playback` 发 `audio_clear`；前端 `wasAssistantActive` 为 true，于是 `_micGateUntil = now + 280`，用户紧接着说的话开头被掐掉。

**修法**：
1. 1.2 下默认关闭 `DOUBAO_PCM_BARGE_IN`，以 ASR `started` 为主；只有 ASR 超过 400ms 还没到时，才允许 PCM 兜底（加一个 `last_asr_at` 时间窗）。
2. 打断后不要把 `micGateUntil` 压 280ms；用户主动打断的场景应该立刻放行麦克风（`wasAssistantActive` 只在「服务端回声导致的 audio_clear」时才压）。
3. 阈值从 520 提到 800–1000，并要求连续 6–8 帧，降低误触。
4. 把 `barge_speech_frames` 的重置逻辑和 ASR started 共享，避免两条路径互相打架。

**收益**：减少「助手自己停」和「打断后开头丢字」。

---

### 2.3 增量字幕被当完整文本覆盖

**证据**：
- 后端 `conversation.item.input_audio_transcription.delta` 发 `delta`：`doubao_server.py` L941-L951。
- 后端 `response.output_text.delta` 发 `delta`：L984-L994。
- 前端 `VoiceLabView.handleCaption`：L290-L308，`userInterim.value = clean`、`assistantInterim.value = clean`。
- 前端 `FloatingVoiceOrb.handleCaption`：L700-L720，`turn.text = clean`。

**后果**：上游每来一个 delta，前端就用「这一小段」覆盖整句。用户看到字幕不停跳，最后 `final` 才显示完整句。在快速对话里，这会被读成「字幕断了 / 它没听清」。

**修法**（推荐协议层解决，前端只做展示）：
1. 后端在 `caption` 里增加 `mode: "delta" | "final"`，或者保留 `delta` 字段名并在前端累加。
2. 前端维护 `interimBuffer`：`delta` 时 `buffer += text`；`final` 时用 `text` 覆盖并清空。
3. `VoiceLabView` 的 `assistantInterim` 和 `FloatingVoiceOrb` 的 `turn.text` 都按这个规则处理。
4. `voiceRuntime.onCaption` 的 `pushTranscript` 只在 final 调用（已经是这样），不要改。

**收益**：字幕从「抖动的碎片」变成「逐字增长」，这是对话流畅度最直接的体感提升。

---

### 2.4 20 秒回复超时 < 后端工具链 45/75 秒

**证据**：
- `FloatingVoiceOrb.vue` L48 `DIALOG_REPLY_TIMEOUT = 20000`；L530-L541 `armReplyTimeout`。
- `doubao_server.py` L725 `_chat_once` 超时 45 秒。
- `portal_client.py` L149-L157 `reason` 超时 75 秒。
- `_text_tool_loop` 最多 4 轮：L735-L779。

**后果**：打字问一个需要分析的问题，20 秒时小球先把气泡标成「没有收到回复」；后端 30–60 秒后真正返回 `caption`，`activeAssistantTurn()` 已经找不到 streaming 的 turn，回复被丢弃（但 `pushTranscript` 已经写进中栏）。用户看到「小球说没回复，中栏却出现了回复」。

**修法**：
1. 超时分级：普通文本 25 秒；一旦收到 `delegation`/`thinking` 事件，重置为 90 秒。
2. `armReplyTimeout` 在收到第一个 assistant `caption`（即使不是 final）时清除或续期。
3. 不要用固定 20 秒判定失败；失败文案改成「还在分析，可以继续等或换个问法」。

**收益**：消灭「假超时」和「回复错位」。

---

### 2.5 `_read_browser` 串行 await 网络，会堵住音频上行

**证据**：
- `_read_browser()` L450-L466 顺序 `await self._handle_browser(message)`。
- `page` 分支 L648-L650 → `_apply_page()` L468-L506 → `_switch_session()` L508-L523 → `portal.session_exists()`（15 秒超时）。
- `conversation.item.input_audio_transcription.completed` 分支 L952-L971 里 `await self._tool_open_page()`，也可能走网络。

**后果**：切页瞬间，前端发了 `page` 消息；桥在 `_read_browser` 里同步等 `session_exists` 最多 15 秒。这 15 秒内浏览器发来的 `audio` 消息全部排在后面，上行音频断流，ASR 收不到声音，用户感知就是「切页后说话没反应」。这正好对应「切换过程中经常断连」。

**修法**：
1. `_apply_page` 先立刻更新 `self.page` 和 UI `page_state`，把 `session_exists` + `_push_session_config` 放到独立 task（带 generation，避免旧 task 覆盖新页面）。
2. 音频分支永远不 `await` 网络；`_tool_open_page` 的意图兜底也放到 task 里，不要阻塞 ASR completed 的处理。
3. 给 `session_exists` 加更短超时（3 秒）和缓存，失败就保留旧会话，不要让页面切换等 15 秒。

**收益**：切页时音频上行不断流，这是「切换流畅」的关键。

---

### 2.6 `_flush_session_config` 依赖 `response.done`

**证据**：`doubao_server.py` L430-L435、L1095-L1110。

页面切换时如果 `response_active` 为 true，配置只挂起（`config_dirty = True`）；等 `response.done` 才推。如果上游丢了 `response.done`（或 `response.canceled` 与 `done` 竞争），配置永远不推。

**后果**：语音还在用上一页的提示词和工具，用户在新页面说「填到表单」，模型却说「这页没有表单」。

**修法**：
1. 页面切换后最多等 2 秒；超时就强制推一次 `session.update`（豆包 1.2 对中途 update 的容忍度需要实测）。
2. 或者维护一个 `configVersion`，在 `response.done` / `response.canceled` / 超时三条路径都检查一次。
3. 记录 `page_state` 的 `synced` 字段，前端在未同步时显示轻量提示。

**收益**：页面上下文和实际连接状态不再漂移。

---

### 2.7 「开始新对话」清空了前端记录，但后端上下文还在

**证据**：`VoiceLabView.beginConversation()` L459-L510 先 `clearTranscript()`，再 `openVoice()`；`voiceRuntime.open()` L178-L186 在 `isLive()` 且 session 相同时直接复用连接。

**后果**：用户点「开始」以为开了新会话，模型却还记得上一轮；说「刚才那个实验」会得到上一轮的答案。

**修法**：`beginConversation` 在已连接时必须 `closeVoice()` 后重新 `openVoice()`（或给后端发一个 `session.reset`）。不要复用连接却清空本地记录。

**收益**：语义一致，避免「它怎么还记得」。

---

### 2.8 重连链路太长，用户点麦后长时间无反馈

**证据**：
- `ensurePortalSession()`：`voiceRuntime.js` L128-L133，可能 `api.createSession`。
- `requestCredentials()`：L135-L165，POST `/api/voice/session`；后端再串行做 `/auth/me` + `/portal/assistant/sessions/{id}`（`doubao_server.py` L1382-L1402，15 秒超时）。
- `_pick_upstream_host()`：L1442-L1486，缓存过期时并行探测所有 IP，最长 1.5 秒。
- `connect()` 的 `READY_TIMEOUT_MS = 20000`，`open_timeout=12`。

**后果**：最坏路径 15s（Portal）+ 1.5s（探测）+ 12s（握手）≈ 28 秒。小球在 `connecting` 期间没有 loading 状态（`voiceState` 仍是 idle），用户点麦后看不到任何反馈，会重复点击或认为坏了。

**修法**：
1. 小球在 `connecting` 时进入 `thinking`/`busy` 视觉，麦克风按钮显示 spinner。
2. 语音桥启动时预热 `_pick_upstream_host` 缓存（后台探测，不等第一个用户）。
3. `requestCredentials` 的两次 Portal 校验可以并行（`/auth/me` 与 session 校验互不依赖），或缓存 60 秒。
4. 首次连接前先并行 `GET /api/voice/status`（已有）和 session 创建，减少串行。

**收益**：把「点麦后 20 秒没反应」压到 1–2 秒。

---

## 3. P1：流畅度与性能

### 3.1 `provider` 字段缺失，导致前端主线程 WSOLA + 双重变速

**证据**：
- `/api/voice/session` 返回体没有 `provider`：`doubao_server.py` L1419-L1430。
- 前端用它决定 `serverSpeed`：`voiceRuntime.js` L203。
- `StepFunRealtimeClient` 构造时 `serverSpeed` 为 false → `PCMPlayer(context, this.speed)`，`appendBase64` 里走 `stretcher.push()`：`stepfunRealtime.js` L333、L263-L288。
- 后端 `_session_payload` 仍然按 query 的 `speed` 设置服务端语速：`doubao_server.py` L282-L305、L1506-L1508。

**后果**：
1. 前端在主线程做 WSOLA（`PCMTimeStretcher`），每包 1024 点、带波形搜索，CPU 不低；路由切换/WebGL 编译时正好和它抢主线程，听感就是「切页卡一下」。
2. 语速双重生效：后端 1.25x + 前端 `voicePrefs.speed`。用户选 0.9x，实际约 1.125x；选 1.5x，实际约 1.875x。
3. `setSpeed()` 只改前端 stretcher（`stepfunRealtime.js` L579-L589 的 `serverSpeed` 分支永远进不去），后端语速不变。

**修法**：
1. 后端 `/api/voice/session` 返回 `"provider": "doubao"`；或者前端在 `onReady` 里用 `info.provider` 更新，并延迟创建 player 决定 `serverSpeed`。
2. `serverSpeed` 为 true 时，`setSpeed()` 发 `{"type":"speed"}` 给后端，前端 stretcher 固定 1x。
3. `serverSpeed` 为 false 时，后端不要设置 `output.speed`，只由前端控制，避免双重变速。

**收益**：这是「切换流畅度」和「语速正确性」的双重修复，性价比最高的一条。

---

### 3.2 AudioWorklet 播放队列没有上限

**证据**：`stepfunRealtime.js` L22-L60，`this.chunks.push(data.samples)`，只在 `clear` 时清空。

**后果**：如果主线程 postMessage 的速度持续高于音频线程消费（例如 TTS 突发、回声/网络抖动后补包），队列会越来越长，延迟累积，用户听到的回答越来越滞后，最后像「断连」或「它在自言自语」。

**修法**：
1. 在 worklet 里维护总采样数，超过 2 秒就丢最旧的 chunk（或整段 clear 并通知主线程）。
2. 主线程维护 `_queuedUntil`（已有），超过 1.5 秒时暂停接收或降速，给音频线程喘息。
3. 记录 `queueDepth` 到 metrics，便于定位。

**收益**：避免「越说越慢」的隐性延迟。

---

### 3.3 采集用 `createScriptProcessor`，在主线程回调

**证据**：`stepfunRealtime.js` L611-L619。

`createScriptProcessor` 已废弃，回调在主线程；路由过渡、WebGL 初始化、Vue 大量更新时会抖动。播放侧已经迁到 AudioWorklet（L16-L20 的注释也说明了原因），采集侧没有对称迁移。

**修法**：用 `AudioWorkletNode` 做采集，把 PCM 帧 `postMessage` 到主线程再 base64；或者用 `MediaStreamTrackProcessor`（Chrome）。至少把 `onaudioprocess` 里的 `bytesToBase64` 移到 worker/worklet。

**收益**：切页、动画、语音同时发生时，上行音频不丢帧。

---

### 3.4 `GlassOrbStage` 每帧写 6 个 DOM style

**证据**：`GlassOrbStage.vue` L362-L382 `syncPanel()`，在 `frame()` L384-L401 每帧调用。

```js
panel.style.left = `${rect.x}px`
panel.style.top = `${rect.y}px`
panel.style.width = `${rect.width}px`
panel.style.height = `${rect.height}px`
panel.style.opacity = String(opacity)
panel.style.visibility = opacity > 0.02 ? 'visible' : 'hidden'
panel.style.pointerEvents = opacity > 0.72 ? 'auto' : 'none'
```

即使值没变也每帧写，触发 style recalc；`left/top/width/height` 还是布局属性。全屏 orb 页面持续 60fps，这是白白的开销。

**修法**：
1. 缓存上一次的值，只有变化超过 0.5px 才写。
2. 用 `transform: translate3d()` + `width/height` 固定，避免布局属性。
3. `opacity/visibility/pointerEvents` 只在跨阈值时写。

**收益**：jarvis 页面的主线程负载下降，动画更稳。

---

### 3.5 多套 rAF 同时驱动

**证据**：
- `VoiceLabView.startAnalysisLoop()` 每 28ms 采样 `getLevels()`：L233-L258。
- `GlassOrbStage.frame()` 每帧 `renderer.render()` + `syncPanel()`：L384-L401。
- `FloatingVoiceOrb.frame()` 每帧 `getLevels()` + `renderer.render()`：L296-L312。

`getLevels()` 内部会做两次 `getFloatTimeDomainData`（输入/输出）和 `_canRouteMic()` 判断（`stepfunRealtime.js` L749-L754）。

**修法**：
1. 由一个 `VoiceVisualDriver` 统一采样，30fps 足够；把电平值通过 prop 传给 orb/stage。
2. `document.hidden` 或 `prefers-reduced-motion` 时降到 0–15fps。
3. `getLevels()` 的结果缓存 16ms，避免同一帧多个组件重复读 analyser。

**收益**：语音页面和普通页面切换时不再互相抢帧。

---

### 3.6 jarvis 页的 WebGL 初始化没有延后

**证据**：`FloatingVoiceOrb.scheduleRendererInit()` L314-L350 已经用 `requestIdleCallback` 延后；`VoiceLabView` 的 `GlassOrbStage.init()` L426-L449 在 `onMounted` 直接执行。

**后果**：进入 `/jarvis` 时，路由过渡（新旧页并存）和全屏 WebGL 编译同时发生，首帧掉帧；如果此时语音正在播报，主线程卡顿会让播放队列变浅。

**修法**：`GlassOrbStage` 也走 `requestIdleCallback`，或在 `onMounted` 后 `await nextTick()` + `requestAnimationFrame` 两帧再 init；`jarvis` 页复用一个全局 renderer 更彻底，但成本高，先做延后。

**收益**：进入语音台的过渡更顺，首句不卡。

---

### 3.7 音色切换/重连没有反馈

**证据**：`FloatingVoiceOrb.chooseVoice()` L802-L830 有 `voiceBusy`，但按钮只 `:disabled`，球体本身没有状态变化；`reconnect` 期间 `voiceState` 不变。

**修法**：`voiceBusy` 时把 `voiceState` 设为 `thinking`/`busy`，并在面板上显示「正在切换…」；失败回滚时给 toast（已有）。

**收益**：减少重复点击和「点了没反应」的误判。

---

## 4. P1：正确性与数据

### 4.1 无表单页首次开麦会创建空实验草稿

**证据**：
- `voiceRuntime.ensurePortalSession()` L128-L133：没有 session 就 `api.createSession({ template_id: 'expresin_template_v1', project_id: 'DEMO' })`。
- `FloatingVoiceOrb.ensureHttpSession()` L589-L603 同样。
- `home` 页 `PAGE_CATALOG.home` 没有 `sessionId`，`hasForm: false`。

**后果**：用户在首页点一次麦克风，后端就多一份空草稿；多次点击会累积。这会污染「未完成草稿」列表，也让语音写入目标变得模糊。

**修法**：
1. 允许「无实验会话」的语音连接：`/api/voice/session` 的 `session_id` 改为可选；没有会话时只开放 `open_page` / `ask_deepseek`，不开放 `record_experiment_details` / `get_experiment_status`。
2. 或者首页复用「最近一份未完成草稿」，并在 UI 上标明「当前在草稿 X」。
3. 不要用 `DEMO` 项目静默创建。

**收益**：数据干净，语音行为和页面能力一致。

---

### 4.2 `requestCredentials` 里的 voice/speed 后端不读

**证据**：`voiceRuntime.js` L139-L147 把 `voice/speed` 放在 body；`VoiceSessionIn` 只有 `session_id/page`（`doubao_server.py` L117-L120）；真正的 voice/speed 从 WS query 读（L1501-L1508）。

**后果**：现在靠前端在 `wsUrl` 上补 query 才生效；body 里的字段是死参数，容易让后续维护者误判。

**修法**：删除 body 里的 voice/speed，或者让后端正式支持并从 body 读；二选一，不要留两套。

**收益**：减少「改了不生效」的排查成本。

---

### 4.3 `sendPage` 的 1.2 秒去重会丢快速 A→B→A

**证据**：`voiceRuntime.js` L287-L303。

```js
const key = `${page?.id || ''}|${page?.path || ''}|${sessionId || ''}`
if (key === lastPageKey && now - lastPageAt < 1200) return true
```

用户快速从 setup → recognize → setup，第二次 setup 的 key 与 1.2 秒前相同，被直接丢弃；语音桥还停留在 recognize。

**修法**：去重只看「页面 id + session 是否变化」，同页重复才按时间窗去重；A→B→A 必须发送。更好的做法是让页面切换产生一个单调递增的 `pageVersion`，桥按版本应用，旧版本丢弃。

**收益**：快速切换不再丢上下文。

---

### 4.4 `close()` 后状态残留

**证据**：`voiceRuntime.js` L348-L362。`pageId`、`provider`、`error` 没有重置。

**后果**：下一次打开前，UI 可能短暂显示上一页的页面 id 或旧错误。

**修法**：统一 reset 函数，`close()` 和连接失败都走它。

**收益**：状态可预测，减少「明明关了还显示在听」。

---

### 4.5 上游地址探测在缓存过期后重复全量探测

**证据**：`_pick_upstream_host()` L1442-L1486，缓存 120 秒。

**后果**：每 2 分钟后的第一次重连要重新探测所有 IP（最长 1.5 秒）；如果用户频繁切音色/页面，体感就是「每次重连都慢半拍」。

**修法**：
1. 服务启动时后台预热缓存，并在后台每 60 秒刷新一次。
2. 先用缓存 IP 尝试连接，失败再重新探测，不要缓存一过期就阻塞探测。
3. 记录每个 IP 的成功率，优先用上一次成功的。

**收益**：重连首包更快。

---

## 5. 建议的修复批次

### 第一批：断连与卡死（0.5–1 天）

1. `doubao_server.run()` 改 `FIRST_COMPLETED` + 取消 + 主动关浏览器 WS。
2. 上游恢复 ping/pong；浏览器 ↔ 桥加应用层心跳。
3. `voiceRuntime` 加自动重连（指数退避、重新取 ticket、3 次失败再提示）。
4. `close()` 加 generation，取消/忽略 pending connect。
5. 工具调用开始发 `state: thinking`；前端 thinking 期间允许麦克风。
6. `/api/voice/session` 补 `provider`；统一变速端。
7. 字幕 delta/final 语义修正。

**验收**：
- 手动断网 3 秒后恢复，语音在 5 秒内自动恢复，字幕不丢。
- 让桥的上游断开（kill 上游/断网），浏览器 2 秒内进入重连，而不是静默。
- 问一个触发 `ask_deepseek` 的问题，UI 立即进入 thinking，不再长时间 speaking。
- 语速 0.9x/1.5x 实际听感与设置一致。

### 第二批：页面切换体验（1 天）

1. `VoiceLabView` 卸载只解绑，不再 `closeVoice`；生命周期交给 `App.vue`。
2. `hideOrb` 走 `voiceRuntime.close()`。
3. `ensureVoiceClient` 删除错误的 `voiceClient?.ready` 短路。
4. `sendPage` 去重改为版本/变化驱动。
5. `_apply_page` 的 `session_exists` 放后台，音频路径不 await 网络。
6. 无表单页不创建空草稿。
7. 小球 connecting 视觉 + 重连提示。

**验收**：
- `/jarvis → /setup → /recognize → /jarvis` 手动切换，语音不断，字幕连续。
- 切页瞬间说话，ASR 不丢首字。
- 首页点麦不再新增草稿。

### 第三批：流畅度（1–2 天）

1. 播放队列上限 + 低水位。
2. 采集迁 AudioWorklet。
3. `syncPanel` 只在变化时写；布局属性改 transform。
4. 统一 rAF 驱动，30fps + 页面隐藏降频。
5. `GlassOrbStage` 空闲初始化。
6. 上游地址预热。
7. 小球/语音台共享音色与状态的 loading 反馈。

**验收**：
- 语音页面 Performance 面板无 >50ms 长任务（切页除外）。
- 播报 60 秒后音频延迟不增长。
- 切页时播放不中断。

---

## 6. 验证清单（建议加到测试）

### 后端

新增 `expresin-voice/tests/test_bridge_lifecycle.py`：
1. 模拟上游 `ConnectionClosed`，断言 `bridge.run()` 在 1 秒内返回，且浏览器 WS 收到 close。
2. 模拟浏览器断开，断言上游 task 被取消。
3. 模拟页面切换时 `session_exists` 慢 5 秒，断言音频消息仍能被处理（不阻塞）。
4. 断言 `/api/voice/session` 返回 `provider`。
5. 断言工具调用开始会发 `state: thinking`。

### 前端

1. `stepfunRealtime` 的单测：`audio_clear` 后的旧 response 音频被丢弃；`close()` 后 pending connect 不会复活。
2. `voiceRuntime` 的重连单测：4401 → 重新取 ticket；网络断 → 退避重试；用户 close → 不重试。
3. 字幕 delta 累加的单测。
4. `sendPage` 的 A→B→A 用例。

### 手测

| 场景 | 预期 |
|---|---|
| 说话中途切页 | 语音不断，页面提示词切换，下一句仍能填表 |
| 语音台手动跳到新建实验 | 连接保留，麦克风状态保留 |
| 外放说话打断 | 助手停止，不重复触发两次 audio_clear |
| 问需要 DeepSeek 分析的问题 | 先 thinking，后 speaking，字幕完整 |
| 静置 2 分钟再说话 | 连接仍在，首句正常 |
| 断网 3 秒 | 自动重连，字幕不重复不丢 |
| 首页点麦 | 不产生空草稿 |
| 选 0.9x / 1.5x | 实际语速与设置一致 |

---

## 7. 一句话总结

这轮不需要重写语音架构；需要的是把「连接生命周期」和「增量协议」这两块补齐，再把主线程上的 WSOLA、DOM 写入、多套 rAF 收敛掉。第一批 7 条做完，用户感知的「经常断连」会消失大半；第二批做完，页面切换才真正像同一个会话。
