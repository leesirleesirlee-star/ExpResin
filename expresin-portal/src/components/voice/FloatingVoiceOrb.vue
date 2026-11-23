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
  startMic as startVoiceMic,
  stopMic as stopVoiceMic,
  voiceRuntime,
} from '../../data/voiceRuntime.js'
import { PAGE_CATALOG, syncRoutePage, voicePage, voicePagePayload } from '../../data/voicePages.js'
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

const rootRef = ref(null)
const canvasRef = ref(null)
const orbButtonRef = ref(null)
const composerRef = ref(null)
const inputRef = ref(null)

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
  }
})

let actionHideTimer = 0

const closeBox = computed(() => ({
  left: clamp(pos.value.x + ORB_SIZE / 2 - 19, 8, Math.max(8, window.innerWidth - 46)),
  top: Math.max(8, pos.value.y - 46),
}))

const visualState = new GlassVoiceState()
let renderer = null
let raf = 0
let lastFrame = 0
let disposed = false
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
  if (open.value) return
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
  const levels = voiceClient?.getLevels?.() || { input: 0, output: 0 }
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
  composerAnimation?.cancel()
  composerAnimation = panel.animate(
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
  inputRef.value?.focus({ preventScroll: true })
}

function closeComposer() {
  if (!open.value) return
  stopMic()
  draft.value = ''
  const anim = composerAnimation
  if (!anim) {
    open.value = false
    return
  }
  try {
    anim.reverse()
  } catch {
    open.value = false
    return
  }
  anim.onfinish = () => {
    open.value = false
    composerAnimation = null
    orbButtonRef.value?.focus?.({ preventScroll: true })
  }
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

async function ensureVoiceClient() {
  // 跳页交接过来的活动会话：直接复用，不重连（这是语音不中断的关键）。
  if (
    isVoiceLive() &&
    getVoiceClient() &&
    (!pageSessionId.value || pageSessionId.value === voiceRuntime.sessionId)
  ) {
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
      toast.show(error?.message || t('语音服务暂时不可用，请稍后重试'), { tone: 'error' })
      voiceClient = null
      return null
    } finally {
      voiceConnecting = null
    }
  })()
  return voiceConnecting
}

function handleCaption({ role, text } = {}) {
  const clean = String(text || '').trim()
  if (!clean) return
  // 字幕的落库与广播由 voiceRuntime 统一处理，这里只更新气泡上的临时文本，避免重复入账。
  if (role === 'user') draft.value = clean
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
  if (response?.reply) speak(response.reply)
}

async function dispatchText(text) {
  emit('submit', text)
  // 有表单的页面把输入交给页面自己的处理器，和在中栏打字完全同一条链路。
  const typed = voicePage.value.onTypedText
  if (typeof typed === 'function') {
    try {
      await typed(text)
      return
    } catch (error) {
      console.warn('[FloatingVoiceOrb] page typed handler failed:', error)
    }
  }
  const client = await ensureVoiceClient()
  if (client?.ready && client.sendText(text)) return
  try {
    await httpAsk(text)
  } catch (error) {
    console.warn('[FloatingVoiceOrb] text backend unavailable:', error)
  }
}

function submitText() {
  const text = draft.value.trim()
  if (!text) return
  draft.value = ''
  closeComposer()
  void dispatchText(text)
}

/* ---------------- 关闭 / 呼出 ---------------- */

function hideOrb() {
  showClose.value = false
  open.value = false
  hidden.value = true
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
  if (open.value && !root.contains(event.target)) closeComposer()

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
  if (open.value) composerBox.value = computeComposerBox()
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
  initRenderer()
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
  window.addEventListener('pointermove', onDocumentPointerMove, true)
  window.addEventListener('pointerup', onDocumentPointerUp, true)
  window.addEventListener('resize', onResize)
})

onBeforeUnmount(() => {
  disposed = true
  cancelAnimationFrame(raf)
  window.clearTimeout(holdTimer)
  window.clearTimeout(pageHoldTimer)
  composerAnimation?.cancel()
  resizeObserver?.disconnect()
  document.removeEventListener('pointerdown', onDocumentPointerDown, true)
  window.removeEventListener('pointermove', onDocumentPointerMove, true)
  window.removeEventListener('pointerup', onDocumentPointerUp, true)
  window.removeEventListener('resize', onResize)
  window.removeEventListener('pointermove', onOrbPointerMove)
  // 只撤销本页绑定：语音连接归全局运行时所有，页面切换不能把它关掉。
  unbindVoice?.()
  unbindVoice = null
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

    <form
      v-if="open"
      ref="composerRef"
      class="orb-composer"
      :style="{ left: composerBox.left + 'px', top: composerBox.top + 'px', width: composerBox.width + 'px' }"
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
}
</style>
