<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { GlassOrbRenderer } from './glass/glassRenderer.js'
import { GlassVoiceState } from './glass/glassState.js'
import { api } from '../../data/api.js'
import {
  bind as bindVoice,
  getClient as getVoiceClient,
  isLive as isVoiceLive,
  open as openVoice,
  reconnect as reconnectVoice,
  sendText as sendVoiceText,
  startMic as startVoiceMic,
  stopMic as stopVoiceMic,
  voiceRuntime,
} from '../../data/voiceRuntime.js'
import {
  setVoicePreference,
  voiceLabel,
  voicePrefs,
} from '../../data/voicePrefs.js'
import {
  onVoiceEvent,
  PAGE_CATALOG,
  syncRoutePage,
  voicePage,
  voicePagePayload,
} from '../../data/voicePages.js'
import { useTheme } from '../../composables/useTheme.js'
import { useI18n } from '../../composables/useI18n.js'
import { useToast } from '../../composables/useToast.js'

const emit = defineEmits(['submit'])
const route = useRoute()
const router = useRouter()
const { theme } = useTheme()
const { t } = useI18n()
const toast = useToast()
const surfaceColor = computed(() => (theme.value === 'dark' ? '#171613' : '#f7f5f0'))

const VOICE_API = (import.meta.env.VITE_VOICE_API_BASE || 'http://127.0.0.1:8010').replace(/\/$/, '')
const ORB_SIZE = 72
const PANEL_HEIGHT = 54
const EDGE = 16
const POS_KEY = 'expresin.orb.pos'
/* 字幕面板：与输入条同宽，尽量矮，靠内容自然撑开。 */
const DIALOG_GAP = 10
const DIALOG_MIN_HEIGHT = 132
const DIALOG_MAX_HEIGHT = 224
const SHIFT_BASE = 56
const SHIFT_MAX = 200
const DIALOG_MAX_TURNS = 12
const DIALOG_REPLY_TIMEOUT = 20000

const rootRef = ref(null)
const canvasRef = ref(null)
const orbButtonRef = ref(null)
const composerRef = ref(null)
const inputRef = ref(null)
const dialogLogRef = ref(null)

const hidden = ref(false)
const open = ref(false)
const holding = ref(false)
const showClose = ref(false)
const fallback = ref(false)
const draft = ref('')
const pos = ref({ x: 0, y: 0 })
const composerBox = ref({ left: 0, top: 0, width: 430 })
const micOn = ref(false)
const micBusy = ref(false)
const voiceState = ref('idle')
const hovered = ref(false)
const actionsHovered = ref(false)
const voicePanelOpen = ref(false)
const voiceBusy = ref(false)
/* 打字提问后的字幕：只记录本次输入产生的对话，关闭后仍保留，便于接着追问。 */
const dialogOpen = ref(false)
const dialogTurns = ref([])
const dialogBelow = ref(false)
const composerShift = ref(0)
const viewportTick = ref(0)
let dialogSeq = 0

const showActions = computed(
  () => !hidden.value && !open.value && !showClose.value && (hovered.value || actionsHovered.value),
)

const actionsBox = computed(() => {
  const size = 34
  const gap = 10
  return {
    top: clamp(
      pos.value.y + (ORB_SIZE - size) / 2,
      8,
      Math.max(8, window.innerHeight - size - 8),
    ),
    micLeft: clamp(pos.value.x - size - gap, 8, Math.max(8, window.innerWidth - size - 8)),
    exitLeft: clamp(pos.value.x + ORB_SIZE + gap, 8, Math.max(8, window.innerWidth - size - 8)),
    /* 「声音」放在球正上方：左右两个钮已经占满横向空间，上方居中不会和它们打架。 */
    voiceLeft: clamp(
      pos.value.x + (ORB_SIZE - size) / 2,
      8,
      Math.max(8, window.innerWidth - size - 8),
    ),
    voiceTop: clamp(pos.value.y - size - gap, 8, Math.max(8, window.innerHeight - size - 8)),
  }
})

/* 音色面板：优先向上展开，顶部放不下时翻到球下方。 */
const voicePanelBox = computed(() => {
  const width = 188
  const height = 42 + voicePrefs.voices.length * 34
  const left = clamp(
    pos.value.x + ORB_SIZE / 2 - width / 2,
    10,
    Math.max(10, window.innerWidth - width - 10),
  )
  /* 面板展开在「声音」按钮之上，避免盖住按钮本身。 */
  const above = pos.value.y - 44 - height - 10
  const top =
    above >= 10
      ? above
      : clamp(
          pos.value.y + ORB_SIZE + 16,
          10,
          Math.max(10, window.innerHeight - height - 10),
        )
  return { left, top, width }
})

let actionHideTimer = 0

/* 字幕面板：默认贴在输入条上沿向上长；上方空间不足时翻到输入条下方。 */
const dialogBox = computed(() => {
  const top = dialogBelow.value
    ? composerBox.value.top + PANEL_HEIGHT + DIALOG_GAP
    : composerBox.value.top + composerShift.value - DIALOG_GAP
  return { left: composerBox.value.left, top, width: composerBox.value.width }
})

const dialogThinking = computed(() =>
  dialogTurns.value.some((turn) => turn.role === 'assistant' && turn.streaming && !turn.text),
)

/* 面板高度同时受视口剩余空间约束：内容再多也不会顶出屏幕。 */
const dialogMaxHeight = computed(() => {
  void viewportTick.value
  const room = dialogBelow.value
    ? window.innerHeight - dialogBox.value.top - EDGE
    : dialogBox.value.top - EDGE
  return Math.max(96, Math.min(DIALOG_MAX_HEIGHT, room))
})

const closeBox = computed(() => ({
  left: clamp(pos.value.x + ORB_SIZE / 2 - 19, 8, Math.max(8, window.innerWidth - 46)),
  top: Math.max(8, pos.value.y - 46),
}))

const visualState = new GlassVoiceState()
let renderer = null
let raf = 0
let lastFrame = 0
let disposed = false
let lastLevelAt = 0
let cachedLevels = { input: 0, output: 0 }
let resizeObserver = null
let holdTimer = 0
let suppressClick = false
let composerAnimation = null
let originRect = null
let pointerStart = null
let dragging = false
let moved = false
let pageHoldTimer = 0
let pageHoldStart = null
let rendererIdle = 0

let voiceClient = null
let voiceConnecting = null
let unbindVoice = null
let sessionId = ''
let speakingUtterance = null

/* 小球用的是和语音台同一套玻璃渲染器：把状态喂给它，thinking 时会切到
   环绕小点的动画（语音台里 DeepSeek 思考时的同一个特效），而不是停在波纹上。 */
const ORB_MODES = ['idle', 'listening', 'thinking', 'speaking']
watch(
  voiceState,
  (state) => visualState.select(ORB_MODES.includes(state) ? state : 'idle'),
  { immediate: true },
)

const composerPlaceholder = computed(() => {
  if (voiceState.value === 'thinking') return t('思考中…')
  if (micOn.value) return t('正在聆听…说完按 Enter 发送')
  return t('问 Jarvis，或输入指令…')
})

/* ---------------- 位置与拖拽 ---------------- */

function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value))
}

function clampPos(x, y) {
  const maxX = Math.max(52, window.innerWidth - ORB_SIZE - 54)
  const maxY = Math.max(EDGE, window.innerHeight - ORB_SIZE - EDGE)
  return { x: clamp(x, 52, maxX), y: clamp(y, EDGE, maxY) }
}

