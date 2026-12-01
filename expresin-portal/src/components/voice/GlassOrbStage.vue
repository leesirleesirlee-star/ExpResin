<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { GlassOrbRenderer } from './glass/glassRenderer.js'
import { GlassVoiceState } from './glass/glassState.js'
import { useTheme } from '../../composables/useTheme.js'
import { useI18n } from '../../composables/useI18n.js'

const props = defineProps({
  state: { type: String, default: 'idle' },
  messages: { type: Array, default: () => [] },
  interimUser: { type: String, default: '' },
  interimAssistant: { type: String, default: '' },
  fields: { type: Array, default: () => [] },
  missing: { type: Array, default: () => [] },
  progress: { type: Number, default: 0 },
  reasoningText: { type: String, default: '' },
  delegations: { type: Array, default: () => [] },
  connected: { type: Boolean, default: false },
  starting: { type: Boolean, default: false },
  micEnabled: { type: Boolean, default: false },
  previewing: { type: Boolean, default: false },
  textSending: { type: Boolean, default: false },
  reducedMotion: { type: Boolean, default: false },
  voices: { type: Array, default: () => [] },
  voice: { type: String, default: '' },
  speed: { type: Number, default: 1.25 },
  speedLabel: { type: String, default: '' },
  voiceRestarting: { type: Boolean, default: false },
  audioActive: { type: Boolean, default: false },
  errorText: { type: String, default: '' },
  engineLabel: { type: String, default: 'STEPAUDIO × DEEPSEEK' },
})

const emit = defineEmits(['start', 'end', 'toggle-mic', 'toggle-preview', 'send-text', 'update:voice', 'update:speed'])
const { theme } = useTheme()
const { t } = useI18n()
const canvasRef = ref(null)
const panelRef = ref(null)
const historyRef = ref(null)
const composerRef = ref(null)
const keyboardButtonRef = ref(null)
const historyButtonRef = ref(null)
const settingsButtonRef = ref(null)
const heroSoundButtonRef = ref(null)
const historyPanelRef = ref(null)
const settingsPanelRef = ref(null)
let composerAnimation = null
let keyboardClosing = false
const fallback = ref(false)
const expanded = ref(false)
const historyOpen = ref(false)
const keyboardOpen = ref(false)
const settingsOpen = ref(false)
const draftText = ref('')
const elapsedSeconds = ref(0)
let elapsedTimer = null

const visualState = new GlassVoiceState()
let renderer = null
let raf = 0
let disposed = false
let resizeObserver = null
let lastFrame = 0
let targetInput = 0
let targetOutput = 0
let bands = { low: 0, mid: 0, high: 0 }
let previousBodyOverflow = ''
let initIdle = 0

const quickPrompts = ['新建一个标定曲线实验', '记录今天的实验参数', '帮我检查还缺哪些信息']
const statusCopy = { idle: '待命', listening: '聆听中', thinking: '思考中', speaking: '播报中', muted: '已静音', error: '连接中断' }
const surfaceColor = computed(() => (theme.value === 'dark' ? '#171613' : '#f7f5f0'))
const stateLabel = computed(() => t(statusCopy[props.state] || '待命'))
const elapsedLabel = computed(() => `${String(Math.floor(elapsedSeconds.value / 60)).padStart(2, '0')}:${String(elapsedSeconds.value % 60).padStart(2, '0')}`)

function lastText(role) {
  for (let index = props.messages.length - 1; index >= 0; index -= 1) {
    const item = props.messages[index]
    if (item.role === role && item.text) return item.text
  }
  return ''
}

const captionUser = computed(() => props.interimUser || lastText('user'))
const captionAssistant = computed(() => props.interimAssistant || lastText('assistant'))
const activeCaption = computed(() => {
  if (props.interimAssistant) return { role: 'Jarvis', text: props.interimAssistant, pending: true }
  if (props.interimUser) return { role: '你', text: props.interimUser, pending: true }
  if (captionAssistant.value) return { role: 'Jarvis', text: captionAssistant.value, pending: false }
  if (captionUser.value) return { role: '你', text: captionUser.value, pending: false }
  // 空会话不显示任何占位文案。
  return { role: '', text: '', pending: false }
})
const secondaryCaption = computed(() => {
  if (activeCaption.value.role === 'Jarvis' && captionUser.value) return { role: '你', text: captionUser.value }
  if (activeCaption.value.role === '你' && captionAssistant.value) return { role: 'Jarvis', text: captionAssistant.value }
  return null
})

function mapVisualState(state) {
  return ['idle', 'listening', 'thinking', 'speaking'].includes(state) ? state : 'idle'
}

function setExpanded(open) {
  if (expanded.value === open) return
  expanded.value = open
  historyOpen.value = false
  settingsOpen.value = false
  historyBubble.reset()
  settingsBubble.reset()
  if (!open) {
    keyboardOpen.value = false
    keyboardClosing = false
    composerAnimation?.cancel()
    composerAnimation = null
  }
  visualState.setDialog(open)
}

function openSurface() { setExpanded(true) }
function closeSurface() { setExpanded(false) }
function startConversation() {
  openSurface()
  emit('start')
}
function startVoice() {
  if (settingsOpen.value) closeSettings()
  // 已连接时这个键就是麦克风开关：再点静音，再点恢复。
  if (props.connected) {
    emit('toggle-mic')
    return
  }
  emit('start')
}
function exitVoice() {
  if (settingsOpen.value) closeSettings()
  emit('end')
}
function usePrompt(text) {
  openSurface()
  emit('send-text', text)
}
function onCanvasClick(event) {
  if (event.button !== 0) return
  if (!expanded.value) {
    const canvas = canvasRef.value
    if (!canvas) return
    const width = canvas.clientWidth
    const height = canvas.clientHeight
    const ballWidth = renderer?.options?.ballWidth || 330
    const offsetY = renderer?.options?.centerOffsetY || 0
    // 只有点在语音球（含呼吸余量）范围内才展开，避免整屏误触。
    const radius = Math.min(ballWidth, width) * 0.5 * 1.1
    const dx = event.offsetX - width / 2
    const dy = event.offsetY - (height / 2 - offsetY)
    if (dx * dx + dy * dy > radius * radius) return
  }
  setExpanded(!expanded.value)
}
function submitText() {
  const clean = draftText.value.trim()
  if (!clean || props.textSending) return
  emit('send-text', clean)
  draftText.value = ''
}
function toggleKeyboard() {
  if (keyboardOpen.value) {
    closeKeyboard()
    return
  }
  if (keyboardClosing) return
  keyboardOpen.value = true
  nextTick(() => {
    playComposerBubble()
    document.getElementById('jarvis-text-input')?.focus({ preventScroll: true })
  })
}

