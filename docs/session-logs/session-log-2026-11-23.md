# ExpResin 会话日志 · 2026-11-23

> 本日主题：把语音助手从「独立语音台」升级为「全站可用的页面感知助手」，
> 并在上线当天定位、修复了一次由上游 DNS 与一次代码插入位置共同导致的
> 「点击语音没反应 / 显示连接中断」故障。

## 1. 页面意识与工具裁剪

后端（`expresin-voice/pages.py`）：

- 新增 `PAGE_PROFILES`、`GENERIC_PAGE`、`BASE_RULES`、`tools_for(page)`、
  `build_instructions(page)`、`OPEN_PAGE_TOOL`、`compact_form_state()`。
- 每个页面只暴露自己的画像与工具子集；未登记的页面回落到通用画像，
  明确要求「不得编造本页不存在的能力」。
- 表单页（`/setup`）注入当前草稿的精简状态，模型据此改字段、补字段、追问缺失项。
- 语音台（`/jarvis`）没有填表权利，只能记草稿；需要正式录入时调用
  `open_page('setup')` 并带上 `?session=<id>`，保持同一实验。

两个桥（`doubao_server.py`、`stepfun_server.py`）行为对齐：

- `VoiceSessionIn.page`、`issue_ticket(ctx, page)`、`_apply_page()`、
  `_push_session_config()`、`kind == "page"` 事件、`open_page` 工具、
  `_send_form_state()`。
- 页面切换只更新会话上下文，不重建上游连接。
- `portal_client.session_exists()` 校验会话归属，避免把别人的 session 载入语音上下文。

## 2. 前端：语音会话全局化

- 新增 `src/data/voiceRuntime.js`：模块级单例，持有连接、字幕、麦克风状态与
  页面绑定；`bind()` 返回「只撤销自己」的解绑器，因为 Vue 路由过渡期新旧页面
  会同时存活，不能无条件置空。
- `VoiceLabView` 改为 `attachHandlers()` / `openVoice()` / `restoreTranscript()`；
  跳页时 `markHandoff()` 保留连接，卸载时按 `isHandoff()` 决定是否保留。
- 小语音球挂载时若检测到活动会话则直接接管（含麦状态），不再另开一条连接；
  `App.vue` 只在离开语音相关路由时关闭运行时。
- 小语音球 `autoMic: false`：打字提问不会顺手打开麦克风。
- 修复：`/jarvis` 讨论「右侧表单」的措辞与实际布局不符（表单在左侧）。

## 3. 思考特效统一

- 小语音球改用与语音台同一套 `GlassVoiceState` + `GlassOrbRenderer`：
  `watch(voiceState)` → `visualState.select(mode)`；
  `thinking` 为 `fluidDots:true / waveActive:false / effectScale 2/3`。
- 输入框占位符随状态变化（`思考中…`），与环点特效同步。

## 4. 故障：「点击开始语音，显示连接中断」

### 4.1 第一个根因：上游 DNS 黑洞

- 现象：桥与后端健康，`/api/voice/session` 返回 200，但上游握手
  `timeout during opening handshake`，前端拿不到 `ready`。
- 证据：`openspeech.bytedance.com` 解析出 16 个地址，其中
  `183.60.240.133`、`183.60.240.136`、`14.215.172.45` 丢 SYN；
  websockets 顺序连接且所有地址共用一个 `open_timeout`，排在坏地址即整体超时。
- 对照实验：
  - 按域名直连 → `TimeoutError`；
  - 钉到可达 IP（Host 头与 TLS SNI 仍是域名）→ `HTTP 401`（仅因使用了无效 key），
    证明 TCP/TLS/SNI/Host 全部正常。
- 修复：`_pick_upstream_host()` 并发探测（1.5s/个）挑可用地址并缓存 120s，
  `websocket_connect(..., host=<ip>)` 只覆盖 TCP 目标；`open_timeout` 20 → 12。

### 4.2 第二个根因：装饰器插错位置

- 现象：所有 WebSocket 握手直接 `403 Forbidden`，前端显示「连接中断」。
- 原因：新增辅助函数时把 `@app.websocket("/api/voice/stream")` 留在了
  `_is_ip_literal` 上方，`voice_stream` 变成普通函数未注册；Starlette 把 WS
  交给返回布尔值的普通函数，未 accept 即结束 → 403。
- 定位：uvicorn 日志只有 403、无应用异常；打印路由表发现
  `/api/voice/stream -> _is_ip_literal`。
- 修复：把装饰器移回 `async def voice_stream` 上方，路由表恢复
  `/api/voice/stream -> voice_stream`。

### 4.3 第三个改进：失败不再静默

- 小语音球原来只在 `catch` 里 `console.warn`，用户看到的就是「点了没反应」。
- 现在失败时用 `toast.show(err.message, { tone: 'error' })` 明确告知原因。

## 5. 验证

- `py_compile` 通过；路由表 `voice_stream` 绑定正确；健康检查
  `{"status":"ok","provider":"doubao","configured":true}`。
- 上游探测选中可达 IP 并缓存；对照实验证明修复有效。
- `npm run build` 通过（`index-ChLMvQ-8.js` 83.43 kB）。
- `.gitignore` 增加 `expresin-voice/.dev-logs/`，运行日志不入库。

## 6. 边界与遗留

- 两个桥的页面能力已对齐，但 `stepfun_server.py` 仅作回滚保留；
  正式运行使用 `doubao_server.py`。
- 端到端验收（`/setup` 语音填表、`/jarvis` → `/setup` 跳页不断连）
  仍需真实登录账号；本地 `AuthView` 没有演示账号。
- 页面画像需要随页面改版同步维护，否则语音会给出过时指引。