function defaultPos() {
  return clampPos(window.innerWidth - ORB_SIZE - 28, window.innerHeight - ORB_SIZE - 28)
}

function loadPos() {
  try {
    const raw = localStorage.getItem(POS_KEY)
    if (!raw) return defaultPos()
    const saved = JSON.parse(raw)
    if (Number.isFinite(saved?.x) && Number.isFinite(saved?.y)) return clampPos(saved.x, saved.y)
  } catch {
    /* ignore */
  }
  return defaultPos()
}

function savePos() {
  try {
    localStorage.setItem(POS_KEY, JSON.stringify(pos.value))
  } catch {
    /* ignore */
  }
}

function onOrbPointerDown(event) {
  if (event.button !== 0) return
  suppressClick = false
  pointerStart = { x: event.clientX, y: event.clientY, ox: pos.value.x, oy: pos.value.y }
  dragging = true
  moved = false
  window.clearTimeout(holdTimer)
  holdTimer = window.setTimeout(() => {
    if (!moved) {
      holding.value = true
      showClose.value = true
      suppressClick = true
    }
  }, 480)
  window.addEventListener('pointermove', onOrbPointerMove)
  window.addEventListener('pointerup', onOrbPointerUp, { once: true })
  window.addEventListener('pointercancel', onOrbPointerUp, { once: true })
}

function onOrbPointerMove(event) {
  if (!dragging || !pointerStart) return
  const dx = event.clientX - pointerStart.x
  const dy = event.clientY - pointerStart.y
  if (!moved && Math.hypot(dx, dy) > 4) {
    moved = true
    window.clearTimeout(holdTimer)
    holding.value = false
    hovered.value = false
    actionsHovered.value = false
  }
  if (!moved) return
  pos.value = clampPos(pointerStart.ox + dx, pointerStart.oy + dy)
}

function onOrbPointerUp() {
  window.removeEventListener('pointermove', onOrbPointerMove)
  window.clearTimeout(holdTimer)
  holding.value = false
  if (moved) {
    dragging = false
    pointerStart = null
    savePos()
    suppressClick = true
    window.setTimeout(() => { suppressClick = false }, 0)
    return
  }
  dragging = false
  pointerStart = null
  if (suppressClick) window.setTimeout(() => { suppressClick = false }, 0)
}

function onOrbClick() {
  if (suppressClick) {
    suppressClick = false
    return
  }
  if (open.value) {
    closeAll()
    return
  }
  closeVoicePanel()
  originRect = orbButtonRef.value?.getBoundingClientRect() || null
  openComposer()
}

/* ---------------- 玻璃球渲染 ---------------- */

function frame(now) {
  if (disposed || !renderer) return
  raf = requestAnimationFrame(frame)
  if (!lastFrame) lastFrame = now
  const dt = Math.min(0.05, Math.max(0, (now - lastFrame) / 1000))
  lastFrame = now
  // 电平采样 30fps 足够，WebGL 渲染仍每帧跑（60fps），保留玻璃球的灵动。
  if (now - lastLevelAt >= 33) {
    lastLevelAt = now
    cachedLevels = voiceClient?.getLevels?.() || { input: 0, output: 0 }
  }
  const levels = cachedLevels
  const bands = {
    low: holding.value ? 0.14 : 0.03 + (levels.input || 0) * 0.5,
    mid: 0.02 + (levels.output || 0) * 0.4,
    high: 0.008,
  }
  const channels = visualState.step(dt, bands)
  channels.audio = bands
  renderer.setFrame(channels, now / 1000)
  renderer.render()
}

/** 空闲帧再建 GL：路由过渡期间主线程要给语音和旧页卸载让路。 */
function scheduleRendererInit() {
  const start = () => {
    rendererIdle = 0
    if (!disposed) initRenderer()
  }
  if (typeof window.requestIdleCallback === 'function') {
    rendererIdle = window.requestIdleCallback(start, { timeout: 600 })
    return
  }
  rendererIdle = window.setTimeout(start, 220)
}

async function initRenderer() {
  await nextTick()
  if (!canvasRef.value || renderer) return
  try {
    renderer = new GlassOrbRenderer(canvasRef.value, {
      ballWidth: ORB_SIZE,
      dialogWidth: ORB_SIZE,
      dialogHeight: ORB_SIZE,
      margin: 0,
      cornerMax: 0,
      fullscreen: true,
    })
    await renderer.init()
    renderer.setBackground(surfaceColor.value)
    resizeObserver = new ResizeObserver(() => renderer?.resize())
    resizeObserver.observe(canvasRef.value)
    lastFrame = 0
    raf = requestAnimationFrame(frame)
  } catch (error) {
    console.warn('[FloatingVoiceOrb] WebGL fallback:', error)
    fallback.value = true
    renderer = null
  }
}

/* ---------------- 输入框 ---------------- */

function computeComposerBox() {
  const width = Math.min(430, window.innerWidth - EDGE * 2)
  const centerX = pos.value.x + ORB_SIZE / 2
  const centerY = pos.value.y + ORB_SIZE / 2
  const left = clamp(centerX - width / 2, EDGE, Math.max(EDGE, window.innerWidth - width - EDGE))
  const top = clamp(centerY - PANEL_HEIGHT / 2, EDGE, Math.max(EDGE, window.innerHeight - PANEL_HEIGHT - EDGE))
  return { left, top, width }
}

async function openComposer() {
  showClose.value = false
  hovered.value = false
  actionsHovered.value = false
  dialogOpen.value = false
  dialogTurns.value = []
  dialogBelow.value = false
  composerShift.value = 0
  composerBox.value = computeComposerBox()
  open.value = true
  await nextTick()
  const panel = composerRef.value
  if (!panel) return
  const from = originRect || orbButtonRef.value?.getBoundingClientRect()
  const to = panel.getBoundingClientRect()
  if (!from || !to.width || !to.height) return
  const dx = from.left + from.width / 2 - (to.left + to.width / 2)
  const dy = from.top + from.height / 2 - (to.top + to.height / 2)
  const sx = Math.max(0.04, from.width / to.width)
  const sy = Math.max(0.04, from.height / to.height)
  /* 先摘掉引用再 cancel：旧动画的 oncancel 会走 finish()，会把刚打开的输入条关掉。 */
  const stale = composerAnimation
  composerAnimation = null
  stale?.cancel()
  const anim = panel.animate(
    [
      { transform: `translate(${dx}px, ${dy}px) scale(${sx}, ${sy})`, borderRadius: '999px', opacity: 0 },
      {
        offset: 0.42,
        transform: `translate(${dx * 0.3}px, ${dy * 0.3}px) scale(${Math.min(1, sx * 3.4)}, ${Math.min(1, sy * 1.06)})`,
        borderRadius: '22px',
        opacity: 1,
      },
      { transform: 'translate(0, 0) scale(1, 1)', borderRadius: '27px', opacity: 1 },
    ],
    { duration: 430, easing: 'cubic-bezier(.22,.9,.24,1)', fill: 'both' },
  )
  composerAnimation = anim
  /* 进场动画的终点与 translateY(0) 等价，必须主动 cancel：
     fill:both 会一直压住 transform，字幕展开时输入条就移不动了。 */
  anim.onfinish = () => {
    if (composerAnimation !== anim) return
    anim.cancel()
    composerAnimation = null
  }
  inputRef.value?.focus({ preventScroll: true })
}