// 计算输入框从“键盘”键冒出（或缩回）所需的关键帧：
// 起点与按键等大（圆形），随后上浮并横向展开到最终尺寸。
function bubbleFrames(el, button) {
  const c = el.getBoundingClientRect()
  const b = button.getBoundingClientRect()
  if (!c.width || !c.height) return null
  const dx = b.left + b.width / 2 - (c.left + c.width / 2)
  const dy = b.top + b.height / 2 - (c.top + c.height / 2)
  const sx = Math.max(0.04, Math.min(1, b.width / c.width))
  const sy = Math.max(0.04, Math.min(1, b.height / c.height))
  return [
    { transform: `translate(${dx}px, ${dy}px) scale(${sx}, ${sy})`, borderRadius: '999px', opacity: 0 },
    { transform: `translate(${dx * 0.35}px, ${dy * 0.35}px) scale(${Math.min(1, sx * 3.2)}, ${Math.min(1, sy * 1.04)})`, borderRadius: '24px', opacity: 1, offset: 0.38 },
    { transform: 'translate(0, 0) scale(1, 1)', borderRadius: '12px', opacity: 1 },
  ]
}

const bubbleDuration = 460
const bubbleEasing = 'cubic-bezier(.22,.9,.24,1)'

function playComposerBubble() {
  const composer = composerRef.value
  const button = keyboardButtonRef.value
  if (!composer || !button || props.reducedMotion) return
  composerAnimation?.cancel()
  composerAnimation = null
  const frames = bubbleFrames(composer, button)
  if (!frames) return
  composerAnimation = composer.animate(frames, { duration: bubbleDuration, easing: bubbleEasing })
  composerAnimation.onfinish = () => { composerAnimation = null }
}

// 再次点击“键盘”键时倒放同一段气泡动画，结束后再卸载输入框。
function closeKeyboard() {
  if (!keyboardOpen.value || keyboardClosing) return
  const composer = composerRef.value
  const button = keyboardButtonRef.value
  if (!composer || !button || props.reducedMotion) {
    keyboardOpen.value = false
    return
  }
  keyboardClosing = true
  document.getElementById('jarvis-text-input')?.blur()

  let anim = null
  if (composerAnimation && composerAnimation.playState === 'running') {
    anim = composerAnimation
    anim.reverse()
  } else {
    const frames = bubbleFrames(composer, button)
    if (frames) {
      anim = composer.animate(frames, {
        duration: bubbleDuration,
        easing: bubbleEasing,
        direction: 'reverse',
        fill: 'forwards',
      })
    }
  }

  const finish = () => {
    keyboardClosing = false
    composerAnimation = null
    keyboardOpen.value = false
  }
  if (anim) {
    composerAnimation = anim
    anim.onfinish = finish
  } else {
    finish()
  }
}

// 记录 / 声音面板复用同一套气泡动画：从各自按键处冒出，关闭时倒放收回。
function createPanelBubble(open, panelRef, buttonRef) {
  const resolveButton = () => (typeof buttonRef === 'function' ? buttonRef() : buttonRef.value)
  const ctrl = { anim: null, closing: false }

  function playIn() {
    const panel = panelRef.value
    const button = resolveButton()
    if (!panel || !button || props.reducedMotion) return
    ctrl.anim?.cancel()
    ctrl.anim = null
    const frames = bubbleFrames(panel, button)
    if (!frames) return
    ctrl.anim = panel.animate(frames, { duration: bubbleDuration, easing: bubbleEasing })
    ctrl.anim.onfinish = () => { ctrl.anim = null }
  }

  function toggle() {
    if (open.value) {
      close()
      return
    }
    if (ctrl.closing) return
    open.value = true
    nextTick(playIn)
  }

  function close() {
    if (!open.value || ctrl.closing) return
    const panel = panelRef.value
    const button = resolveButton()
    if (!panel || !button || props.reducedMotion) {
      open.value = false
      return
    }
    ctrl.closing = true
    let anim = null
    if (ctrl.anim && ctrl.anim.playState === 'running') {
      anim = ctrl.anim
      anim.reverse()
    } else {
      const frames = bubbleFrames(panel, button)
      if (frames) {
        anim = panel.animate(frames, {
          duration: bubbleDuration,
          easing: bubbleEasing,
          direction: 'reverse',
          fill: 'forwards',
        })
      }
    }
    const finish = () => {
      ctrl.closing = false
      ctrl.anim = null
      open.value = false
    }
    if (anim) {
      ctrl.anim = anim
      anim.onfinish = finish
    } else {
      finish()
    }
  }

  function reset() {
    ctrl.closing = false
    ctrl.anim?.cancel()
    ctrl.anim = null
  }

  return { toggle, close, reset }
}

const historyBubble = createPanelBubble(historyOpen, historyPanelRef, historyButtonRef)
function settingsButtonEl() {
  return expanded.value ? settingsButtonRef.value : heroSoundButtonRef.value
}
const settingsBubble = createPanelBubble(settingsOpen, settingsPanelRef, settingsButtonEl)
const toggleHistory = () => historyBubble.toggle()
const closeHistory = () => historyBubble.close()
const toggleSettings = () => settingsBubble.toggle()
const closeSettings = () => settingsBubble.close()

// 音色/速度面板弹出后，点击框外任意区域也走倒放收回。
function closeSettingsOnOutside(event) {
  if (!settingsOpen.value) return
  const panel = settingsPanelRef.value
  const button = settingsButtonRef.value
  if (!panel) return
  if (panel.contains(event.target) || button?.contains(event.target) || heroSoundButtonRef.value?.contains(event.target)) return
  closeSettings()
}

