# ExpResin 会话日志 · 2026-11-24

> 本日主题：让「小语音球」的打字提问与说话具有同样的页面能力，
> 并补上发送后的字幕面板；过程中确认了豆包全双工不支持文本触发回答，
> 改为在桥内用 DeepSeek 复用同一套页面画像与工具。

## 1. 音色偏好全局化

- 新增 `src/data/voicePrefs.js`：`voice` / `speed` / `voices` 三个来源统一到
  一个 store，`localStorage` 仍沿用 `expresin.voice`、`expresin.speed`。
- 小语音球新增「声音」按键与音色面板（`.orb-voice-panel`）：点击连接后
  ⚙/声音键展开，选音色 → `voiceRuntime.reconnect({ voice })` 立即生效；
  面板会按球的位置选择向上或向下展开，Esc 与外部点击都能关闭。
- 语音台 `VoiceLabView` 的 `selectedVoice` / `playbackSpeed` 改成 store 的
  `computed`，两个入口不再各存一份状态。
- `voiceRuntime` 增加响应式 `voiceRuntime.voice`（连接建立写入、关闭清空），
  复用活动会话前先比对音色，不一致就先重连，避免「显示 A 实际 B」。

## 2. 小球字幕面板

- 输入发送后不再立刻收起：输入条下移（`transform` 340ms），上方冒出字幕面板
  （`clip-path: inset(100% 0 0 0)` → `inset(0)`），球在上方时自动翻到下方。
- 用户消息右对齐气泡，AI 回复是无气泡正文（`role="log" aria-live="polite"`），
  流式打字光标 + 三点思考态；最多保留 12 轮，超出滚动。
- 关闭规则：`×` 只收字幕、输入条回位并保留焦点；点空白 `closeAll()`；
  按 Esc 先收字幕再退出；点球直接收起。
- 20 秒没有回复时把流式气泡标成错误态（`没有收到回复，请再试一次`），
  不会一直挂着一个光标。
- 语音链路（`caption`）、页面打字链路（`sendMessage` 返回值）、HTTP 兜底
  三条来源都写进同一份 `dialogTurns`，所以说话和打字会出现在同一个字幕里。

## 3. 打字提问改走语音链路

- 之前 `dispatchText` 先给页面处理（走 HTTP `/messages`，无页面工具），
  于是打字问「去新建页面」拿到的是「我只是文本助手」。
- 现在顺序是：`ensureVoiceClient({ silent: true })` → `sendVoiceText()`，
  失败才退回页面 `onTypedText`，再失败才走 `httpAsk`。
- `voiceRuntime.sendText()` 成功后补记 `transcript` 与 `caption(via: 'typed')`，
  小球的字幕才有本轮的提问气泡。
- `SetupView` 收到 `navigate` 且目标为 `setup`：`startNewSession()` +
  `sendPage(voicePagePayload(), sessionId)`，1.5 秒内只处理一次，避免连跳重建。
- `pages.py` 的 setup 规则补一条：用户说「去新建页面 / 新建实验 / 重开一份」时
  必须调用 `open_page('setup')`，即使已经在 setup 页；这会开一份空白草稿。

## 4. 根因：豆包没有文本触发入口

- 现象：即使前端把文本送进语音连接，桥也只在 `kind == "text"` 时调用
  `/reason` 直接作答——没有页面画像、没有工具，所以「跳页」永远做不到。
- 验证脚本 `.deepworks/tmp/probe_doubao_text.py`：向 duplex 上游发送
  `conversation.item.create` + `response.create`，上游返回
  `{"type":"error","error":{"type":"Bad Request","code":"4500000…"}}`
  （`unknown event name: response.create`）。
- 结论：豆包只在对音频做出响应时才会走工具循环，文本触发不支持，
  原注释「豆包没有文本触发回答的入口」是正确的。

## 5. 修复：桥内文本工具循环

`expresin-voice/doubao_server.py`：

- `_openai_tool_specs(page)`：把豆包的扁平工具声明（`type/name/description/parameters`
  同级）转成 OpenAI/DeepSeek 的 `{"type":"function","function":{…}}`。
- `_chat_once()`：调用 `.env` 的 `DEEPSEEK_BASE_URL` / `DEEPSEEK_MODEL_FLASH`
  （缺失时退回 `DEEPSEEK_MODEL_PRO`），45 秒超时。
- `_text_tool_loop()`：system 用同一个 `_instructions(self.page)`，追加一段
  「键盘输入」约束（三句以内、必须用工具、不要自称纯文本模型）；最多 4 轮，
  每轮按当前页重新取工具，工具执行复用 `_execute_tool`，因此 `open_page`
  的 `navigate` 事件与后续 `session.update` 和说话时完全一致。
- `_answer_text_turn()` 优先走工具循环；没有 `DEEPSEEK_API_KEY` 才退回
  `/reason`（此时打字只能说不能做）。答复仍走 `caption`、`reasoning`、
  注入语音上下文与 TTS 朗读。

验证（`.deepworks/tmp/probe_text_tools.py`，直连 DeepSeek）：

| 页面 | 输入 | 结果 |
| --- | --- | --- |
| `/setup` | 去新建页面 | `open_page {"page":"setup"}` |
| `home` | 去新建页面 | `open_page {"page":"setup"}` |
| `/setup` | 这次实验用环氧树脂 E51，固化剂用 DDS，180 度固化两小时 | `record_experiment_details` |

## 6. 回归与待验证

- `unittest discover -s expresin-voice/tests`：28 tests OK。
- `npm run build`：通过。
- 语音桥已按新代码重启（8010），`/api/voice/health` 返回
  `configured: true`、`model: 1.2.6.1`。
- 仍需登录后手测：字幕下移/冒出动画、四种关闭方式、连续追问追加、
  球在顶部时字幕翻到下方、跨页音色保持一致、打字跳页、setup 页内
  「去新建页面」开新草稿。