/* 字幕展开时输入条下移让位；下移量以「够不够放面板」为准，并保证不出屏。 */
function computeComposerShift() {
  const top = composerBox.value.top
  const maxShift = Math.max(0, window.innerHeight - EDGE - PANEL_HEIGHT - top)
  const wanted = Math.max(SHIFT_BASE, DIALOG_MIN_HEIGHT + DIALOG_GAP + EDGE - top)
  return Math.round(clamp(wanted, 0, Math.min(SHIFT_MAX, maxShift)))
}

function openDialog() {
  const roomAbove = composerBox.value.top - EDGE - DIALOG_GAP
  dialogBelow.value = roomAbove < DIALOG_MIN_HEIGHT - 24
  composerShift.value = dialogBelow.value ? 0 : computeComposerShift()
  dialogOpen.value = true
  scrollDialogSoon()
}

/* 只收字幕：输入条平滑回位，输入框保持聚焦，消息留着接着追问。 */
function closeDialog() {
  if (!dialogOpen.value) return
  dialogOpen.value = false
  composerShift.value = 0
  if (open.value) inputRef.value?.focus({ preventScroll: true })
}

function closeAll() {
  closeDialog()
  closeComposer()
}

function closeComposer() {
  if (!open.value) return
  stopMic()
  draft.value = ''
  dialogOpen.value = false
  const panel = composerRef.value
  const orb = orbButtonRef.value
  /* 先量当前视觉位置（含下移与进行中的动画），再取消动画，避免第一帧跳动。 */
  const from = panel?.getBoundingClientRect()
  const to = orb?.getBoundingClientRect()
  const shift = composerShift.value
  const stale = composerAnimation
  composerAnimation = null
  stale?.cancel()
  composerShift.value = 0
  const finish = () => {
    composerAnimation = null
    open.value = false
    composerShift.value = 0
    orbButtonRef.value?.focus?.({ preventScroll: true })
  }
  if (!from || !to || !from.width || !from.height) {
    finish()
    return
  }
  const dx = to.left + to.width / 2 - (from.left + from.width / 2)
  const dy = to.top + to.height / 2 - (from.top + from.height / 2)
  const sx = Math.max(0.04, to.width / from.width)
  const sy = Math.max(0.04, to.height / from.height)
  let anim
  try {
    anim = panel.animate(
      [
        { transform: `translate(0, ${shift}px) scale(1, 1)`, borderRadius: '27px', opacity: 1 },
        { transform: `translate(${dx}px, ${dy}px) scale(${sx}, ${sy})`, borderRadius: '999px', opacity: 0 },
      ],
      { duration: 300, easing: 'cubic-bezier(.4,0,.55,1)', fill: 'both' },
    )
  } catch {
    finish()
    return
  }
  composerAnimation = anim
  anim.onfinish = () => {
    if (composerAnimation !== anim) return
    finish()
  }
  anim.oncancel = () => {
    if (composerAnimation !== anim) return
    finish()
  }
}

/* ---------------- 字幕 ---------------- */

function appendTurn(role, text = '') {
  const turn = {
    id: `turn-${dialogSeq++}`,
    role,
    text,
    at: Date.now(),
    streaming: role === 'assistant' && !text,
    error: false,
    timer: 0,
  }
  dialogTurns.value.push(turn)
  if (dialogTurns.value.length > DIALOG_MAX_TURNS) {
    dialogTurns.value.splice(0, dialogTurns.value.length - DIALOG_MAX_TURNS)
  }
  return turn
}

/* 按顺序认领回复：连续追问时，先发出的那条先拿到自己的回答。 */
function activeAssistantTurn() {
  return dialogTurns.value.find((turn) => turn.role === 'assistant' && turn.streaming) || null
}

function settleTurn(turn, text, { error = false } = {}) {
  if (!turn) return
  if (turn.timer) {
    window.clearTimeout(turn.timer)
    turn.timer = 0
  }
  turn.text = String(text || '').trim()
  turn.streaming = false
  turn.error = Boolean(error)
  scrollDialogSoon()
}

/* 助手一直没有回话时别让三点动画转到底，超时就明确提示。 */
function armReplyTimeout(turn) {
  if (!turn || turn.timer) return
  turn.timer = window.setTimeout(() => {
    if (!turn.streaming) return
    /* 已经收到一部分回复就保留内容，只结束流式状态。 */
    if (turn.text) {
      turn.streaming = false
      return
    }
    settleTurn(turn, t('没有收到回复，请再试一次'), { error: true })
  }, DIALOG_REPLY_TIMEOUT)
}

function scrollDialogSoon() {
  nextTick(() => {
    const el = dialogLogRef.value
    if (el) el.scrollTop = el.scrollHeight
  })
}

/* ---------------- 语音 / 对话后端 ---------------- */

function resolveWsUrl(raw) {
  if (!raw) return ''
  try {
    const url = new URL(raw, VOICE_API)
    if (url.protocol === 'http:') url.protocol = 'ws:'
    if (url.protocol === 'https:') url.protocol = 'wss:'
    return url.toString()
  } catch {
    return raw
  }
}

const pageSessionId = computed(() => String(voicePage.value.sessionId || ''))

/**
 * 语音会话优先复用当前页面正在编辑的实验会话。
 * 否则语音写入的是另一份草稿：表单不动、助手却说“已填好”。
 */
function waitForPageSession(timeoutMs = 2500) {
  if (pageSessionId.value) return Promise.resolve(pageSessionId.value)
  return new Promise((resolve) => {
    const started = performance.now()
    const tick = () => {
      if (pageSessionId.value) {
        resolve(pageSessionId.value)
        return
      }
      if (performance.now() - started >= timeoutMs) {
        resolve('')
        return
      }
      window.setTimeout(tick, 120)
    }
    tick()
  })
}

async function ensureHttpSession() {
  let pageSession = pageSessionId.value
  if (!pageSession && voicePage.value.hasForm) {
    // 新建实验页的会话是 onCreate 时异步创建的：等它建好再连，避免语音写进另一份草稿。
    pageSession = await waitForPageSession()
  }
  if (pageSession) {
    sessionId = pageSession
    return pageSession
  }
  if (sessionId) return sessionId
  const created = await api.createSession({ template_id: 'expresin_template_v1', project_id: 'DEMO' })
  sessionId = created.id
  return sessionId
}

/** 把当前页面与本页会话上报给语音桥，决定工具集与写入口径。 */
function sendPageContext(client = voiceClient) {
  if (!client?.ready) return
  client.sendPage(voicePagePayload(), pageSessionId.value)
}

/** 语音桥要求跳页：先广播给页面模块，再真正路由跳转。 */
function handleNavigate(message) {
  const target = String(message?.page || '')
  const page = PAGE_CATALOG[target]
  if (!page?.path) return
  if (route.path === page.path) return
  router.push(page.path).catch(() => {
    /* 路由跳转失败时保持当前页面，语音会话不中断 */
  })
}

/** 本页的回调只负责渲染；连接与记录由全局语音运行时统一持有。 */
function attachHandlers() {
  unbindVoice?.()
  unbindVoice = bindVoice({
    onState: (state) => {
      voiceState.value = state || 'idle'
    },
    onCaption: handleCaption,
    onNavigate: handleNavigate,
    onClose: () => {
      voiceClient = null
      micOn.value = false
      voiceState.value = 'idle'
    },
  })
}