watch(settingsOpen, (open) => {
  if (open) document.addEventListener('pointerdown', closeSettingsOnOutside, true)
  else document.removeEventListener('pointerdown', closeSettingsOnOutside, true)
})

onBeforeUnmount(() => document.removeEventListener('pointerdown', closeSettingsOnOutside, true))
function endConversation() {
  emit('end')
  keyboardOpen.value = false
  keyboardClosing = false
  composerAnimation?.cancel()
  composerAnimation = null
  historyOpen.value = false
  settingsOpen.value = false
  historyBubble.reset()
  settingsBubble.reset()
}

// 缓存上一次写入的值：值没变就不碰 DOM，避免 60fps 下每帧写 6 个 style 触发 style recalc。
// 位移用 transform（合成层），left/top 固定 0，不再每帧写布局属性。
let lastPanel = null

function syncPanel() {
  const panel = panelRef.value
  if (!panel || !renderer || fallback.value) return
  const rect = renderer.contentRectCss()
  const p = Math.max(0, Math.min(1, rect.progress))
  const opacity = p <= 0.52 ? 0 : Math.min(1, (p - 0.52) / 0.34)
  const full = expanded.value && p > 0.5

  // 0.5px 精度：过渡期仍平滑，静止期归零后不再重复写。
  const x = full ? 0 : Math.round(rect.x * 2) / 2
  const y = full ? 0 : Math.round(rect.y * 2) / 2
  const w = full ? '100vw' : `${rect.width}px`
  const h = full ? '100dvh' : `${rect.height}px`

  if (!lastPanel) lastPanel = { x: NaN, y: NaN, w: '', h: '', visible: null, interactive: null, opacity: -1 }
  if (lastPanel.x !== x || lastPanel.y !== y) {
    panel.style.transform = `translate3d(${x}px, ${y}px, 0)`
    lastPanel.x = x
    lastPanel.y = y
  }
  if (lastPanel.w !== w) {
    panel.style.width = w
    lastPanel.w = w
  }
  if (lastPanel.h !== h) {
    panel.style.height = h
    lastPanel.h = h
  }

  const visible = opacity > 0.02
  const interactive = opacity > 0.72
  if (lastPanel.visible !== visible) {
    panel.style.visibility = visible ? 'visible' : 'hidden'
    lastPanel.visible = visible
  }
  if (lastPanel.interactive !== interactive) {
    panel.style.pointerEvents = interactive ? 'auto' : 'none'
    lastPanel.interactive = interactive
  }
  if (Math.abs(lastPanel.opacity - opacity) > 0.004) {
    panel.style.opacity = String(opacity)
    lastPanel.opacity = opacity
  }
}

function frame(now) {
  if (disposed) return
  raf = requestAnimationFrame(frame)
  if (!lastFrame) lastFrame = now
  const dt = Math.min(0.05, Math.max(0, (now - lastFrame) / 1000))
  lastFrame = now
  const reduced = props.reducedMotion ? 0.35 : 1
  bands = {
    low: Math.min(1, targetInput * 0.9),
    mid: Math.min(1, (targetInput + targetOutput) * 0.5),
    high: Math.min(1, targetOutput * 0.8),
  }
  const channels = visualState.step(dt * reduced, bands)
  channels.audio = bands
  renderer.setFrame(channels, now / 1000)
  renderer.render()
  syncPanel()
}

function setLevels(inputLevel = 0, outputLevel = 0) {
  targetInput = Math.max(0, Math.min(1, Number(inputLevel) || 0))
  targetOutput = Math.max(0, Math.min(1, Number(outputLevel) || 0))
}

function onKeydown(event) {
  if (event.key === 'Escape' && expanded.value) {
    if (historyOpen.value) closeHistory()
    else if (settingsOpen.value) closeSettings()
    else if (keyboardOpen.value) closeKeyboard()
    else closeSurface()
  }
}

function syncCenterOffset() {
  const canvas = canvasRef.value
  if (!canvas || !renderer) return
  const rect = canvas.getBoundingClientRect()
  if (!rect.height) return
  const delta = rect.top + rect.height / 2 - window.innerHeight / 2
  renderer.options.centerOffsetY = Math.max(-120, Math.min(160, delta))
}

/** 空闲帧再建 GL：进入 /jarvis 时路由过渡（新旧页并存）正抢主线程，这里让一让。 */
function scheduleInit() {
  const start = () => {
    initIdle = 0
    if (!disposed) init()
  }
  if (typeof window.requestIdleCallback === 'function') {
    initIdle = window.requestIdleCallback(start, { timeout: 1200 })
    return
  }
  initIdle = window.setTimeout(start, 220)
}

async function init() {
  await nextTick()
  if (disposed) return
  visualState.select(mapVisualState(props.state))
  try {
    renderer = new GlassOrbRenderer(canvasRef.value, {
      ballWidth: 330,
      dialogWidth: 860,
      dialogHeight: 540,
      // 全屏展开时玻璃面直接铺满视口：margin 会从四周内缩一圈，
      // 并在边缘投出高光带，看起来像一圈边框，这里归零。
      margin: 0,
      cornerMax: 0,
      fullscreen: true,
    })
    await renderer.init()
    if (disposed) {
      renderer?.destroy()
      renderer = null
      return
    }
    renderer.setBackground(surfaceColor.value)
    syncCenterOffset()
    resizeObserver = new ResizeObserver(() => {
      syncCenterOffset()
      renderer?.resize()
    })
    resizeObserver.observe(canvasRef.value)
    lastFrame = performance.now()
    raf = requestAnimationFrame(frame)
  } catch (error) {
    console.warn('[GlassOrbStage] WebGL2 fallback:', error)
    fallback.value = true
    renderer?.destroy()
    renderer = null
  }
}

