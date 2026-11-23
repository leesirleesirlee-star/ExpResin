<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import GlassOrbStage from '../components/voice/GlassOrbStage.vue'
import { api } from '../data/api.js'
import { auth } from '../data/auth.js'
import {
  bind as bindVoice,
  clearTranscript,
  close as closeVoice,
  getClient as getVoiceClient,
  isHandoff,
  isLive as isVoiceLive,
  markHandoff,
  open as openVoice,
  pushTranscript,
  startMic as startVoiceMic,
  stopMic as stopVoiceMic,
  transcript,
  voiceRuntime,
} from '../data/voiceRuntime.js'
import { useVoicePage } from '../composables/useVoicePage.js'
import { PAGE_CATALOG, voicePagePayloadFor } from '../data/voicePages.js'
import { useI18n } from '../composables/useI18n.js'

const { locale, t } = useI18n()
const router = useRouter()

const VOICE_API = (import.meta.env.VITE_VOICE_API_BASE || 'http://127.0.0.1:8010').replace(/\/$/, '')
const MAX_MESSAGES = 36
const PREVIEW_STATES = ['idle', 'listening', 'thinking', 'speaking', 'muted', 'error']
const SPEED_MIN = 0.9
const SPEED_MAX = 1.5
const VOICE_FALLBACK = [
  { id: 'zh_female_xiaohe_jupiter_bigtts', label: '小何 2.0' },
  { id: 'zh_female_vv_jupiter_bigtts', label: 'Vivi 2.0' },
  { id: 'zh_male_xiaotian_jupiter_bigtts', label: '小天 2.0' },
  { id: 'zh_male_yunzhou_jupiter_bigtts', label: '云舟 2.0' },
]

function clampSpeed(value) {
  const number = Number(value)
  if (!Number.isFinite(number)) return 1.25
  return Math.max(SPEED_MIN, Math.min(SPEED_MAX, number))
}

function readStored(key, fallback) {
  try {
    return localStorage.getItem(key) || fallback
  } catch {
    return fallback
  }
}

const orbRef = ref(null)
const voiceConfig = ref(null)
const configLoading = ref(true)
const configError = ref('')
const starting = ref(false)
const ending = ref(false)
const connected = ref(false)
const micEnabled = ref(false)
const agentState = ref('idle')
const audioActive = ref(false)
const sessionId = ref('')
const activeModel = ref('')
const errorText = ref('')
const messages = ref([])
const userInterim = ref('')
const assistantInterim = ref('')
const fields = ref([])
const missing = ref([])
const lastReasoning = ref(null)
const latency = ref(null)
const delegations = ref([])
const selectedVoice = ref(readStored('expresin.voice', 'zh_female_xiaohe_jupiter_bigtts'))
const playbackSpeed = ref(clampSpeed(readStored('expresin.speed', '1.25')))
const voiceRestarting = ref(false)
const previewing = ref(false)
const previewState = ref('idle')
const textSending = ref(false)
const confirmArmed = ref(false)
const confirming = ref(false)
const createdExperiment = ref(null)
const reducedMotion = ref(false)

/* 语音实验台：没有可填表单，只有草稿状态面板。
   语音桥据此禁用“已填入表单”的说法，并在用户要正式填表时跳到新建实验页。 */
useVoicePage({
  id: 'jarvis',
  label: '语音实验台',
  path: '/jarvis',
  hasForm: false,
  formScope: 'draft',
  canRecord: true,
  chatSync: false,
  sessionId: () => sessionId.value,
})

let client = null
let unbindVoice = null
let previewTimer = null
let confirmTimer = null
let analysisRaf = 0
let lastSampleAt = 0
let smoothedInput = 0
let smoothedOutput = 0
let disposed = false
const finalFingerprints = new Set()

const providerLabel = computed(() =>
  t(voiceConfig.value?.provider === 'doubao' ? '豆包 Seeduplex' : 'StepAudio'),
)
const engineLabel = computed(() =>
  voiceConfig.value?.provider === 'doubao' ? 'SEEDUPLEX × EXPRESIN' : 'STEPAUDIO × DEEPSEEK',
)
const statusLabel = computed(() => {
  if (voiceRestarting.value) return t('正在切换音色')
  if (starting.value) return t('正在接入 {provider}', { provider: providerLabel.value })
  if (createdExperiment.value) return t('实验已归档')
  if (!connected.value) {
    return voiceConfig.value?.configured
      ? t('{provider} 已就绪', { provider: providerLabel.value })
      : t('等待配置 {provider}', { provider: providerLabel.value })
  }
  if (agentState.value === 'speaking') return t('Jarvis 正在回答')
  if (agentState.value === 'thinking') return t('Jarvis 正在组织信息')
  if (agentState.value === 'listening') return t('正在聆听')
  return t('在线待命')
})

const orbState = computed(() => {
  if (previewing.value) return previewState.value
  if (connected.value && !micEnabled.value && agentState.value !== 'speaking') return 'muted'
  return agentState.value
})
const configured = computed(() => Boolean(voiceConfig.value?.configured))
const voiceOptions = computed(() => {
  const remote = voiceConfig.value?.voices
  const list = Array.isArray(remote) && remote.length ? remote : VOICE_FALLBACK
  if (list.some((item) => item.id === selectedVoice.value)) return list
  return [{ id: selectedVoice.value, label: selectedVoice.value }, ...list]
})
const speedLabel = computed(() => `${playbackSpeed.value.toFixed(2)}x`)
const modelLabel = computed(() => activeModel.value || voiceConfig.value?.model || 'Doubao Seeduplex 1.2.6.1')
const filledFields = computed(() =>
  fields.value.filter((item) => String(item.value ?? '').trim()).slice(0, 14),
)
const missingLabels = computed(() =>
  missing.value.map((item) => item.label || item.field_path).filter(Boolean),
)
const progress = computed(() => {
  const total = filledFields.value.length + missing.value.length
  return total ? Math.round((filledFields.value.length / total) * 100) : 0
})
const canConfirm = computed(
  () => Boolean(sessionId.value) && missing.value.length === 0 && !createdExperiment.value,
)
const configMissing = computed(() => voiceConfig.value?.missing_env || [])
const reasoningText = computed(() => (lastReasoning.value ? reasonSummary(lastReasoning.value) : ''))
const latencyText = computed(() => {
  const value = Number(latency.value?.first_audio_ms)
  return Number.isFinite(value) && value > 0 ? `${(value / 1000).toFixed(2)}s` : ''
})

function persistVoice(value) {
  try {
    localStorage.setItem('expresin.voice', value)
  } catch {
    /* ignore storage errors */
  }
}

function persistSpeed(value) {
  try {
    localStorage.setItem('expresin.speed', String(value))
  } catch {
    /* ignore storage errors */
  }
}