async function ensureVoiceClient({ silent = false } = {}) {
  // 跳页交接过来的活动会话：直接复用，不重连（这是语音不中断的关键）。
  if (
    isVoiceLive() &&
    getVoiceClient() &&
    (!pageSessionId.value || pageSessionId.value === voiceRuntime.sessionId)
  ) {
    // 全局音色在别处（语音台）改过：复用前先按新音色重连，保证改一次处处生效。
    if (voicePrefs.voice && voiceRuntime.voice && voicePrefs.voice !== voiceRuntime.voice) {
      try {
        await reconnectVoice({
          voice: voicePrefs.voice,
          page: voicePagePayload(),
          autoMic: voiceRuntime.micOn,
        })
      } catch (error) {
        console.warn('[FloatingVoiceOrb] voice switch failed:', error)
      }
    }
    voiceClient = getVoiceClient()
    sessionId = voiceRuntime.sessionId || sessionId
    attachHandlers()
    sendPageContext(voiceClient)
    return voiceClient
  }
  if (voiceClient?.ready) return voiceClient
  if (voiceConnecting) return voiceConnecting
  voiceConnecting = (async () => {
    try {
      let pageSession = pageSessionId.value
      if (!pageSession && voicePage.value.hasForm) {
        // 新建实验页的会话是 onCreate 时异步创建的：等它建好再连，避免写进另一份草稿。
        pageSession = await waitForPageSession()
      }
      attachHandlers()
      await openVoice({
        sessionId: pageSession,
        page: voicePagePayload(),
        // 与新语音台共用同一份音色/语速偏好，避免两边声音不一致。
        voice: voicePrefs.voice,
        speed: voicePrefs.speed,
        // 打字提问不应该顺手打开麦克风；开麦只由用户点麦克风触发。
        autoMic: false,
      })
      voiceClient = getVoiceClient()
      sessionId = voiceRuntime.sessionId || sessionId
      sendPageContext(voiceClient)
      return voiceClient
    } catch (error) {
      // 以前这里只打 console.warn，用户看到的就是"点了没反应"；现在明确告知原因。
      console.warn('[FloatingVoiceOrb] voice backend unavailable:', error)
      if (!silent) toast.show(error?.message || t('语音服务暂时不可用，请稍后重试'), { tone: 'error' })
      voiceClient = null
      return null
    } finally {
      voiceConnecting = null
    }
  })()
  return voiceConnecting
}

function handleCaption({ role, text, final } = {}) {
  const clean = String(text || '').trim()
  if (!clean) return
  // 字幕的落库与广播由 voiceRuntime 统一处理，这里只更新气泡上的临时文本，避免重复入账。
  if (role === 'user') {
    draft.value = clean
    return
  }
  if (role !== 'assistant') return
  /* 打字提问的回复走语音链路时是流式的：逐段刷新同一条字幕，final 才定稿。 */
  const turn = activeAssistantTurn()
  if (!turn) return
  turn.text = clean
  turn.error = false
  turn.streaming = !final
  if (final && turn.timer) {
    window.clearTimeout(turn.timer)
    turn.timer = 0
  }
  scrollDialogSoon()
}

async function toggleMic() {
  if (micBusy.value) return
  if (micOn.value) {
    stopMic()
    return
  }
  micBusy.value = true
  try {
    const client = await ensureVoiceClient()
    if (!client) return
    await startVoiceMic()
    micOn.value = true
  } catch (error) {
    console.warn('[FloatingVoiceOrb] mic unavailable:', error)
    micOn.value = false
  } finally {
    micBusy.value = false
  }
}

async function openMic() {
  if (micOn.value || micBusy.value) return
  micBusy.value = true
  try {
    const client = await ensureVoiceClient()
    if (!client) return
    await startVoiceMic()
    micOn.value = true
  } catch (error) {
    console.warn('[FloatingVoiceOrb] mic unavailable:', error)
    micOn.value = false
  } finally {
    micBusy.value = false
  }
}

function onOrbEnter(event) {
  if (event.pointerType && event.pointerType !== 'mouse') return
  window.clearTimeout(actionHideTimer)
  hovered.value = true
}

function onOrbLeave() {
  scheduleActionHide()
}

function onActionsEnter() {
  window.clearTimeout(actionHideTimer)
  actionsHovered.value = true
}

function onActionsLeave() {
  scheduleActionHide()
}

function scheduleActionHide() {
  window.clearTimeout(actionHideTimer)
  actionHideTimer = window.setTimeout(() => {
    hovered.value = false
    actionsHovered.value = false
  }, 240)
}

function toggleVoicePanel() {
  if (voiceBusy.value) return
  window.clearTimeout(actionHideTimer)
  actionsHovered.value = true
  voicePanelOpen.value = !voicePanelOpen.value
}

function closeVoicePanel() {
  voicePanelOpen.value = false
}

/**
 * 选择播报音色。
 *
 * 音色写在会话配置里，活动会话必须重连才生效；没有活动会话时只更新全局偏好，
 * 下一次连接（任意页面）自然使用新音色。
 */
async function chooseVoice(id) {
  const next = String(id || '').trim()
  if (!next || voiceBusy.value) return
  const previous = voicePrefs.voice
  if (next === previous) {
    closeVoicePanel()
    return
  }
  setVoicePreference(next)
  closeVoicePanel()
  if (!isVoiceLive()) {
    toast.show(t('已切换为 {name}', { name: voiceLabel(next) }), { tone: 'success' })
    return
  }
  voiceBusy.value = true
  try {
    await reconnectVoice({ voice: next, page: voicePagePayload(), autoMic: micOn.value })
    voiceClient = getVoiceClient()
    sessionId = voiceRuntime.sessionId || sessionId
    toast.show(t('已切换为 {name}', { name: voiceLabel(next) }), { tone: 'success' })
  } catch (error) {
    // 重连失败就回滚偏好，避免界面显示的音色与实际连接不一致。
    setVoicePreference(previous)
    console.warn('[FloatingVoiceOrb] voice switch failed:', error)
    toast.show(error?.message || t('切换音色失败，请重新连接'), { tone: 'error' })
  } finally {
    voiceBusy.value = false
  }
}

function onKeydown(event) {
  if (event.key !== 'Escape') return
  if (voicePanelOpen.value) {
    closeVoicePanel()
    return
  }
  if (dialogOpen.value) {
    closeDialog()
    return
  }
  if (open.value) closeComposer()
}

function stopMic() {
  if (!micOn.value) return
  // 只停采集，不关连接；运行时同步 micOn，跳页后新页面不会误显示“正在听”。
  stopVoiceMic()
  micOn.value = false
}

function speak(text) {
  const clean = String(text || '').trim()
  if (!clean || !window.speechSynthesis) return
  try {
    window.speechSynthesis.cancel()
    speakingUtterance = new SpeechSynthesisUtterance(clean)
    speakingUtterance.lang = 'zh-CN'
    window.speechSynthesis.speak(speakingUtterance)
  } catch {
    /* ignore */
  }
}

async function httpAsk(text) {
  const sid = await ensureHttpSession()
  const response = await api.sendMessage(sid, text)
  const reply = String(response?.reply || '').trim()
  if (reply) speak(reply)
  return reply
}