watch(() => props.state, (state) => visualState.select(mapVisualState(state)))
watch(surfaceColor, (color) => renderer?.setBackground(color))
watch(expanded, async (open) => {
  if (open) {
    previousBodyOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
  } else {
    document.body.style.overflow = previousBodyOverflow
  }
  await nextTick()
  syncCenterOffset()
  renderer?.resize()
})
watch(() => props.connected, (online) => {
  if (elapsedTimer) clearInterval(elapsedTimer)
  elapsedTimer = null
  if (online) {
    elapsedSeconds.value = 0
    elapsedTimer = setInterval(() => { elapsedSeconds.value += 1 }, 1000)
  }
})
watch(() => [props.messages.length, props.interimUser, props.interimAssistant], async () => {
  await nextTick()
  if (historyRef.value) historyRef.value.scrollTop = historyRef.value.scrollHeight
})

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  scheduleInit()
})
onBeforeUnmount(() => {
  disposed = true
  if (initIdle) {
    if (typeof window.cancelIdleCallback === 'function') window.cancelIdleCallback(initIdle)
    else window.clearTimeout(initIdle)
    initIdle = 0
  }
  cancelAnimationFrame(raf)
  resizeObserver?.disconnect()
  window.removeEventListener('keydown', onKeydown)
  if (elapsedTimer) clearInterval(elapsedTimer)
  document.body.style.overflow = previousBodyOverflow
  renderer?.destroy()
  renderer = null
})

defineExpose({ setLevels, open: openSurface, close: closeSurface })
</script>

<template>
  <div class="glass-stage" :class="[{ 'is-open': expanded, 'is-fallback': fallback, 'is-dark': theme === 'dark' }, `is-${state}`]">
    <canvas ref="canvasRef" class="glass-canvas" :aria-label="t('Siri 语音球，点击展开全屏字幕会话')" @click="onCanvasClick"></canvas>

    <div v-show="!expanded" class="orb-hero">
      <div class="hero-content">
        <div class="hero-prompts" :aria-label="t('指令示例')">
          <button v-for="prompt in quickPrompts" :key="prompt" type="button" @click="usePrompt(prompt)">{{ t(prompt) }}<span aria-hidden="true">↗</span></button>
        </div>
        <div class="hero-actions">
          <button class="hero-icon hero-icon--primary" :class="{ 'is-live': connected && micEnabled }" type="button" :aria-label="connected ? (micEnabled ? t('静音') : t('恢复')) : t('开始语音')" :disabled="starting" @click="startVoice">
            <svg v-if="!connected || micEnabled" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3v9m0 0a3 3 0 0 0 3-3V6a3 3 0 1 0-6 0v3a3 3 0 0 0 3 3Z" /><path d="M5 10a7 7 0 0 0 14 0M12 17v4M9 21h6" /></svg>
            <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 4l16 16M9 5a3 3 0 0 1 6 0v5M5 10a7 7 0 0 0 11 5.7M12 17v4M9 21h6" /></svg>
          </button>
          <button ref="heroSoundButtonRef" class="hero-icon" :class="{ 'is-active': settingsOpen }" type="button" :aria-expanded="settingsOpen" :aria-label="t('播报音色与速度')" @click="toggleSettings">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h10m4 0h2M4 17h2m4 0h10M14 4v6M6 14v6" /></svg>
          </button>
          <button class="hero-icon" type="button" :aria-label="t('结束语音')" @click="exitVoice">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18" /></svg>
          </button>
                </div>
      </div>
    </div>

    <button v-if="fallback" class="fallback-orb" type="button" :class="{ 'is-hidden': expanded }" @click="openSurface">
      <span class="fallback-orb__wave"></span><span class="fallback-orb__shine"></span>
    </button>

    <section
      ref="panelRef"
      class="glass-panel"
      :aria-hidden="!expanded"
      :inert="!expanded"
      role="dialog"
      aria-modal="true"
      :aria-label="t('Jarvis 全屏字幕会话')"
      @click.stop
      @pointerdown.stop
    >
      <div class="session-layout">
        <header class="session-head">
          <span class="session-live"><i aria-hidden="true"></i>JARVIS</span>
          <div class="session-identity">
            <h2>{{ t('语音字幕') }}</h2>
            <p class="session-state" :class="'is-' + state">
              <i aria-hidden="true"></i>
              <span>{{ stateLabel }}</span>
              <span v-if="connected" class="session-elapsed">· {{ elapsedLabel }}</span>
            </p>
          </div>
          <button class="session-close" type="button" :aria-label="t('收起全屏字幕')" @click="closeSurface">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18" /></svg>
          </button>
        </header>

        <div v-if="errorText" class="session-error" role="alert">{{ errorText }}</div>

        <main class="caption-stage" aria-live="polite">
          <template v-if="activeCaption.text">
            <span class="caption-role" :class="{ 'is-pending': activeCaption.pending }">{{ t(activeCaption.role) }}</span>
            <p class="primary-caption" :class="{ 'is-pending': activeCaption.pending }">{{ activeCaption.text }}</p>
            <div v-if="secondaryCaption" class="secondary-caption"><span>{{ t(secondaryCaption.role) }}</span><p>{{ secondaryCaption.text }}</p></div>
          </template>
        </main>

        <div class="composer-slot" :class="{ 'has-history': historyOpen }">
          <form v-if="keyboardOpen" ref="composerRef" class="session-composer" @submit.prevent="submitText">
            <label class="sr-only" for="jarvis-text-input">{{ t('给 Jarvis 输入文字') }}</label>
            <input id="jarvis-text-input" v-model="draftText" type="text" :placeholder="t('补充实验信息，按 Enter 发送…')" :disabled="textSending" />
            <button type="submit" :disabled="!draftText.trim() || textSending" :aria-label="t('发送文字')"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="m4 4 17 8-17 8 3-8-3-8Zm3 8h14" /></svg></button>
          </form>
        </div>

        <footer class="session-dock">
          <div class="dock-buttons">
            <button v-if="!connected" class="dock-button dock-button--primary" type="button" :disabled="starting" @click="startConversation">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M12 3v9m0 0a3 3 0 0 0 3-3V6a3 3 0 1 0-6 0v3a3 3 0 0 0 3 3Z" /><path d="M5 10a7 7 0 0 0 14 0M12 17v4M9 21h6" /></svg><span>{{ starting ? t('连接中') : t('开始') }}</span>
            </button>
            <button v-else class="dock-button dock-button--primary" :class="{ 'is-muted': !micEnabled, 'is-live': micEnabled }" type="button" @click="emit('toggle-mic')">
              <svg v-if="micEnabled" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M12 3v9m0 0a3 3 0 0 0 3-3V6a3 3 0 1 0-6 0v3a3 3 0 0 0 3 3Z" /><path d="M5 10a7 7 0 0 0 14 0M12 17v4M9 21h6" /></svg>
              <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M4 4l16 16M9 5a3 3 0 0 1 6 0v5M5 10a7 7 0 0 0 11 5.7M12 17v4M9 21h6" /></svg>
              <span>{{ micEnabled ? t('静音') : t('恢复') }}</span>
            </button>
            <button ref="keyboardButtonRef" class="dock-button" :class="{ 'is-active': keyboardOpen }" type="button" :aria-pressed="keyboardOpen" @click="toggleKeyboard"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M3 6h18v12H3zM7 10h.01M11 10h.01M15 10h.01M7 14h10" /></svg><span>{{ t('键盘') }}</span></button>
            <button ref="historyButtonRef" class="dock-button" :class="{ 'is-active': historyOpen }" type="button" :aria-pressed="historyOpen" @click="toggleHistory"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M5 5h14v14H5zM8 9h8M8 13h6" /></svg><span>{{ t('记录') }}</span></button>
            <button ref="settingsButtonRef" class="dock-button" :class="{ 'is-active': settingsOpen }" type="button" :aria-pressed="settingsOpen" @click="toggleSettings"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M4 7h10m4 0h2M4 17h2m4 0h10M14 4v6M6 14v6" /></svg><span>{{ t('声音') }}</span></button>
            <button class="dock-button dock-button--end" type="button" :disabled="!connected" @click="endConversation"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18" /></svg><span>{{ t('结束') }}</span></button>
          </div>
        </footer>
      </div>

      <aside v-if="historyOpen" ref="historyPanelRef" class="history-panel" :aria-label="t('完整转写记录')">
        <header><div><span>TRANSCRIPT</span><h3>{{ t('对话记录') }}</h3></div><button type="button" :aria-label="t('关闭对话记录')" @click="closeHistory">×</button></header>
        <div ref="historyRef" class="history-scroll">
          <p v-if="!messages.length" class="history-empty">{{ t('还没有对话内容。') }}</p>
          <article v-for="message in messages" :key="message.id" :class="`history-message--${message.role}`"><span>{{ message.role === 'user' ? t('你') : 'Jarvis' }} · {{ message.time }}</span><p>{{ message.text }}</p></article>
          <article v-if="interimUser" class="history-message--user is-pending"><span>{{ t('你') }} · {{ t('正在转写') }}</span><p>{{ interimUser }}</p></article>
          <article v-if="interimAssistant" class="history-message--assistant is-pending"><span>Jarvis · {{ t('正在回答') }}</span><p>{{ interimAssistant }}</p></article>
        </div>
      </aside>

    </section>
    <aside v-if="settingsOpen" ref="settingsPanelRef" class="settings-panel">
        <label>{{ t('播报音色') }}<select :value="voice" :disabled="starting || voiceRestarting" @change="emit('update:voice', $event.target.value)"><option v-for="item in voices" :key="item.id" :value="item.id">{{ t(item.label) }}</option></select></label>
        <label>{{ t('播报速度') }} <b>{{ speedLabel }}</b><input type="range" min="0.9" max="1.5" step="0.05" :value="speed" :disabled="starting" @input="emit('update:speed', $event.target.value)" /></label>
        <p>{{ t('切换音色会重新连接，当前转写保留。') }}</p>
    </aside>

  </div>