async function changeVoice(value) {
  const next = String(value || '').trim()
  if (!next || next === selectedVoice.value) return
  selectedVoice.value = next
  persistVoice(next)
  if (!connected.value || voiceRestarting.value) return

  voiceRestarting.value = true
  errorText.value = ''
  try {
    await endConversation({ silent: true })
    await beginConversation()
  } catch (error) {
    errorText.value = cleanError(error, '切换音色失败，请重新连接')
  } finally {
    voiceRestarting.value = false
  }
}

function changeSpeed(value) {
  const next = clampSpeed(value)
  playbackSpeed.value = next
  persistSpeed(next)
  client?.setSpeed(next)
}

function nowLabel() {
  const timeLocale = locale.value === 'en' ? 'en-US' : 'zh-CN'
  return new Date().toLocaleTimeString(timeLocale, { hour: '2-digit', minute: '2-digit' })
}

function cleanError(error, fallback) {
  const message = error?.message || fallback
  if (/permission|NotAllowed/i.test(message)) {
    return t('麦克风权限被拒绝，请在浏览器地址栏允许麦克风后重试。')
  }
  if (/secure|https|localhost/i.test(message)) return t('麦克风采集需要 HTTPS 或 localhost 环境。')
  if (/NotFound|DevicesNotFound/i.test(message)) {
    return t('没有检测到可用麦克风，请检查系统音频设备。')
  }
  return t(message)
}

async function loadVoiceConfig() {
  configLoading.value = true
  configError.value = ''
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), 4000)
  try {
    const response = await fetch(`${VOICE_API}/api/voice/status`, { signal: controller.signal })
    if (!response.ok) {
      throw new Error(t('语音桥返回 HTTP {status}', { status: response.status }))
    }
    voiceConfig.value = await response.json()
    const remoteVoices = Array.isArray(voiceConfig.value?.voices)
      ? voiceConfig.value.voices
      : []
    if (remoteVoices.length && !remoteVoices.some((item) => item.id === selectedVoice.value)) {
      selectedVoice.value = voiceConfig.value.voice || remoteVoices[0].id
    } else if (!readStored('expresin.voice', '') && voiceConfig.value?.voice) {
      selectedVoice.value = voiceConfig.value.voice
    }
  } catch (error) {
    configError.value =
      error.name === 'AbortError'
        ? t('语音桥连接超时')
        : t('语音桥未启动。请先运行 stepfun_server（端口 8010）。')
    voiceConfig.value = { configured: false, missing_env: [], offline: true }
  } finally {
    clearTimeout(timer)
    configLoading.value = false
  }
}

async function ensureSession() {
  if (sessionId.value) return sessionId.value
  const created = await api.createSession({
    template_id: 'expresin_template_v1',
    project_id: 'DEMO',
  })
  sessionId.value = created.id
  try {
    const [form, missingPayload] = await Promise.all([
      api.getFormState(created.id),
      api.getMissingFields(created.id),
    ])
    applyFormState({ fields: form.fields || [], missing: missingPayload.missing || [] })
  } catch {
    /* 语音桥连接后还会同步草稿 */
  }
  return created.id
}

function startAnalysisLoop() {
  cancelAnimationFrame(analysisRaf)
  const tick = (now) => {
    if (disposed) return
    analysisRaf = requestAnimationFrame(tick)
    if (now - lastSampleAt < 28) return
    lastSampleAt = now
    let input = 0
    let output = 0
    if (previewing.value && !connected.value) {
      const t = now / 1000
      if (previewState.value === 'listening') input = 0.18 + Math.abs(Math.sin(t * 3.1)) * 0.48
      if (previewState.value === 'speaking') output = 0.22 + Math.abs(Math.sin(t * 4.2)) * 0.58
      if (previewState.value === 'thinking') input = 0.08 + Math.abs(Math.sin(t * 1.4)) * 0.08
    } else {
      const levels = client?.getLevels()
      input = micEnabled.value ? levels?.input || 0 : 0
      output = levels?.output || 0
      audioActive.value = Boolean(client?.isPlaying?.())
    }
    smoothedInput += (input - smoothedInput) * 0.28
    smoothedOutput += (output - smoothedOutput) * 0.28
    orbRef.value?.setLevels(smoothedInput, smoothedOutput)
  }
  analysisRaf = requestAnimationFrame(tick)
}

function applyFormState(payload) {
  if (Array.isArray(payload.fields)) fields.value = payload.fields
  if (Array.isArray(payload.missing)) missing.value = payload.missing
  if (payload.missing?.length) confirmArmed.value = false
}

function pushMessage(role, text, timestamp = Date.now()) {
  const clean = String(text || '').trim()
  if (!clean) return
  const fingerprint = `${role}:${clean.toLowerCase()}`
  if (finalFingerprints.has(fingerprint)) return
  finalFingerprints.add(fingerprint)
  if (finalFingerprints.size > 160) {
    const first = finalFingerprints.values().next().value
    finalFingerprints.delete(first)
  }
  messages.value.push({
    id: `${role}-${timestamp}-${messages.value.length}`,
    role,
    text: clean,
    time: new Date(timestamp).toLocaleTimeString(locale.value === 'en' ? 'en-US' : 'zh-CN', {
      hour: '2-digit',
      minute: '2-digit',
    }),
  })
  if (messages.value.length > MAX_MESSAGES) messages.value.splice(0, messages.value.length - MAX_MESSAGES)
  // 打字提问同样进跨页面记录，跳转后新页面能看到完整上下文。
  pushTranscript(role, clean, timestamp, 'text')
}

function handleCaption({ role, text, final }, timestamp = Date.now()) {
  const clean = String(text || '').trim()
  if (!clean) return
  if (role === 'user') {
    if (final) {
      userInterim.value = ''
      pushMessage('user', clean, timestamp)
    } else {
      userInterim.value = clean
    }
    return
  }
  if (final) {
    assistantInterim.value = ''
    pushMessage('assistant', clean, timestamp)
  } else {
    assistantInterim.value = clean
  }
}

function handleState(state) {
  if (previewing.value) return
  agentState.value = ['idle', 'listening', 'thinking', 'speaking'].includes(state)
    ? state
    : 'listening'
}

function handleReasoning(message) {
  lastReasoning.value = {
    question: message.question || '',
    answer: message.answer || '',
    model: message.model || '',
    elapsed: message.elapsed,
    at: nowLabel(),
  }
}

function handleMetrics(message) {
  latency.value = {
    first_audio_ms: Number(message.first_audio_ms) || 0,
    response_ms: Number(message.response_ms) || 0,
    model: message.model || '',
    at: nowLabel(),
  }
}