async function dispatchText(text, turn = null) {
  emit('submit', text)
  /* 优先走语音链路：只有它带着当前页画像和 open_page 工具，
     打字才会像说话一样「知道自己在哪一页、能带用户跳页」。 */
  let client = null
  try {
    /* 静默连接：失败会在下面降级到页面处理器/HTTP，不必先弹一次错误。 */
    client = await ensureVoiceClient({ silent: true })
  } catch (error) {
    console.warn('[FloatingVoiceOrb] voice client unavailable:', error)
  }
  if (client?.ready && sendVoiceText(text)) {
    // 回复由语音链路的 caption 流式推回来；等不到就超时提示。
    armReplyTimeout(turn)
    return
  }
  /* 语音链路不可用时才退回页面处理器：至少让这段描述能进中栏。 */
  const typed = voicePage.value.onTypedText
  if (typeof typed === 'function') {
    if (turn?.timer) {
      window.clearTimeout(turn.timer)
      turn.timer = 0
    }
    try {
      /* 页面处理器会把回复写进中栏；返回值同时喂给字幕，避免两处内容不一致。 */
      const reply = await typed(text)
      if (String(reply || '').trim()) {
        settleTurn(turn, reply)
      } else {
        settleTurn(turn, t('没有收到回复，请再试一次'), { error: true })
      }
      return
    } catch (error) {
      console.warn('[FloatingVoiceOrb] page typed handler failed:', error)
      settleTurn(turn, t('发送失败，请稍后重试'), { error: true })
      return
    }
  }
  try {
    const reply = await httpAsk(text)
    if (reply) settleTurn(turn, reply)
    else settleTurn(turn, t('没有收到回复，请再试一次'), { error: true })
  } catch (error) {
    console.warn('[FloatingVoiceOrb] text backend unavailable:', error)
    settleTurn(turn, t('语音服务暂时不可用，请稍后重试'), { error: true })
  }
}

function submitText() {
  const text = draft.value.trim()
  if (!text) return
  draft.value = ''
  /* 发送后不关输入条：先让位，再从输入条上沿长出字幕。 */
  appendTurn('user', text)
  const turn = appendTurn('assistant')
  if (!dialogOpen.value) {
    openDialog()
  } else if (!dialogBelow.value && !composerShift.value) {
    composerShift.value = computeComposerShift()
  }
  scrollDialogSoon()
  armReplyTimeout(turn)
  void dispatchText(text, turn)
}

/* ---------------- 关闭 / 呼出 ---------------- */

function hideOrb() {
  showClose.value = false
  open.value = false
  hidden.value = true
  closeVoicePanel()
  stopMic()
  try {
    voiceClient?.close()
  } catch {
    /* ignore */
  }
  voiceClient = null
  voiceState.value = 'idle'
}

function revealOrb(x, y) {
  hidden.value = false
  const hasPoint = Number.isFinite(x) && Number.isFinite(y)
  pos.value = hasPoint
    ? clampPos(x - ORB_SIZE / 2, y - ORB_SIZE / 2)
    : clampPos(pos.value.x || defaultPos().x, pos.value.y || defaultPos().y)
}

function isInteractive(target) {
  if (!(target instanceof Element)) return false
  return Boolean(
    target.closest(
      'input, textarea, select, button, a, [contenteditable="true"], [role="textbox"], .floating-orb',
    ),
  )
}

function onDocumentPointerDown(event) {
  const root = rootRef.value
  if (!root) return
  if (showClose.value && !root.contains(event.target)) showClose.value = false
  if (voicePanelOpen.value && !root.contains(event.target)) closeVoicePanel()
  if (open.value && !root.contains(event.target)) closeAll()

  if (!hidden.value || isInteractive(event.target)) return
  const point = { x: event.clientX, y: event.clientY }
  pageHoldStart = point
  window.clearTimeout(pageHoldTimer)
  pageHoldTimer = window.setTimeout(() => {
    pageHoldStart = null
    revealOrb(point.x, point.y)
  }, 650)
}

function onDocumentPointerMove(event) {
  if (!pageHoldStart) return
  if (Math.hypot(event.clientX - pageHoldStart.x, event.clientY - pageHoldStart.y) > 10) {
    window.clearTimeout(pageHoldTimer)
    pageHoldStart = null
  }
}

function onDocumentPointerUp() {
  window.clearTimeout(pageHoldTimer)
  pageHoldStart = null
}

/* ---------------- 生命周期 ---------------- */

function onResize() {
  pos.value = clampPos(pos.value.x, pos.value.y)
  if (open.value) {
    composerBox.value = computeComposerBox()
    /* 窗口变窄/变矮时重新给字幕让位，避免面板被顶出屏幕。 */
    if (dialogOpen.value && !dialogBelow.value) composerShift.value = computeComposerShift()
  }
  viewportTick.value += 1
}

watch(surfaceColor, (color) => renderer?.setBackground(color))

/* 路由切换 = 页面语义切换：先更新激活页面，再把新页面同步给已建立的语音会话。
   目标页没有登记时也会落到 pageCatalog 的保守画像，不会继续沿用上一页的能力。 */
watch(
  () => route.name,
  (name) => {
    syncRoutePage(name)
    sendPageContext()
  },
)

/* 页面会话是异步创建的（新建实验页 initSession）；建好后立即上报给语音桥。 */
watch(
  () => `${voicePage.value.id}|${pageSessionId.value}`,
  () => sendPageContext(),
)

watch(hidden, (value) => {
  if (value) {
    cancelAnimationFrame(raf)
    raf = 0
  } else if (!raf && renderer) {
    lastFrame = 0
    raf = requestAnimationFrame(frame)
  }
})

onMounted(() => {
  syncRoutePage(route.name)
  pos.value = loadPos()
  // 语音驱动的跳页：旧页刚销毁 WebGL、新页在做过渡和离屏渲染，主线程最紧张。
  // 小球自己的 GL 初始化挪到过渡后的空闲帧，否则正好卡在对方说话时会造成断音。
  scheduleRendererInit()
  // 语音跳页过来的活动会话：接管状态与麦克风，用户可以直接继续说。
  if (isVoiceLive()) {
    voiceClient = getVoiceClient()
    sessionId = voiceRuntime.sessionId || sessionId
    voiceState.value = 'listening'
    micOn.value = voiceRuntime.micOn
    attachHandlers()
    sendPageContext(voiceClient)
  }
  document.addEventListener('pointerdown', onDocumentPointerDown, true)
  document.addEventListener('keydown', onKeydown)
  window.addEventListener('pointermove', onDocumentPointerMove, true)
  window.addEventListener('pointerup', onDocumentPointerUp, true)
  window.addEventListener('resize', onResize)
})

// 全局确认框点「确认结束」后，语音运行时已关闭连接；
// 这里复位小球的本地状态并收起面板（与 onClose 处理保持一致）。
const offVoiceEnded = onVoiceEvent((type) => {
  if (type !== 'voice_ended') return
  voiceClient = null
  micOn.value = false
  voiceState.value = 'idle'
  closeVoicePanel()
})