</template>

<style scoped>
.glass-stage { position: relative; width: 100%; height: 100%; min-height: 740px; overflow: hidden; color: var(--ink);
  --ink: var(--text-primary);
  --ink-2: var(--text-secondary);
  --ink-3: var(--text-tertiary);
  --ink-4: var(--text-disabled);
  --line: var(--border-subtle);
  --line-strong: var(--border-strong);
  --bg: var(--bg-page);
  --raised: var(--bg-tertiary);
  --panel-solid: var(--bg-card);
  --accent-soft: var(--accent-bg);
  --accent-border: color-mix(in srgb, var(--accent) 38%, transparent);
  --accent-deep: color-mix(in srgb, var(--accent) 72%, var(--text-primary));
  --danger: var(--error);
  --danger-soft: var(--error-bg);
  --danger-border: color-mix(in srgb, var(--error) 38%, transparent);
  --warn: var(--warning);
  --warn-soft: var(--warning-bg);
  background: var(--bg);
}
.glass-stage.is-open { position: fixed; inset: 0; z-index: 1000; width: 100vw; height: 100dvh; min-height: 0; background: var(--bg); }
.glass-canvas { position: absolute; inset: 0; z-index: 1; display: block; width: 100%; height: 100%; cursor: pointer; touch-action: manipulation; }
.orb-hero { position: absolute; inset: 0; z-index: 3; pointer-events: none; }
.stage-kicker { position: absolute; top: 26px; left: 50%; display: inline-flex; align-items: center; gap: 8px; transform: translateX(-50%); color: var(--ink-3); font-size: 11px; font-weight: 500; letter-spacing: .08em; white-space: nowrap; }
.stage-kicker i { width: 6px; height: 6px; border-radius: 50%; background: var(--ink-4); }
.stage-kicker i.is-live { background: var(--accent); box-shadow: 0 0 0 4px var(--accent-soft); }
.hero-content { position: absolute; right: 20px; bottom: 18px; left: 20px; display: flex; flex-direction: column; align-items: center; text-align: center; }
.hero-state { display: inline-flex; align-items: center; min-height: 24px; padding: 0 10px; border-radius: 999px; background: var(--raised); color: var(--ink-2); font-size: 10px; font-weight: 550; }
.hero-state--listening,.hero-state--speaking { background: var(--accent-soft); color: var(--accent-deep); }
.hero-state--thinking { background: var(--warn-soft); color: var(--warn); }
.hero-content h1 { margin: 12px 0 0; color: var(--ink); font-size: clamp(30px,3.2vw,36px); font-weight: 600; line-height: 1.16; letter-spacing: -.035em; text-wrap: balance; }
.hero-content > p { max-width: 520px; margin: 9px 0 0; color: var(--ink-2); font-size: 13px; line-height: 1.6; text-wrap: pretty; }
.hero-prompts { display: flex; flex-wrap: wrap; justify-content: center; gap: 8px; margin-top: 14px; pointer-events: auto; }
.hero-prompts button { display: inline-flex; align-items: center; gap: 10px; min-height: 36px; padding: 0 14px; border: 1px solid var(--line); border-radius: 999px; background: var(--glass-bg); color: var(--ink-2); font-size: 11px; cursor: pointer; backdrop-filter: blur(12px); transition: transform 100ms ease-out,background 160ms ease,border-color 160ms ease; }
.hero-prompts button:hover { border-color: var(--line-strong); background: var(--raised); color: var(--accent-deep); }
.hero-prompts button:active,.hero-icon:active,.dock-button:active { transform: scale(.97); }
.hero-actions { display: flex; align-items: center; justify-content: center; gap: 12px; margin-top: 26px; pointer-events: auto; }
.hero-icon { display: grid; place-items: center; width: 40px; height: 40px; padding: 10px; border: 1px solid var(--line); border-radius: 50%; background: color-mix(in srgb, var(--panel-solid) 88%, transparent); color: var(--ink-2); cursor: pointer; transition: transform 100ms ease-out, color 150ms ease, background 180ms ease, border-color 180ms ease, box-shadow 180ms ease; }
.hero-icon svg { width: 18px; height: 18px; }
.hero-icon:hover, .hero-icon:focus-visible { background: linear-gradient(160deg, rgba(255,255,255,.36), rgba(255,255,255,0) 48%), color-mix(in srgb, var(--panel-solid) 55%, transparent); border-color: color-mix(in srgb, var(--accent) 40%, var(--line)); box-shadow: inset 0 1px 0 rgba(255,255,255,.6), inset 0 -8px 16px color-mix(in srgb, var(--accent) 10%, transparent), 0 10px 24px -12px color-mix(in srgb, var(--accent) 55%, transparent); transform: translateY(-2px) scale(1.04); -webkit-backdrop-filter: blur(12px) saturate(1.35); backdrop-filter: blur(12px) saturate(1.35); }
.hero-icon:disabled { opacity: .42; cursor: not-allowed; }
.hero-icon.is-active { border-color: var(--accent-border); background: var(--accent-soft); color: var(--accent-deep); }
.hero-icon--primary { border-color: color-mix(in srgb, var(--panel-solid) 62%, var(--line)); background: color-mix(in srgb, var(--panel-solid) 38%, transparent); color: var(--ink-2); box-shadow: inset 0 1px 0 rgba(255,255,255,.34); -webkit-backdrop-filter: blur(10px) saturate(1.2); backdrop-filter: blur(10px) saturate(1.2); }
.hero-icon--primary:hover, .hero-icon--primary:focus-visible { border-color: color-mix(in srgb, var(--accent) 46%, var(--line)); background: color-mix(in srgb, var(--panel-solid) 62%, transparent); color: var(--accent-deep); box-shadow: inset 0 1px 0 rgba(255,255,255,.5), 0 10px 24px -14px color-mix(in srgb, var(--accent) 55%, transparent); -webkit-backdrop-filter: blur(12px) saturate(1.3); backdrop-filter: blur(12px) saturate(1.3); }
.hero-icon--primary.is-live { border-color: var(--accent-deep); background: var(--accent); color: #fff; box-shadow: 0 6px 18px -8px color-mix(in srgb, var(--accent) 70%, transparent); -webkit-backdrop-filter: none; backdrop-filter: none; }
.hero-icon--primary.is-live:hover, .hero-icon--primary.is-live:focus-visible { border-color: var(--accent-deep); background: var(--accent-deep); color: #fff; box-shadow: inset 0 1px 0 rgba(255,255,255,.4), 0 12px 26px -12px color-mix(in srgb, var(--accent) 70%, transparent); }
.hero-content > small { margin-top: 12px; color: var(--ink-3); font-size: 9px; }
.is-muted:not(.is-open) .glass-canvas,.is-error:not(.is-open) .glass-canvas { filter: grayscale(.78) saturate(.35); }
.glass-panel { position: absolute; z-index: 5; top: 0; left: 0; overflow: visible; opacity: 0; visibility: hidden; color: var(--ink); will-change: transform; }
.session-layout { display: flex; flex-direction: column; width: 100%; height: 100%; }
.is-open .session-layout { padding: 24px clamp(20px, 4vw, 56px); }
.session-head { position: relative; display: grid; place-items: center; flex: none; padding: 6px 4px 14px; border-bottom: 1px solid var(--line); }
.session-live { position: absolute; top: 6px; left: 4px; display: inline-flex; align-items: center; gap: 6px; padding: 4px 8px; border: 1px solid var(--line); border-radius: 7px; background: color-mix(in srgb, var(--panel-solid) 70%, transparent); color: var(--ink-3); font-family: var(--font-mono); font-size: 8px; letter-spacing: .08em; }
.session-live i { width: 5px; height: 5px; border-radius: 50%; background: var(--accent); box-shadow: 0 0 0 2px color-mix(in srgb, var(--accent) 18%, transparent); }
.session-identity { display: flex; flex-direction: column; align-items: center; gap: 5px; text-align: center; }
.session-identity h2 { margin: 0; font-size: 14px; font-weight: 650; letter-spacing: .02em; }
.session-state { display: inline-flex; align-items: center; gap: 6px; margin: 0; color: var(--ink-3); font-size: 10px; font-variant-numeric: tabular-nums; transition: color 200ms ease; }
.session-state i { width: 6px; height: 6px; border-radius: 50%; background: var(--ink-3); box-shadow: 0 0 0 3px color-mix(in srgb, var(--ink-3) 14%, transparent); transition: background 220ms ease, box-shadow 220ms ease; }
.session-state.is-listening, .session-state.is-thinking, .session-state.is-speaking { color: var(--ink-2); }
.session-state.is-listening i { background: var(--success); box-shadow: 0 0 0 3px color-mix(in srgb, var(--success) 20%, transparent); animation: state-blink 1.8s ease-in-out infinite; }
.session-state.is-thinking i { background: var(--warning); box-shadow: 0 0 0 3px color-mix(in srgb, var(--warning) 20%, transparent); animation: state-blink 1.4s ease-in-out infinite; }
.session-state.is-speaking i { background: var(--accent); box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 22%, transparent); animation: state-blink 1.2s ease-in-out infinite; }
.session-state.is-error { color: var(--danger); }
.session-state.is-error i { background: var(--error); box-shadow: 0 0 0 3px color-mix(in srgb, var(--error) 22%, transparent); }
@keyframes state-blink { 50% { opacity: .35; } }
.session-close { position: absolute; top: 6px; right: 4px; display: grid; place-items: center; width: 34px; height: 34px; padding: 0; border: 1px solid var(--line); border-radius: 50%; background: color-mix(in srgb, var(--panel-solid) 88%, transparent); color: var(--ink-2); cursor: pointer; transition: transform 100ms ease-out, color 150ms ease, background 180ms ease, border-color 180ms ease, box-shadow 180ms ease; }
.session-close svg { width: 15px; height: 15px; }
.session-close:hover, .session-close:focus-visible { color: var(--ink); transform: translateY(-1px) scale(1.04); background: linear-gradient(160deg, rgba(255,255,255,.36), rgba(255,255,255,0) 48%), color-mix(in srgb, var(--panel-solid) 55%, transparent); border-color: color-mix(in srgb, var(--accent) 40%, transparent); box-shadow: inset 0 1px 0 rgba(255,255,255,.6), inset 0 -8px 16px rgba(255,255,255,.18), 0 10px 24px -12px rgba(0,0,0,.28); -webkit-backdrop-filter: blur(12px) saturate(1.35); backdrop-filter: blur(12px) saturate(1.35); }
.session-error { margin-top: 12px; padding: 9px 12px; border: 1px solid var(--danger-border); border-radius: 9px; background: var(--danger-soft); color: var(--danger); font-size: 11px; text-align: center; }
.caption-stage { display: flex; flex: 1 1 auto; flex-direction: column; align-items: center; justify-content: center; min-height: 0; padding: 32px clamp(10px,5vw,72px); text-align: center; overflow-y: auto; }
.caption-role { display: inline-flex; align-items: center; min-height: 26px; padding: 0 11px; border-radius: 999px; background: var(--accent-soft); color: var(--accent-deep); font-size: 11px; font-weight: 600; }
.caption-role.is-pending { color: var(--ink-3); background: var(--raised); }
.primary-caption { max-width: 1050px; margin: 22px 0 0; color: var(--ink); font-size: clamp(28px,4vw,56px); font-weight: 500; line-height: 1.35; letter-spacing: -.03em; text-wrap: balance; overflow-wrap: anywhere; }
.primary-caption.is-pending { color: var(--ink-2); }
.secondary-caption { display: flex; align-items: flex-start; gap: 10px; max-width: 760px; margin-top: 30px; padding-top: 18px; border-top: 1px solid var(--line); color: var(--ink-3); text-align: left; }
.secondary-caption span { flex: none; padding-top: 3px; font-size: 10px; }
.secondary-caption p { margin: 0; font-size: 13px; line-height: 1.7; text-wrap: pretty; }
.caption-stage > small { margin-top: 24px; color: var(--ink-4); font-size: 10px; }
.composer-slot { display: flex; flex: none; justify-content: center; width: 100%; margin: 0 0 10px; }
.composer-slot:empty { display: none; }
.composer-slot.has-history .session-composer { width: min(100%,640px); }
.session-composer { display: flex; flex: none; align-items: center; gap: 8px; width: min(100%,760px); margin: 0; padding: 5px 5px 5px 14px; border: 1px solid var(--accent-border); border-radius: 12px; background: var(--panel-solid); box-shadow: var(--shadow-md); transform-origin: center center; transition: width 240ms ease; }
.session-composer input { flex: 1; min-width: 0; height: 34px; border: 0; outline: 0; background: transparent; color: var(--ink); font-size: 13px; }
.session-composer button { display: grid; place-items: center; width: 34px; height: 34px; padding: 0; border: 0; border-radius: 8px; background: var(--accent); color: white; cursor: pointer; }
.session-composer button:disabled { opacity: .4; }
.session-composer svg { width: 16px; height: 16px; }
.session-dock { flex: none; padding: 12px 0 2px; border-top: 1px solid var(--line); }
.dock-buttons { display: flex; align-items: flex-start; justify-content: center; gap: clamp(12px,3vw,30px); }
.dock-button { position: relative; display: flex; flex-direction: column; align-items: center; min-width: 44px; min-height: 40px; padding: 0; border: 0; background: transparent; color: var(--ink-2); font-size: 9px; cursor: pointer; transition: transform 100ms ease-out,color 150ms ease; }
.dock-button > span { position: absolute; z-index: 2; top: calc(100% + 6px); left: 50%; padding: 2px 7px; border-radius: 999px; background: color-mix(in srgb, var(--panel-solid) 72%, transparent); box-shadow: 0 6px 16px -10px rgba(0,0,0,.5); font-size: 9px; white-space: nowrap; opacity: 0; transform: translate(-50%,-2px); pointer-events: none; transition: opacity 140ms ease,transform 140ms ease; -webkit-backdrop-filter: blur(8px); backdrop-filter: blur(8px); }
.dock-button:not(:disabled):hover > span,.dock-button:not(:disabled):focus-visible > span { opacity: 1; transform: translate(-50%,0); }
.dock-button svg { width: 40px; height: 40px; padding: 10px; border: 1px solid var(--line); border-radius: 50%; background: color-mix(in srgb, var(--panel-solid) 88%, transparent); transition: background 180ms ease,border-color 180ms ease,box-shadow 180ms ease,transform 180ms ease; }
.dock-button:where(:not(:disabled)):hover svg,.dock-button:where(:not(:disabled)):focus-visible svg { background: linear-gradient(160deg,rgba(255,255,255,.36),rgba(255,255,255,0) 48%),color-mix(in srgb, var(--panel-solid) 55%, transparent); border-color: color-mix(in srgb, var(--accent) 40%, var(--line)); box-shadow: inset 0 1px 0 rgba(255,255,255,.6),inset 0 -8px 16px color-mix(in srgb, var(--accent) 10%, transparent),0 10px 24px -12px color-mix(in srgb, var(--accent) 55%, transparent); transform: translateY(-2px) scale(1.04); -webkit-backdrop-filter: blur(12px) saturate(1.35); backdrop-filter: blur(12px) saturate(1.35); }
.dock-button.is-active { color: var(--accent-deep); }
.dock-button.is-active svg { border-color: var(--accent-border); background: var(--accent-soft); }
.dock-button--primary svg { width: 46px; height: 46px; margin-top: -3px; padding: 12px; border-color: color-mix(in srgb, var(--panel-solid) 62%, var(--line)); background: color-mix(in srgb, var(--panel-solid) 38%, transparent); color: var(--ink-2); box-shadow: inset 0 1px 0 rgba(255,255,255,.34); -webkit-backdrop-filter: blur(10px) saturate(1.2); backdrop-filter: blur(10px) saturate(1.2); }
.dock-button--primary:hover svg { border-color: color-mix(in srgb, var(--accent) 46%, var(--line)); background: color-mix(in srgb, var(--panel-solid) 62%, transparent); color: var(--accent-deep); box-shadow: inset 0 1px 0 rgba(255,255,255,.5),0 10px 24px -14px color-mix(in srgb, var(--accent) 55%, transparent); -webkit-backdrop-filter: blur(12px) saturate(1.3); backdrop-filter: blur(12px) saturate(1.3); }
.dock-button--primary.is-live svg { border-color: var(--accent-deep); background: var(--accent); color: #fff; box-shadow: 0 6px 18px -8px color-mix(in srgb, var(--accent) 65%, transparent); -webkit-backdrop-filter: none; backdrop-filter: none; }
.dock-button--primary.is-live:hover svg { border-color: var(--accent-deep); background: var(--accent-deep); box-shadow: inset 0 1px 0 rgba(255,255,255,.4),0 12px 26px -12px color-mix(in srgb, var(--accent) 70%, transparent); }
.dock-button--primary.is-muted svg { border-color: var(--ink-3); background: var(--ink-3); color: #fff; box-shadow: none; -webkit-backdrop-filter: none; backdrop-filter: none; }
.dock-button--end { color: var(--danger); }
.dock-button:disabled { opacity: .32; cursor: not-allowed; }
.history-panel,.settings-panel { position: absolute; z-index: 8; border: 1px solid var(--line); border-radius: 16px; background: var(--panel-solid); box-shadow: var(--shadow-lg); transform-origin: center center; }
.history-panel { top: 70px; right: 0; bottom: 88px; display: grid; grid-template-rows: auto minmax(0,1fr); width: min(390px,90vw); overflow: hidden; }
.history-panel header { display: flex; align-items: center; justify-content: space-between; padding: 16px; border-bottom: 1px solid var(--line); }
.history-panel header span { color: var(--ink-3); font-size: 8px; letter-spacing: .14em; }
.history-panel h3 { margin: 3px 0 0; font-size: 14px; }
.history-panel header button { width: 32px; height: 32px; border: 0; border-radius: 8px; background: transparent; color: var(--ink-2); font-size: 20px; cursor: pointer; }
.history-scroll { overflow-y: auto; padding: 14px; }
.history-scroll article { margin-bottom: 14px; padding: 11px; border-radius: 10px; background: var(--raised); }
.history-scroll article.history-message--user { background: var(--accent-soft); }
.history-scroll article > span { color: var(--ink-3); font-size: 9px; }
.history-scroll article p { margin: 6px 0 0; color: var(--ink); font-size: 12px; line-height: 1.65; white-space: pre-wrap; }
.history-scroll article.is-pending p { color: var(--ink-3); font-style: italic; }
.history-empty { color: var(--ink-3); font-size: 12px; text-align: center; }
.settings-panel { z-index: 30; right: auto; bottom: 190px; left: calc(50% - min(160px, 45vw)); display: grid; gap: 16px; width: min(320px,90vw); padding: 16px; }
.glass-stage:not(.is-open) .settings-panel { bottom: 84px; }
.settings-panel label { display: grid; gap: 7px; color: var(--ink-2); font-size: 10px; }
.settings-panel label b { color: var(--accent-deep); }
.settings-panel select { height: 34px; padding: 0 8px; border: 1px solid var(--line); border-radius: 8px; background: var(--bg); color: var(--ink); }
.settings-panel input { accent-color: var(--accent); }
.settings-panel p { margin: 0; color: var(--ink-3); font-size: 9px; }
.fallback-orb { position: absolute; top: 50%; left: 50%; z-index: 3; width: 330px; height: 330px; padding: 0; border: 1px solid transparent; border-radius: 50%; transform: translate(-50%,-50%); background: radial-gradient(circle at 40% 35%,#fff4f9,#c36aa5 12%,#32203e 38%,#08070c 70%); cursor: pointer; }
.fallback-orb.is-hidden { display: none; }
.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0,0,0,0); white-space: nowrap; border: 0; }
@media (max-width: 700px) {
  .glass-stage { min-height: 900px; }
  .stage-kicker { top: 18px; font-size: 10px; }
  .hero-content { right: 14px; bottom: 18px; left: 14px; }
  .hero-content h1 { font-size: 29px; }
  .hero-prompts { flex-direction: column; width: min(100%,330px); margin-top: 16px; }
  .hero-prompts button { justify-content: space-between; }
  .hero-actions { width: min(100%,330px); }
  .primary-caption { font-size: clamp(25px,8vw,38px); }
  .caption-stage { padding-inline: 4px; }
  .secondary-caption { margin-top: 22px; }
  .dock-buttons { gap: 8px; }
  .dock-button { min-width: 42px; }
  
  .history-panel { top: 62px; bottom: 82px; width: 100%; }
}
@media (prefers-reduced-motion: reduce) {
  .hero-prompts button,.hero-icon,.dock-button,.dock-button svg,.session-close { transition: none; }
  .session-state i { animation: none; }
}
</style>