function handleDelegation(message) {
  const job = {
    job_id: message.job_id,
    call_id: message.call_id,
    tool: message.tool,
    label: message.label || message.tool,
    status: message.status || 'running',
    mode: message.mode || 'delegated',
    elapsed_ms: Number(message.elapsed_ms) || 0,
    summary: message.summary || '',
  }
  const index = delegations.value.findIndex((item) => item.job_id === job.job_id)
  if (index >= 0) {
    delegations.value[index] = { ...delegations.value[index], ...job }
  } else {
    delegations.value.unshift(job)
  }
  if (delegations.value.length > 6) delegations.value.length = 6
}

function handleClientClose({ code, reason }) {
  connected.value = false
  micEnabled.value = false
  agentState.value = ending.value ? 'idle' : 'error'
  audioActive.value = false
  if (ending.value) return
  if (code === 4401) {
    errorText.value = t('语音会话票据已失效，请重新开始。')
  } else if (code === 4403) {
    errorText.value = t('语音桥拒绝了当前页面来源，请检查 VOICE_CORS_ORIGINS。')
  } else {
    errorText.value = reason
      ? t('语音连接已断开：{reason}，请重新开始。', { reason: t(reason) })
      : t('语音连接已断开，请重新开始。')
  }
}

/**
 * 语音要求跳页。从语音台去新建实验页时把当前草稿会话一并带过去，
 * 这样用户在新页面看到的就是刚才说的字段，而不是一张空表单。
 */
function handleVoiceNavigate(message) {
  const target = String(message?.page || '')
  const page = PAGE_CATALOG[target]
  if (!page?.path) return
  const sid = sessionId.value
  // 关键：不关闭语音连接，只标记「语音驱动的交接」，让新页面接管同一个会话。
  markHandoff()
  if (target === 'setup' && sid) {
    router
      .push({ path: page.path, query: { session: sid } })
      .catch(() => {
        /* 跳转失败时留在语音台，连接保持，用户可以直接继续说 */
      })
    return
  }
  router.push(page.path).catch(() => {})
}

async function sendText(text) {
  const clean = String(text || '').trim()
  if (!clean || textSending.value) return
  if (createdExperiment.value) resetLab()
  textSending.value = true
  errorText.value = ''
  try {
    if (connected.value && client?.ready) {
      pushMessage('user', clean)
      if (!client.sendText(clean)) throw new Error(t('语音连接尚未就绪'))
      return
    }
    const sid = await ensureSession()
    pushMessage('user', clean)
    const response = await api.sendMessage(sid, clean)
    if (response?.form_state) applyFormState(response.form_state)
    if (response?.reply) pushMessage('assistant', response.reply)
  } catch (error) {
    errorText.value = cleanError(error, '消息发送失败，请稍后重试。')
  } finally {
    textSending.value = false
  }
}

/** 语音运行时只保存一份连接：本页每次挂载都把回调重新绑到最新组件实例上。 */
function attachHandlers() {
  unbindVoice?.()
  unbindVoice = bindVoice({
    onReady: (info) => {
      activeModel.value = info?.model || activeModel.value
    },
    onState: handleState,
    onCaption: handleCaption,
    onFormState: applyFormState,
    onReasoning: handleReasoning,
    onMetrics: handleMetrics,
    onDelegation: handleDelegation,
    onNavigate: handleVoiceNavigate,
    onError: (message) => {
      errorText.value = message
    },
    onClose: handleClientClose,
  })
}

/** 从跨页面记录恢复对话，保证「跳走再回来」历史还在。 */
function restoreTranscript() {
  if (!transcript.length || messages.value.length) return
  for (const item of transcript) {
    const text = String(item.text || '').trim()
    if (!text) continue
    finalFingerprints.add(`${item.role}:${text.toLowerCase()}`)
    messages.value.push({
      id: item.id,
      role: item.role,
      text,
      time: item.time,
    })
  }
}

async function beginConversation() {
  if (starting.value || connected.value) return
  errorText.value = ''
  agentState.value = 'idle'

  if (createdExperiment.value) {
    sessionId.value = ''
    fields.value = []
    missing.value = []
    lastReasoning.value = null
    latency.value = null
    delegations.value = []
  }
  createdExperiment.value = null
  finalFingerprints.clear()
  messages.value = []
  clearTranscript()
  userInterim.value = ''
  assistantInterim.value = ''
  lastReasoning.value = null
  latency.value = null
  delegations.value = []
  await loadVoiceConfig()
  if (!configured.value) {
    const missingEnv = configMissing.value
    errorText.value = voiceConfig.value?.offline
      ? t('语音桥没有启动。请先运行 expresin-voice 的 doubao_server。')
      : missingEnv.length
        ? t('语音服务未配置：{detail}', {
            detail: missingEnv.join(locale.value === 'en' ? ', ' : '、'),
          })
        : t('语音服务未配置')
    return
  }

  starting.value = true
  stopPreview()
  try {
    const sid = await ensureSession()
    // 连接生命周期交给全局运行时：离开本页时语音会话不关闭，页面只解绑回调。
    attachHandlers()
    await openVoice({
      sessionId: sid,
      page: voicePagePayloadFor('jarvis'),
      voice: selectedVoice.value,
      speed: playbackSpeed.value,
      autoMic: true,
    })
    client = getVoiceClient()
    activeModel.value = voiceRuntime.model || voiceConfig.value?.model || ''
    micEnabled.value = voiceRuntime.micOn
    connected.value = true
    agentState.value = 'listening'
    startAnalysisLoop()
  } catch (error) {
    errorText.value = cleanError(error, t('无法建立{provider}语音会话', { provider: providerLabel.value }))
    closeVoice()
    client = null
    connected.value = false
    micEnabled.value = false
    agentState.value = 'error'
  } finally {
    starting.value = false
  }
}

async function toggleMic() {
  if (!client || !connected.value) return
  try {
    if (micEnabled.value) {
      // 麦克风开着时再点即静音：只停采集，不打断正在进行的播报。
      stopVoiceMic()
      micEnabled.value = false
      return
    }
    await startVoiceMic()
    micEnabled.value = true
    if (agentState.value !== 'speaking') agentState.value = 'listening'
  } catch (error) {
    errorText.value = cleanError(error, '无法切换麦克风')
  }
}

async function endConversation({ silent = false } = {}) {
  if (ending.value) return
  ending.value = true
  try {
    closeVoice()
    client = null
  } finally {
    connected.value = false
    micEnabled.value = false
    agentState.value = 'idle'
    ending.value = false
    if (!silent) errorText.value = ''
  }
}

function stopPreview() {
  previewing.value = false
  if (previewTimer) {
    clearInterval(previewTimer)
    previewTimer = null
  }
  if (!connected.value) agentState.value = 'idle'
}

function togglePreview() {
  if (connected.value) return
  if (previewing.value) {
    stopPreview()
    return
  }
  previewing.value = true
  errorText.value = ''
  let index = 0
  previewState.value = PREVIEW_STATES[index]
  agentState.value = previewState.value
  startAnalysisLoop()
  previewTimer = setInterval(() => {
    index = (index + 1) % PREVIEW_STATES.length
    previewState.value = PREVIEW_STATES[index]
    agentState.value = previewState.value
  }, 2800)
}