onBeforeUnmount(() => {
  disposed = true
  if (rendererIdle) {
    if (typeof window.cancelIdleCallback === 'function') window.cancelIdleCallback(rendererIdle)
    else window.clearTimeout(rendererIdle)
    rendererIdle = 0
  }
  cancelAnimationFrame(raf)
  window.clearTimeout(holdTimer)
  window.clearTimeout(pageHoldTimer)
  composerAnimation?.cancel()
  resizeObserver?.disconnect()
  document.removeEventListener('pointerdown', onDocumentPointerDown, true)
  document.removeEventListener('keydown', onKeydown)
  window.removeEventListener('pointermove', onDocumentPointerMove, true)
  window.removeEventListener('pointerup', onDocumentPointerUp, true)
  window.removeEventListener('resize', onResize)
  window.removeEventListener('pointermove', onOrbPointerMove)
  // 只撤销本页绑定：语音连接归全局运行时所有，页面切换不能把它关掉。
  unbindVoice?.()
  unbindVoice = null
  offVoiceEnded()
  voiceClient = null
  try { window.speechSynthesis?.cancel() } catch { /* ignore */ }
  renderer?.destroy()
  renderer = null
})
</script>

<template>
  <div ref="rootRef" class="floating-orb" :class="{ 'is-open': open, 'is-holding': holding, 'is-hidden': hidden }">
    <button
      ref="orbButtonRef"
      class="orb-hit"
      type="button"
      :aria-label="t('打开 Jarvis 输入，长按可关闭，可拖动')"
      :style="{ left: pos.x + 'px', top: pos.y + 'px' }"
      @pointerdown="onOrbPointerDown"
      @pointerenter="onOrbEnter"
      @pointerleave="onOrbLeave"
      @click="onOrbClick"
    >
      <canvas ref="canvasRef" class="orb-canvas" aria-hidden="true"></canvas>
      <span v-if="fallback" class="orb-fallback" aria-hidden="true"></span>
    </button>

    <button
      v-show="showActions"
      class="orb-action orb-action-mic"
      :class="{ 'is-active': micOn, 'is-busy': micBusy }"
      type="button"
      :disabled="micBusy"
      :aria-label="t('打开或关闭麦克风')"
      :title="t('麦克风开关')"
      :style="{ left: actionsBox.micLeft + 'px', top: actionsBox.top + 'px' }"
      @pointerenter="onActionsEnter"
      @pointerleave="onActionsLeave"
      @click="toggleMic"
    >
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <path d="M12 3v9m0 0a3 3 0 0 0 3-3V6a3 3 0 1 0-6 0v3a3 3 0 0 0 3 3Z" />
        <path d="M5 10a7 7 0 0 0 14 0M12 17v4M9 21h6" />
      </svg>
    </button>
    <button
      v-show="showActions"
      class="orb-action orb-action-exit"
      type="button"
      :aria-label="t('退出语音')"
      :title="t('退出语音')"
      :style="{ left: actionsBox.exitLeft + 'px', top: actionsBox.top + 'px' }"
      @pointerenter="onActionsEnter"
      @pointerleave="onActionsLeave"
      @click="hideOrb"
    >
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <path d="M12 3v8" />
        <path d="M7.5 6.3a7 7 0 1 0 9 0" />
      </svg>
    </button>

    <button
      v-show="showActions"
      class="orb-action orb-action-voice"
      :class="{ 'is-active': voicePanelOpen, 'is-busy': voiceBusy }"
      type="button"
      :disabled="voiceBusy"
      :aria-label="t('声音')"
      :aria-expanded="voicePanelOpen"
      :title="t('声音')"
      :style="{ left: actionsBox.voiceLeft + 'px', top: actionsBox.voiceTop + 'px' }"
      @pointerenter="onActionsEnter"
      @pointerleave="onActionsLeave"
      @click="toggleVoicePanel"
    >
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <path d="M4 9.5v5h3.6L12 18V6L7.6 9.5H4Z" />
        <path d="M15.8 9a4.3 4.3 0 0 1 0 6M18.4 6.6a8 8 0 0 1 0 10.8" />
      </svg>
    </button>

    <div
      v-if="voicePanelOpen"
      class="orb-voice-panel"
      role="menu"
      :aria-label="t('播报音色')"
      :style="{ left: voicePanelBox.left + 'px', top: voicePanelBox.top + 'px', width: voicePanelBox.width + 'px' }"
      @pointerenter="onActionsEnter"
      @pointerleave="onActionsLeave"
    >
      <p class="orb-voice-title">{{ t('播报音色') }}</p>
      <button
        v-for="item in voicePrefs.voices"
        :key="item.id"
        class="orb-voice-item"
        :class="{ 'is-current': item.id === voicePrefs.voice }"
        type="button"
        role="menuitemradio"
        :aria-checked="item.id === voicePrefs.voice"
        @click="chooseVoice(item.id)"
      >
        <span>{{ item.label }}</span>
        <svg
          v-if="item.id === voicePrefs.voice"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <path d="m5 12 5 5L20 7" />
        </svg>
      </button>
    </div>

    <button
      v-show="showClose && !open"
      class="orb-close"
      type="button"
      :aria-label="t('关闭语音球')"
      :style="{ left: closeBox.left + 'px', top: closeBox.top + 'px' }"
      @click="hideOrb"
    >
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true">
        <path d="M6 6l12 12M18 6 6 18" />
      </svg>
    </button>

    <Transition name="orb-sub">
      <section
        v-if="dialogOpen"
        class="orb-dialog"
        :class="{ 'is-below': dialogBelow }"
        :style="{
          left: dialogBox.left + 'px',
          top: dialogBox.top + 'px',
          width: dialogBox.width + 'px',
          maxHeight: dialogMaxHeight + 'px',
        }"
        role="log"
        aria-live="polite"
      >
        <header class="orb-dialog-head">
          <span class="orb-dialog-dot" :class="{ 'is-live': dialogThinking }" aria-hidden="true"></span>
          <span class="orb-dialog-title">{{ dialogThinking ? t('正在思考') : 'Jarvis' }}</span>
          <button
            class="orb-dialog-close"
            type="button"
            :aria-label="t('收起字幕')"
            :title="t('收起字幕')"
            @click="closeDialog"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" aria-hidden="true">
              <path d="M6 6l12 12M18 6 6 18" />
            </svg>
          </button>
        </header>
        <div ref="dialogLogRef" class="orb-dialog-log">
          <template v-for="turn in dialogTurns" :key="turn.id">
            <p v-if="turn.role === 'user'" class="orb-turn orb-turn-user">{{ turn.text }}</p>
            <p
              v-else
              class="orb-turn orb-turn-ai"
              :class="{ 'is-error': turn.error, 'is-streaming': turn.streaming }"
            >
              <span v-if="turn.text">{{ turn.text }}</span>
              <span v-else-if="turn.streaming" class="orb-typing" aria-hidden="true">
                <i></i><i></i><i></i>
              </span>
              <span v-if="turn.streaming && turn.text" class="orb-caret" aria-hidden="true"></span>
            </p>
          </template>
        </div>
      </section>
    </Transition>

    <form
      v-if="open"
      ref="composerRef"
      class="orb-composer"
      :style="{
        left: composerBox.left + 'px',
        top: composerBox.top + 'px',
        width: composerBox.width + 'px',
        transform: `translateY(${composerShift}px)`,
      }"
      @submit.prevent="submitText"
    >
      <button
        class="orb-mic"
        :class="{ 'is-on': micOn, [`is-${voiceState}`]: micOn }"
        type="button"
        :aria-pressed="micOn"
        :aria-label="micOn ? t('停止语音输入') : t('开始语音输入')"
        @click="toggleMic"
      >
        <svg v-if="micOn" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
          <rect x="7" y="7" width="10" height="10" rx="2" />
        </svg>
        <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M12 3v9m0 0a3 3 0 0 0 3-3V6a3 3 0 1 0-6 0v3a3 3 0 0 0 3 3Z" />
          <path d="M5 10a7 7 0 0 0 14 0M12 17v4M9 21h6" />
        </svg>
      </button>
      <input
        ref="inputRef"
        v-model="draft"
        class="orb-input"
        type="text"
        :placeholder="composerPlaceholder"
        autocomplete="off"
        spellcheck="false"
      />
    </form>
  </div>