async function confirmExperiment() {
  if (!canConfirm.value || confirming.value) return
  if (!confirmArmed.value) {
    confirmArmed.value = true
    confirmTimer = setTimeout(() => {
      confirmArmed.value = false
    }, 4500)
    return
  }
  if (confirmTimer) clearTimeout(confirmTimer)
  confirming.value = true
  errorText.value = ''
  try {
    const result = await api.confirmSession(sessionId.value, {
      confirmed_by: auth.user?.display_name || auth.user?.username || 'voice-lab',
    })
    createdExperiment.value = result
    confirmArmed.value = false
    await endConversation({ silent: true })
  } catch (error) {
    errorText.value = cleanError(error, '实验归档失败')
    if (error.payload?.detail?.missing) {
      missing.value = error.payload.detail.missing
    } else if (error.payload?.missing) {
      missing.value = error.payload.missing
    }
  } finally {
    confirming.value = false
  }
}

function resetLab() {
  void endConversation({ silent: true })
  stopPreview()
  createdExperiment.value = null
  sessionId.value = ''
  activeModel.value = ''
  fields.value = []
  missing.value = []
  messages.value = []
  clearTranscript()
  userInterim.value = ''
  assistantInterim.value = ''
  finalFingerprints.clear()
  lastReasoning.value = null
  latency.value = null
  delegations.value = []
  errorText.value = ''
  confirmArmed.value = false
}

function reasonSummary(item) {
  if (!item?.answer) return ''
  return item.answer.length > 180 ? `${item.answer.slice(0, 180)}…` : item.answer
}

onMounted(async () => {
  reducedMotion.value = window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches || false
  await loadVoiceConfig()
  startAnalysisLoop()
  // 从其它页面带着活动语音会话回来：直接接管，不重连、不清空历史。
  if (isVoiceLive()) {
    client = getVoiceClient()
    connected.value = true
    micEnabled.value = voiceRuntime.micOn
    agentState.value = 'listening'
    sessionId.value = voiceRuntime.sessionId || sessionId.value
    attachHandlers()
    restoreTranscript()
  }
})

onBeforeUnmount(() => {
  disposed = true
  cancelAnimationFrame(analysisRaf)
  if (previewTimer) clearInterval(previewTimer)
  if (confirmTimer) clearTimeout(confirmTimer)
  // 只撤销本页绑定。语音驱动的跳页要保留连接；普通离开页面才真正关闭。
  unbindVoice?.()
  unbindVoice = null
  if (!isHandoff()) {
    closeVoice()
    client = null
  }
})
</script>

<template>
  <main class="jarvis-page" :aria-label="t('Jarvis 语音助手')">
    <GlassOrbStage
      ref="orbRef"
      :state="orbState"
      :messages="messages"
      :interim-user="userInterim"
      :interim-assistant="assistantInterim"
      :fields="filledFields"
      :missing="missingLabels"
      :progress="progress"
      :reasoning-text="reasoningText"
      :delegations="delegations"
      :connected="connected"
      :starting="starting"
      :mic-enabled="micEnabled"
      :previewing="previewing"
      :text-sending="textSending"
      :reduced-motion="reducedMotion"
      :voices="voiceOptions"
      :voice="selectedVoice"
      :speed="playbackSpeed"
      :speed-label="speedLabel"
      :voice-restarting="voiceRestarting"
      :audio-active="audioActive"
      :error-text="errorText"
      :engine-label="engineLabel"
      @start="beginConversation"
      @end="endConversation()"
      @toggle-mic="toggleMic"
      @toggle-preview="togglePreview"
      @send-text="sendText"
      @update:voice="changeVoice"
      @update:speed="changeSpeed"
    />
  </main>
</template>

<style scoped>
.voice-lab {
  --lab-ink: #17110d;
  --lab-panel: rgba(27, 20, 15, 0.78);
  --lab-line: rgba(255, 214, 163, 0.14);
  --lab-muted: rgba(255, 230, 203, 0.5);
  --lab-text: #f7e8d5;
  --lab-accent: #f0a05a;
  position: relative;
  height: 100%;
  min-height: 0;
  overflow: auto;
  color: var(--lab-text);
  background: #000;
}

.voice-lab::after {
  content: '';
  position: absolute;
  inset: 0;
  pointer-events: none;
  background-image: url("data:image/svg+xml,%3Csvg viewBox='0 0 160 160' xmlns='http://www.w3.org/2000/svg'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.9' numOctaves='3' stitchTiles='stitch'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23n)' opacity='.3'/%3E%3C/svg%3E");
  opacity: 0.045;
  mix-blend-mode: soft-light;
  z-index: 0;
}

.lab-atmosphere {
  position: absolute;
  inset: 0;
  z-index: 0;
  overflow: hidden;
  pointer-events: none;
}

.lab-atmosphere__grid {
  position: absolute;
  inset: -20%;
  background-image:
    linear-gradient(rgba(255, 206, 150, 0.035) 1px, transparent 1px),
    linear-gradient(90deg, rgba(255, 206, 150, 0.035) 1px, transparent 1px);
  background-size: 56px 56px;
  mask-image: radial-gradient(ellipse at 50% 40%, black 0%, transparent 64%);
  transform: perspective(800px) rotateX(58deg) translateY(24%);
  transform-origin: 50% 70%;
}

.lab-atmosphere__glow {
  position: absolute;
  left: 50%;
  top: 44%;
  width: 64vw;
  height: 64vw;
  max-width: 820px;
  max-height: 820px;
  border-radius: 50%;
  background: conic-gradient(
    from 210deg,
    rgba(62, 220, 255, 0.16),
    rgba(96, 101, 255, 0.16),
    rgba(224, 84, 255, 0.12),
    rgba(255, 181, 94, 0.11),
    rgba(72, 234, 203, 0.13),
    rgba(62, 220, 255, 0.16)
  );
  filter: blur(68px);
  opacity: 0.64;
  transform: translate(-50%, -50%);
  animation: atmosphere-drift 13s ease-in-out infinite;
}

.lab-atmosphere__line {
  position: absolute;
  left: 50%;
  top: 0;
  width: 1px;
  height: 100%;
  background: linear-gradient(
    transparent,
    rgba(96, 211, 255, 0.10) 22%,
    rgba(255, 197, 128, 0.11) 50%,
    rgba(139, 105, 255, 0.10) 74%,
    transparent
  );
}

.lab-head {
  position: relative;
  z-index: 2;
  display: grid;
  grid-template-columns: 1fr auto 1fr;
  align-items: center;
  gap: 24px;
  padding: 22px 34px;
  border-bottom: 1px solid rgba(255, 207, 151, 0.1);
  backdrop-filter: blur(14px);
}

.lab-back {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  width: fit-content;
  color: rgba(255, 229, 198, 0.62);
  font-size: 12px;
  letter-spacing: 0.04em;
  text-decoration: none;
  transition: color 0.2s ease;
}

.lab-back:hover {
  color: #fff3e4;
}

.lab-back svg {
  width: 18px;
  height: 18px;
}

.lab-title {
  text-align: center;
}

.lab-title__mark,
.eyebrow {
  display: block;
  color: rgba(255, 198, 132, 0.48);
  font-family: var(--font-mono, monospace);
  font-size: 9px;
  font-weight: 600;
  letter-spacing: 0.24em;
}

.lab-title h1 {
  margin: 5px 0 0;
  font-family: var(--font-display, serif);
  font-size: clamp(19px, 2vw, 25px);
  font-weight: 500;
  letter-spacing: 0.12em;
}

.lab-status {
  justify-self: end;
  display: flex;
  align-items: center;
  gap: 8px;
  color: rgba(255, 231, 201, 0.54);
  font-size: 11px;
  letter-spacing: 0.06em;
}

.lab-status__dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #8c6242;
  box-shadow: 0 0 0 4px rgba(140, 98, 66, 0.08);
}

.lab-status__dot.is-live {
  background: #ef9b55;
  box-shadow: 0 0 0 4px rgba(239, 155, 85, 0.12), 0 0 16px rgba(239, 155, 85, 0.7);
  animation: status-pulse 2.3s ease-in-out infinite;
}

.lab-main {
  position: relative;
  z-index: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 30px;
  width: min(1180px, calc(100% - 64px));
  margin: 0 auto;
  padding: 30px 0 52px;
}

.voice-stage {
  min-width: 0;
  width: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 4px 10px 0;
}

.voice-stage__caption {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 16px;
  width: min(940px, 100%);
  padding: 0 12px;
}

.model-chip {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  margin: 0;
  color: rgba(255, 222, 183, 0.6);
  font-family: var(--font-mono, monospace);
  font-size: 9px;
  letter-spacing: 0.08em;
}

.model-chip__pulse {
  width: 4px;
  height: 4px;
  border-radius: 50%;
  background: #e7a05f;
  box-shadow: 0 0 9px #e7a05f;
}

.orb-wrap {
  position: relative;
  display: grid;
  place-items: center;
  width: 100%;
  min-height: 0;
  margin-top: 4px;
}

.voice-controls {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: -2px;
}

.control {
  min-height: 44px;
  padding: 0 22px;
  border: 1px solid rgba(255, 218, 173, 0.18);
  border-radius: 999px;
  background: rgba(255, 237, 215, 0.04);
  color: rgba(255, 236, 213, 0.82);
  font: inherit;
  font-size: 12px;
  letter-spacing: 0.04em;
  cursor: pointer;
  transition:
    transform 0.18s ease,
    border-color 0.18s ease,
    background 0.18s ease,
    opacity 0.18s ease;
}

.control:hover:not(:disabled) {
  transform: translateY(-1px);
  border-color: rgba(255, 205, 145, 0.36);
  background: rgba(255, 222, 181, 0.08);
}

.control:disabled {
  cursor: not-allowed;
  opacity: 0.45;
}

.control--primary {
  display: inline-flex;
  align-items: center;
  gap: 9px;
  padding: 0 25px;
  border-color: rgba(255, 181, 106, 0.48);
  background: linear-gradient(180deg, #e9a05d, #c57438);
  color: #211105;
  font-weight: 650;
  box-shadow: 0 8px 28px rgba(203, 114, 48, 0.22);
}

.control__icon {
  display: grid;
  place-items: center;
}

.control__icon svg {
  width: 16px;
  height: 16px;
}

.control--ghost {
  color: rgba(255, 234, 208, 0.72);
}

.control--danger {
  border-color: rgba(220, 123, 92, 0.28);
  color: #f0b8a1;
}

.control--warn {
  border-color: rgba(240, 172, 91, 0.36);
  color: #f5c98f;
}

.stage-hint {
  min-height: 18px;
  margin: 14px 0 0;
  color: rgba(255, 230, 203, 0.42);
  font-size: 11px;
  line-height: 1.7;
  text-align: center;
}

.stage-error {
  width: min(620px, 100%);
  margin: 10px 0 0;
  padding: 9px 14px;
  border: 1px solid rgba(225, 124, 89, 0.22);
  border-radius: 10px;
  background: rgba(111, 38, 19, 0.2);
  color: #f1b69f;
  font-size: 11px;
  line-height: 1.7;
  text-align: center;
}

.transcript {
  width: min(760px, 100%);
  margin: 26px auto 0;
  border-top: 1px solid rgba(255, 212, 161, 0.1);
}

.transcript__head {
  display: flex;
  justify-content: space-between;
  padding: 13px 8px 10px;
  color: rgba(255, 199, 133, 0.34);
  font-family: var(--font-mono, monospace);
  font-size: 8px;
  letter-spacing: 0.18em;
}

.transcript__body {
  height: 152px;
  overflow: auto;
  padding: 0 8px 8px;
  scrollbar-width: thin;
  scrollbar-color: rgba(255, 205, 145, 0.18) transparent;
}

.transcript__empty {
  margin: 20px 0;
  color: rgba(255, 226, 191, 0.3);
  font-size: 11px;
  line-height: 1.8;
  text-align: center;
}

.line {
  display: grid;
  grid-template-columns: 48px minmax(0, 1fr) auto;
  gap: 10px;
  align-items: start;
  padding: 9px 2px;
  border-bottom: 1px solid rgba(255, 215, 169, 0.045);
}

.line__role {
  padding-top: 2px;
  color: rgba(255, 193, 121, 0.44);
  font-family: var(--font-mono, monospace);
  font-size: 8px;
  letter-spacing: 0.09em;
}

.line--assistant .line__role {
  color: rgba(255, 229, 197, 0.58);
}

.line p {
  margin: 0;
  color: rgba(255, 237, 217, 0.79);
  font-size: 12px;
  line-height: 1.75;
}

.line--assistant p {
  color: rgba(255, 238, 219, 0.92);
}

.line time,
.line__typing {
  padding-top: 3px;
  color: rgba(255, 224, 187, 0.26);
  font-family: var(--font-mono, monospace);
  font-size: 8px;
}

.line--interim p {
  color: rgba(255, 230, 201, 0.46);
}

.line__typing {
  color: rgba(237, 159, 87, 0.58);
}

.draft-panel {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  align-items: start;
  gap: 14px;
  width: min(980px, 100%);
  min-width: 0;
  margin: 0 auto;
}

.safety-panel {
  grid-column: 1 / -1;
}

.panel {
  position: relative;
  padding: 19px 20px;
  border: 1px solid var(--lab-line);
  border-radius: 16px;
  background: var(--lab-panel);
  box-shadow: inset 0 1px 0 rgba(255, 231, 201, 0.04);
  backdrop-filter: blur(16px);
}

.panel__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}