</template>

<style scoped>
.floating-orb {
  position: fixed;
  inset: 0;
  z-index: 70;
  pointer-events: none;
}

.floating-orb.is-hidden {
  display: none;
}

.orb-hit {
  position: fixed;
  display: block;
  width: 72px;
  height: 72px;
  padding: 0;
  border: 0;
  border-radius: 50%;
  overflow: hidden;
  background: transparent;
  cursor: grab;
  pointer-events: auto;
  touch-action: none;
  filter: drop-shadow(0 14px 30px rgba(0, 0, 0, 0.22));
  transition: transform 180ms ease, opacity 200ms ease, filter 200ms ease;
  animation: orb-arrive 460ms cubic-bezier(0.22, 0.9, 0.24, 1) both;
}

.orb-hit:hover {
  transform: scale(1.03);
  filter: drop-shadow(0 18px 36px rgba(0, 0, 0, 0.26));
}

.orb-hit:active {
  cursor: grabbing;
}

.orb-hit:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 4px;
}

.orb-canvas,
.orb-fallback {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  border-radius: 50%;
}

.orb-canvas {
  display: block;
}

.orb-fallback {
  background:
    radial-gradient(circle at 32% 26%, rgba(255, 255, 255, 0.85) 0 6%, transparent 34%),
    radial-gradient(circle at 62% 72%, color-mix(in srgb, var(--accent) 30%, transparent), transparent 62%),
    color-mix(in srgb, var(--bg-card) 92%, var(--accent) 8%);
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.5),
    inset 0 -10px 20px rgba(0, 0, 0, 0.16);
}

.is-holding .orb-hit {
  transform: scale(1.07);
}

.is-open .orb-hit {
  opacity: 0;
  visibility: hidden;
  pointer-events: none;
  transition: none;
}

.orb-close {
  position: fixed;
  display: grid;
  place-items: center;
  width: 38px;
  height: 38px;
  padding: 0;
  border: 1px solid var(--border-subtle);
  border-radius: 50%;
  background: color-mix(in srgb, var(--bg-card) 86%, transparent);
  color: var(--text-secondary);
  cursor: pointer;
  pointer-events: auto;
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.5),
    0 10px 24px -14px rgba(0, 0, 0, 0.45);
  -webkit-backdrop-filter: blur(12px) saturate(1.3);
  backdrop-filter: blur(12px) saturate(1.3);
  transition: transform 120ms ease, color 150ms ease, border-color 150ms ease, background 150ms ease;
  animation: close-arrive 180ms ease-out both;
}

.orb-close:hover,
.orb-close:focus-visible {
  color: var(--text-primary);
  border-color: color-mix(in srgb, var(--accent) 40%, transparent);
  background: color-mix(in srgb, var(--bg-card) 70%, transparent);
  transform: translateY(-1px) scale(1.05);
}

.orb-close svg {
  width: 15px;
  height: 15px;
}

/* ---------------- 字幕 ---------------- */

/* 字幕与输入条同宽、尽量矮：用户消息是气泡，AI 回复直接铺在面板里。 */
.orb-dialog {
  position: fixed;
  z-index: 2;
  display: flex;
  flex-direction: column;
  max-height: min(34vh, 224px);
  padding: 7px 9px 9px;
  border: 1px solid color-mix(in srgb, var(--accent) 20%, var(--border-subtle));
  border-radius: 20px;
  background: color-mix(in srgb, var(--bg-card) 88%, transparent);
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.4),
    0 26px 60px -30px rgba(0, 0, 0, 0.55);
  -webkit-backdrop-filter: blur(22px) saturate(1.4);
  backdrop-filter: blur(22px) saturate(1.4);
  pointer-events: auto;
  transform: translateY(-100%);
  transform-origin: 50% 100%;
}

.orb-dialog.is-below {
  transform: none;
  transform-origin: 50% 0%;
}

/* 从输入条上沿「揭开」，文字不会被纵向拉伸。 */
.orb-sub-enter-active {
  transition:
    clip-path 320ms cubic-bezier(0.16, 1, 0.3, 1) 40ms,
    opacity 220ms ease 40ms;
}

.orb-sub-leave-active {
  transition:
    clip-path 170ms cubic-bezier(0.4, 0, 0.7, 1),
    opacity 130ms ease;
}

.orb-sub-enter-from,
.orb-sub-leave-to {
  clip-path: inset(100% 0 0 0 round 20px);
  opacity: 0;
}

.orb-dialog.is-below.orb-sub-enter-from,
.orb-dialog.is-below.orb-sub-leave-to {
  clip-path: inset(0 0 100% 0 round 20px);
}

.orb-dialog-head {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: none;
  padding: 0 0 6px 3px;
}

.orb-dialog-dot {
  width: 6px;
  height: 6px;
  flex: none;
  border-radius: 50%;
  background: var(--text-tertiary);
}

.orb-dialog-dot.is-live {
  background: var(--accent);
  animation: orb-dot 1.4s ease-in-out infinite;
}

.orb-dialog-title {
  flex: 1;
  min-width: 0;
  font-size: 11px;
  letter-spacing: 0.02em;
  color: var(--text-tertiary);
}

.orb-dialog-close {
  display: grid;
  place-items: center;
  flex: none;
  width: 22px;
  height: 22px;
  margin-left: auto;
  padding: 0;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: var(--text-tertiary);
  cursor: pointer;
  transition: color 140ms ease, background 140ms ease;
}

.orb-dialog-close:hover,
.orb-dialog-close:focus-visible {
  color: var(--text-primary);
  background: color-mix(in srgb, var(--text-primary) 8%, transparent);
}

.orb-dialog-close svg {
  width: 12px;
  height: 12px;
}

.orb-dialog-log {
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding-right: 2px;
  scrollbar-width: thin;
}

.orb-dialog-log::-webkit-scrollbar {
  width: 4px;
}

.orb-dialog-log::-webkit-scrollbar-thumb {
  border-radius: 2px;
  background: color-mix(in srgb, var(--text-tertiary) 45%, transparent);
}

.orb-turn {
  margin: 0;
  word-break: break-word;
}

.orb-turn-user {
  align-self: flex-end;
  max-width: 80%;
  margin-bottom: 7px;
  padding: 5px 10px;
  border-radius: 13px 13px 4px 13px;
  background: color-mix(in srgb, var(--accent) 13%, transparent);
  color: var(--text-primary);
  font-size: 12.5px;
  line-height: 1.5;
}

.orb-turn-ai {
  align-self: stretch;
  margin-bottom: 8px;
  padding: 0 2px;
  color: var(--text-primary);
  font-size: 12.8px;
  line-height: 1.58;
  white-space: pre-wrap;
}

.orb-turn-ai.is-error {
  color: var(--error);
}

/* 流式生成时稍淡，定稿后回到主文字色，避免和已完成的回复混在一起。 */
.orb-turn-ai.is-streaming {
  color: var(--text-secondary);
}

.orb-typing {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  height: 1.2em;
}

.orb-typing i {
  width: 4px;
  height: 4px;
  border-radius: 50%;
  background: currentColor;
  opacity: 0.3;
  animation: orb-typing 1.05s ease-in-out infinite;
}