.panel h2 {
  margin: 6px 0 0;
  font-family: var(--font-display, serif);
  font-size: 17px;
  font-weight: 500;
  letter-spacing: 0.03em;
}

.panel__copy {
  margin: 13px 0 0;
  color: var(--lab-muted);
  font-size: 11px;
  line-height: 1.8;
}

.panel__copy code {
  padding: 1px 4px;
  border-radius: 4px;
  background: rgba(255, 224, 183, 0.07);
  color: rgba(255, 223, 181, 0.72);
  font-size: 10px;
}

.panel__warning {
  margin: 10px 0 0;
  color: #e7ad8f;
  font-size: 10px;
  line-height: 1.7;
}

.config-dot {
  width: 7px;
  height: 7px;
  margin-top: 5px;
  border-radius: 50%;
  background: #684a36;
}

.config-dot.is-ready {
  background: #e69a55;
  box-shadow: 0 0 10px rgba(230, 154, 85, 0.7);
}

.missing-env {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin-top: 11px;
}

.missing-env span,
.missing-chips span {
  padding: 3px 7px;
  border: 1px solid rgba(240, 165, 92, 0.17);
  border-radius: 4px;
  color: rgba(255, 197, 130, 0.65);
  font-family: var(--font-mono, monospace);
  font-size: 8px;
  letter-spacing: 0.03em;
}

.pipeline {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 0;
  margin: 17px 0 0;
  padding-top: 14px;
  border-top: 1px solid rgba(255, 210, 157, 0.08);
}

.pipeline > div {
  min-width: 0;
  padding-right: 10px;
}

.pipeline > div + div {
  padding-left: 12px;
  border-left: 1px solid rgba(255, 210, 157, 0.08);
}

.pipeline dt {
  color: rgba(255, 191, 119, 0.4);
  font-family: var(--font-mono, monospace);
  font-size: 7px;
  letter-spacing: 0.16em;
}

.pipeline dd {
  overflow: hidden;
  margin: 6px 0 0;
  color: rgba(255, 231, 204, 0.64);
  font-size: 9px;
  line-height: 1.5;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.session-tag {
  padding: 3px 6px;
  border: 1px solid rgba(255, 218, 173, 0.12);
  border-radius: 4px;
  color: rgba(255, 212, 157, 0.44);
  font-family: var(--font-mono, monospace);
  font-size: 8px;
}

.progress {
  margin-top: 16px;
}

.progress__meta {
  display: flex;
  justify-content: space-between;
  margin-bottom: 7px;
  color: rgba(255, 225, 192, 0.45);
  font-size: 9px;
}

.progress__meta b {
  color: rgba(255, 201, 137, 0.76);
  font-family: var(--font-mono, monospace);
  font-size: 9px;
  font-weight: 500;
}

.progress__track {
  height: 2px;
  overflow: hidden;
  border-radius: 99px;
  background: rgba(255, 220, 178, 0.08);
}

.progress__track i {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: linear-gradient(90deg, #b96632, #f1aa63);
  transition: width 0.5s cubic-bezier(0.22, 1, 0.36, 1);
}

.field-list {
  display: flex;
  flex-direction: column;
  gap: 0;
  max-height: 230px;
  margin-top: 10px;
  overflow: auto;
  scrollbar-width: thin;
  scrollbar-color: rgba(255, 205, 145, 0.18) transparent;
}

.field {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.15fr);
  gap: 12px;
  padding: 8px 0;
  border-bottom: 1px solid rgba(255, 214, 168, 0.055);
}

.field span {
  overflow: hidden;
  color: rgba(255, 225, 193, 0.43);
  font-size: 10px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.field b {
  overflow: hidden;
  color: rgba(255, 235, 211, 0.82);
  font-size: 10px;
  font-weight: 500;
  text-align: right;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.field small {
  color: rgba(255, 220, 178, 0.4);
  font-size: 8px;
}

.draft-placeholder {
  margin: 15px 0 4px;
  color: rgba(255, 225, 191, 0.31);
  font-size: 10px;
  line-height: 1.8;
}

.missing-block {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid rgba(255, 210, 157, 0.08);
}

.missing-block__title {
  color: rgba(255, 197, 137, 0.56);
  font-size: 9px;
}

.missing-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin-top: 8px;
}

.reasoning-note {
  margin-top: 12px;
  padding: 10px 11px;
  border: 1px solid rgba(255, 214, 164, 0.09);
  border-radius: 9px;
  background: rgba(255, 231, 200, 0.025);
}

.reasoning-note__meta {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  color: rgba(255, 194, 125, 0.4);
  font-family: var(--font-mono, monospace);
  font-size: 7px;
  letter-spacing: 0.12em;
}

.reasoning-note p {
  margin: 7px 0 0;
  color: rgba(255, 227, 196, 0.58);
  font-size: 9px;
  line-height: 1.7;
}

.confirm-button {
  width: 100%;
  min-height: 41px;
  margin-top: 15px;
  border: 1px solid rgba(255, 194, 127, 0.28);
  border-radius: 9px;
  background: rgba(255, 199, 137, 0.075);
  color: rgba(255, 226, 193, 0.78);
  font: inherit;
  font-size: 11px;
  letter-spacing: 0.04em;
  cursor: pointer;
  transition: 0.2s ease;
}

.confirm-button:hover:not(:disabled) {
  border-color: rgba(255, 193, 126, 0.48);
  background: rgba(255, 194, 127, 0.12);
}

.confirm-button:disabled {
  cursor: not-allowed;
  opacity: 0.35;
}

.confirm-button.is-armed {
  border-color: rgba(255, 169, 93, 0.55);
  background: rgba(206, 111, 47, 0.22);
  color: #ffe0ba;
}

.reset-link {
  display: block;
  margin: 12px auto 0;
  border: 0;
  background: none;
  color: rgba(255, 218, 177, 0.27);
  font: inherit;
  font-size: 9px;
  cursor: pointer;
}

.reset-link:hover {
  color: rgba(255, 218, 177, 0.52);
}

.success-block {
  display: flex;
  flex-direction: column;
  gap: 5px;
  margin-top: 15px;
  padding: 12px;
  border: 1px solid rgba(232, 174, 104, 0.23);
  border-radius: 9px;
  background: rgba(204, 123, 53, 0.1);
}

.success-block span {
  color: rgba(255, 194, 120, 0.44);
  font-family: var(--font-mono, monospace);
  font-size: 7px;
  letter-spacing: 0.16em;
}

.success-block b {
  color: #ffe5c2;
  font-size: 13px;
  font-weight: 500;
}

.success-block a {
  color: rgba(255, 209, 155, 0.62);
  font-size: 9px;
  text-decoration: none;
}

.safety-panel {
  padding-top: 15px;
  padding-bottom: 15px;
}

.safety-panel p {
  margin: 9px 0 0;
  color: rgba(255, 225, 192, 0.34);
  font-size: 9px;
  line-height: 1.75;
}

.safety-panel .source-note {
  margin-top: 5px;
  color: rgba(255, 225, 192, 0.24);
}

.source-note a {
  color: rgba(255, 196, 224, 0.48);
  text-decoration: none;
}

.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

@keyframes status-pulse {
  0%,
  100% {
    opacity: 0.7;
  }
  50% {
    opacity: 1;
  }
}

@keyframes atmosphere-drift {
  0%,
  100% {
    transform: translate(-50%, -50%) scale(0.94) rotate(-2deg);
  }
  50% {
    transform: translate(-50%, -50%) scale(1.03) rotate(2deg);
  }
}

@media (max-width: 1050px) {
  .lab-main {
    gap: 24px;
    width: calc(100% - 36px);
  }

  .orb-wrap {
    min-height: 0;
  }
}

@media (max-width: 820px) {
  .lab-head {
    grid-template-columns: auto 1fr auto;
    padding: 16px 18px;
  }

  .lab-title {
    text-align: left;
  }

  .lab-title__mark {
    display: none;
  }

  .lab-back span {
    display: none;
  }

  .lab-main {
    display: block;
    width: calc(100% - 28px);
    padding-top: 20px;
  }

  .voice-stage {
    padding: 0;
  }

  .voice-stage__caption {
    padding: 0;
  }

  .orb-wrap {
    min-height: 0;
  }

  .draft-panel {
    grid-template-columns: 1fr;
    margin-top: 26px;
  }
}

@media (max-width: 480px) {
  .lab-status {
    font-size: 0;
  }

  .lab-status__dot {
    width: 7px;
    height: 7px;
  }

  .orb-wrap {
    min-height: 330px;
  }

  .voice-stage__caption {
    display: block;
  }

  .model-chip {
    margin-top: 8px;
  }

  .transcript__body {
    height: 180px;
  }

  .pipeline {
    grid-template-columns: 1fr;
    gap: 10px;
  }

  .pipeline > div,
  .pipeline > div + div {
    padding: 0;
    border-left: 0;
  }
}

@media (prefers-reduced-motion: reduce) {
  .lab-status__dot.is-live,
  .lab-atmosphere__glow {
    animation: none;
  }

  .control,
  .progress__track i {
    transition: none;
  }
}


/* ---- Voice workspace v2：暖纸色实验控制台，状态与草稿核对优先 ---- */
.voice-lab {
  position: static;
  height: 100%;
  min-height: 0;
  overflow-y: auto;
  background: #f3f0ea;
  color: #2c2823;
}
.voice-lab::after { display: none; }
.lab-head {
  position: static;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
  min-height: 72px;
  padding: 14px 30px;
  border-bottom: 1px solid rgba(82, 67, 50, 0.1);
  background: rgba(250, 249, 245, 0.74);
  backdrop-filter: blur(14px);
}
.lab-heading { display: flex; align-items: center; gap: 12px; }
.lab-back {
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
  border: 1px solid rgba(82, 67, 50, 0.12);
  border-radius: 9px;
  background: #faf8f3;
  color: #736b61;
  transition: background 150ms ease, color 150ms ease, transform 120ms ease;
}
.lab-back:hover { background: #eee8df; color: #9f552f; }
.lab-back:active { transform: scale(.96); }
.lab-back svg { width: 17px; height: 17px; }
.lab-title { text-align: left; }
.lab-title__mark,
.voice-lab .eyebrow {
  color: #9a8c7d;
  font-size: 8px;
  font-weight: 600;
  letter-spacing: .16em;
}
.lab-title h1 {
  margin: 3px 0 0;
  font-family: var(--font-display);
  font-size: 20px;
  font-weight: 500;
  letter-spacing: .01em;
}
.lab-status {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 7px 10px;
  border: 1px solid rgba(82, 67, 50, 0.1);
  border-radius: 999px;
  background: #f8f6f1;
  color: #7d756b;
  font-size: 10px;
  letter-spacing: 0;
}
.lab-status__dot { width: 6px; height: 6px; background: #aaa298; box-shadow: none; }
.lab-status__dot.is-live { background: #c97447; box-shadow: 0 0 0 4px rgba(201,116,71,.1); }
.lab-status.is-error { color: #a15d45; background: #f9ece6; }
.lab-status.is-error .lab-status__dot { background: #b76342; }
.lab-main {
  position: static;
  display: grid;
  grid-template-columns: minmax(0, 1fr) 326px;
  align-items: start;
  gap: 18px;
  width: min(1260px, calc(100% - 48px));
  margin: 0 auto;
  padding: 24px 0 36px;
}
.voice-stage { display: block; width: 100%; min-width: 0; padding: 0; }
.draft-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  width: 100%;
  min-width: 0;
  margin: 0;
}
.voice-lab .panel {
  padding: 18px;
  border: 1px solid rgba(82, 67, 50, 0.11);
  border-radius: 16px;
  background: #fbfaf6;
  color: #2c2823;
  box-shadow: 0 1px 2px rgba(60,45,30,.025), 0 10px 28px rgba(60,45,30,.045);
  backdrop-filter: none;
}
.panel__head { align-items: center; gap: 12px; }
.voice-lab .panel h2 {
  margin: 4px 0 0;
  font-family: var(--font-sans);
  font-size: 15px;
  font-weight: 650;
  letter-spacing: 0;
}
.session-tag {
  padding: 4px 7px;
  border: 1px solid rgba(82,67,50,.09);
  border-radius: 6px;
  background: #f3f0e9;
  color: #91877a;
  font-family: var(--font-mono);
  font-size: 8px;
}
.progress { margin-top: 18px; }
.progress__meta { color: #81796f; font-size: 10px; }
.progress__meta b { color: #a75a34; font-size: 11px; font-variant-numeric: tabular-nums; }
.progress__track { height: 4px; margin-top: 8px; background: #e9e4dc; }
.progress__track i { background: #c97447; transition: width 300ms var(--ease-decelerate); }
.field-list { max-height: 286px; margin-top: 15px; overflow-y: auto; }
.field {
  display: grid;
  grid-template-columns: minmax(86px,.8fr) minmax(0,1.2fr);
  gap: 10px;
  padding: 10px 2px;
  border-bottom: 1px solid rgba(82,67,50,.075);
}
.field span { color: #837b70; font-size: 10px; }
.field b { color: #39332d; font-size: 11px; font-weight: 550; text-align: right; overflow-wrap: anywhere; }
.field small { color: #8d8378; font-size: 9px; }
.draft-placeholder {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  margin: 16px 0 0;
  padding: 13px;
  border-radius: 10px;
  background: #f4f1eb;
  color: #8a8176;
  font-size: 10px;
  line-height: 1.65;
  text-align: left;
}
.draft-placeholder p { margin: 0; }
.draft-placeholder__icon { display: grid; place-items: center; width: 20px; height: 20px; flex: none; border: 1px solid #d9d2c8; border-radius: 50%; color: #a89e91; font-size: 9px; }
.missing-block { margin-top: 15px; padding-top: 13px; border-top: 1px solid rgba(82,67,50,.08); }
.missing-block__title { color: #8d7968; font-size: 10px; }
.missing-chips { margin-top: 8px; }
.voice-lab .missing-chips span,
.voice-lab .missing-env span {
  padding: 4px 7px;
  border: 1px solid rgba(183,111,66,.13);
  border-radius: 6px;
  background: #f8eee6;
  color: #9b684b;
  font-family: var(--font-sans);
  font-size: 9px;
  letter-spacing: 0;
}
.reasoning-note { margin-top: 14px; padding: 11px; border-radius: 9px; background: #f3f0ea; }
.reasoning-note__meta { color: #998c7e; font-size: 7px; }
.reasoning-note p { margin-top: 6px; color: #766e64; font-size: 10px; line-height: 1.6; }
.voice-lab .confirm-button {
  width: 100%;
  min-height: 40px;
  margin-top: 18px;
  border: 1px solid #bd663b;
  border-radius: 9px;
  background: #c97447;
  color: #fffaf5;
  font-size: 11px;
  font-weight: 600;
  box-shadow: none;
}
.voice-lab .confirm-button:hover:not(:disabled) { background: #b9683f; }
.voice-lab .confirm-button:disabled { border-color: #ded8cf; background: #e8e3dc; color: #9a9288; opacity: 1; }
.voice-lab .confirm-button.is-armed { border-color: #9f5635; background: #a95c37; }
.confirm-note { margin: 7px 0 0; color: #9c9388; font-size: 8px; line-height: 1.5; text-align: center; }
.reset-link { margin-top: 10px; color: #9b9186; font-size: 9px; }
.reset-link:hover { color: #a15d45; }
.success-block { border: 1px solid rgba(113,137,91,.18); background: #f0f3eb; }
.success-block span { color: #7f8e6e; }
.success-block b { color: #46533a; }
.success-block a { color: #9e5b37; }
.voice-lab .config-panel { padding: 14px 16px; }
.service-line { display: flex; align-items: flex-start; gap: 10px; }
.service-line .config-dot { width: 6px; height: 6px; margin-top: 6px; flex: none; background: #aaa298; box-shadow: none; }
.service-line .config-dot.is-ready { background: #c97447; box-shadow: 0 0 0 4px rgba(201,116,71,.09); }
.voice-lab .service-line h2 { margin: 0; font-size: 11px; }
.service-line p { margin: 4px 0 0; color: #8c8378; font-size: 9px; line-height: 1.55; overflow-wrap: anywhere; }
.voice-lab .panel__warning { color: #a36147; font-size: 9px; }
.latency-line { display: flex; justify-content: space-between; margin-top: 10px; padding-top: 9px; border-top: 1px solid rgba(82,67,50,.08); color: #91877b; font-size: 9px; }
.latency-line b { color: #a75a34; font-weight: 600; }
.safety-note { display: flex; align-items: flex-start; gap: 10px; padding: 4px 6px; color: #8c8378; }
.safety-note svg { width: 18px; height: 18px; flex: none; margin-top: 1px; color: #9a8a79; }
.safety-note p { display: flex; flex-direction: column; gap: 3px; margin: 0; }
.safety-note b { color: #6f675d; font-size: 10px; font-weight: 600; }
.safety-note span { font-size: 9px; line-height: 1.55; }
@media (max-width: 1080px) {
  .lab-main { grid-template-columns: minmax(0,1fr) 294px; width: calc(100% - 32px); gap: 14px; }
}
@media (max-width: 880px) {
  .lab-main { grid-template-columns: 1fr; }
  .draft-panel { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); align-items: start; }
  .draft-card { grid-row: span 2; }
}
@media (max-width: 620px) {
  .lab-head { min-height: 64px; padding: 12px 16px; }
  .lab-title__mark { display: none; }
  .lab-title h1 { font-size: 17px; }
  .lab-status { max-width: 140px; padding: 6px 8px; }
  .lab-status span:last-child { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .lab-main { width: calc(100% - 24px); padding-top: 12px; }
  .draft-panel { grid-template-columns: 1fr; }
  .draft-card { grid-row: auto; }
}
@media (prefers-reduced-motion: reduce) {
  .lab-status__dot.is-live { animation: none; }
}


/* ---- 工作台前语音首页：单一任务，无侧栏与实验室面板 ---- */
.voice-home {
  height: 100%;
  min-height: 0;
  overflow-y: auto;
  background: #f8f7f4;
  color: #1d1c1a;
}
.voice-nav {
  position: absolute;
  top: 0;
  right: 0;
  left: 0;
  z-index: 10;
  display: flex;
  align-items: center;
  justify-content: space-between;
  height: 64px;
  padding: 0 30px;
  pointer-events: none;
}
.voice-brand { color: #5e5953; font-size: 13px; font-weight: 650; letter-spacing: -.015em; }
.workbench-link {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  min-height: 34px;
  padding: 0 12px;
  border: 1px solid rgba(82,67,50,.1);
  border-radius: 9px;
  background: rgba(255,255,255,.45);
  color: #6f6860;
  font-size: 11px;
  text-decoration: none;
  pointer-events: auto;
  backdrop-filter: blur(12px);
  transition: transform 100ms ease-out, background 160ms ease, color 160ms ease;
}
.workbench-link:hover { background: #fffdfa; color: #9f552f; }
.workbench-link:active { transform: scale(.97); }
.workbench-link svg { width: 14px; height: 14px; }
.voice-home__main { width: min(100%,1120px); min-height: 100%; margin: 0 auto; }
.voice-home__main :deep(.glass-stage:not(.is-open) .glass-bloom) { display: none; }
.voice-home__main :deep(.glass-stage:not(.is-open) .glass-rays) { opacity: .16; }
.voice-error { width: min(calc(100% - 32px),680px); margin: -18px auto 18px; padding: 10px 14px; border: 1px solid #ecd7cc; border-radius: 10px; background: #fff7f2; color: #9b563c; font-size: 11px; line-height: 1.55; text-align: center; }
@media (max-width: 620px) {
  .voice-nav { height: 56px; padding: 0 16px; }
  .voice-brand { font-size: 12px; }
  .workbench-link { min-height: 32px; padding-inline: 10px; font-size: 10px; }
}
@media (prefers-reduced-motion: reduce) {
  .workbench-link { transition: none; }
}


/* Jarvis 是工作台内的功能视图；全屏字幕由 GlassOrbStage 自身接管。 */
.jarvis-page { height: 100%; min-height: 0; overflow: auto; background: var(--bg); color: var(--ink); }
</style>