.orb-typing i:nth-child(2) {
  animation-delay: 150ms;
}

.orb-typing i:nth-child(3) {
  animation-delay: 300ms;
}

.orb-caret {
  display: inline-block;
  width: 2px;
  height: 1em;
  margin-left: 2px;
  vertical-align: -2px;
  background: var(--accent);
  animation: orb-caret 1s steps(2) infinite;
}

@keyframes orb-typing {
  0%,
  70%,
  100% {
    opacity: 0.25;
    transform: translateY(0);
  }
  35% {
    opacity: 1;
    transform: translateY(-2px);
  }
}

@keyframes orb-caret {
  50% {
    opacity: 0;
  }
}

@keyframes orb-dot {
  0%,
  100% {
    opacity: 0.35;
  }
  50% {
    opacity: 1;
  }
}

.orb-composer {
  position: fixed;
  display: flex;
  align-items: center;
  gap: 10px;
  height: 54px;
  padding: 0 14px 0 8px;
  border: 1px solid color-mix(in srgb, var(--accent) 26%, var(--border-subtle));
  border-radius: 27px;
  background: color-mix(in srgb, var(--bg-card) 80%, transparent);
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.45),
    inset 0 -10px 24px rgba(0, 0, 0, 0.06),
    0 24px 60px -28px rgba(0, 0, 0, 0.5);
  -webkit-backdrop-filter: blur(20px) saturate(1.45);
  backdrop-filter: blur(20px) saturate(1.45);
  pointer-events: auto;
  transform-origin: center center;
  /* 字幕展开时用这条曲线下移让位：先快后慢，末端轻微回弹。 */
  transition: transform 340ms cubic-bezier(0.18, 0.89, 0.32, 1.06);
  will-change: transform;
}

.orb-mic {
  display: grid;
  place-items: center;
  flex: none;
  width: 38px;
  height: 38px;
  padding: 0;
  border: 1px solid var(--border-subtle);
  border-radius: 50%;
  background: color-mix(in srgb, var(--bg-secondary) 70%, transparent);
  color: var(--text-secondary);
  cursor: pointer;
  transition: color 150ms ease, border-color 150ms ease, background 150ms ease, transform 120ms ease;
}

.orb-mic:hover,
.orb-mic:focus-visible {
  color: var(--text-primary);
  border-color: color-mix(in srgb, var(--accent) 40%, transparent);
  transform: scale(1.04);
}

.orb-mic svg {
  width: 17px;
  height: 17px;
}

.orb-mic.is-on {
  color: #fff;
  background: var(--accent);
  border-color: var(--accent);
}

.orb-mic.is-on.is-listening {
  box-shadow: 0 0 0 4px color-mix(in srgb, var(--success) 18%, transparent);
  animation: mic-pulse 1.6s ease-in-out infinite;
}

.orb-mic.is-on.is-thinking {
  background: var(--warning);
  border-color: var(--warning);
}

.orb-mic.is-on.is-speaking {
  background: var(--accent-deep);
  border-color: var(--accent-deep);
}

.orb-input {
  width: 100%;
  border: 0;
  background: transparent;
  color: var(--text-primary);
  font: inherit;
  font-size: 13.5px;
  letter-spacing: 0.01em;
  outline: none;
}

.orb-input::placeholder {
  color: var(--text-tertiary);
}

@keyframes orb-arrive {
  from {
    opacity: 0;
    transform: translateY(14px) scale(0.78);
  }
  to {
    opacity: 1;
    transform: translateY(0) scale(1);
  }
}

@keyframes actions-in {
  from {
    opacity: 0;
    transform: translateY(4px) scale(0.92);
  }
  to {
    opacity: 1;
    transform: translateY(0) scale(1);
  }
}

@keyframes close-arrive {
  from {
    opacity: 0;
    transform: translateY(6px) scale(0.9);
  }
  to {
    opacity: 1;
    transform: translateY(0) scale(1);
  }
}

@keyframes mic-pulse {
  50% {
    box-shadow: 0 0 0 7px color-mix(in srgb, var(--success) 8%, transparent);
  }
}

.orb-action {
  position: fixed;
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
  padding: 0;
  border: 1px solid var(--border-subtle);
  border-radius: 50%;
  background: color-mix(in srgb, var(--bg-card) 88%, transparent);
  color: var(--text-secondary);
  cursor: pointer;
  pointer-events: auto;
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.5),
    0 10px 24px -14px rgba(0, 0, 0, 0.45);
  -webkit-backdrop-filter: blur(12px) saturate(1.3);
  backdrop-filter: blur(12px) saturate(1.3);
  transition: color 150ms ease, border-color 150ms ease, background 150ms ease, transform 120ms ease, opacity 150ms ease;
  animation: actions-in 160ms ease-out both;
}

.orb-action:hover,
.orb-action:focus-visible {
  color: var(--text-primary);
  border-color: color-mix(in srgb, var(--accent) 42%, transparent);
  transform: scale(1.06);
}

.orb-action.is-active {
  color: #fff;
  background: var(--accent);
  border-color: var(--accent);
}

.orb-action.is-active:hover {
  background: var(--accent-deep);
  border-color: var(--accent-deep);
}

.orb-action.is-busy {
  cursor: progress;
  opacity: 0.6;
}

.orb-action-exit:hover,
.orb-action-exit:focus-visible {
  color: var(--danger);
  border-color: color-mix(in srgb, var(--danger) 45%, transparent);
}

.orb-action svg {
  width: 15px;
  height: 15px;
}

.orb-action-voice.is-active {
  color: #fff;
  background: var(--accent);
  border-color: var(--accent);
}

.orb-voice-panel {
  position: fixed;
  z-index: 30;
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 8px;
  border: 1px solid var(--border-subtle);
  border-radius: 16px;
  background: color-mix(in srgb, var(--bg-card) 94%, transparent);
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.5),
    0 20px 44px -24px rgba(0, 0, 0, 0.5);
  -webkit-backdrop-filter: blur(16px) saturate(1.3);
  backdrop-filter: blur(16px) saturate(1.3);
  pointer-events: auto;
  animation: actions-in 160ms ease-out both;
}

.orb-voice-title {
  margin: 2px 8px 5px;
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.12em;
  text-transform: uppercase;
  color: var(--text-tertiary);
}

.orb-voice-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 9px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  color: var(--text-secondary);
  font-size: 13px;
  line-height: 1.2;
  text-align: left;
  cursor: pointer;
  transition: background 140ms ease, color 140ms ease;
}

.orb-voice-item:hover,
.orb-voice-item:focus-visible {
  background: color-mix(in srgb, var(--accent) 10%, transparent);
  color: var(--text-primary);
}

.orb-voice-item.is-current {
  color: var(--text-primary);
  font-weight: 600;
}

.orb-voice-item svg {
  width: 14px;
  height: 14px;
  flex: none;
  color: var(--accent);
}

@media (max-width: 720px) {
  .orb-close {
    width: 34px;
    height: 34px;
  }

  .orb-action {
    width: 32px;
    height: 32px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .orb-hit,
  .orb-close,
  .orb-composer,
  .orb-mic,
  .orb-action {
    animation: none;
    transition: none;
  }

  .orb-dialog,
  .orb-sub-enter-active,
  .orb-sub-leave-active {
    animation: none;
    transition: none;
  }
}
</style>
