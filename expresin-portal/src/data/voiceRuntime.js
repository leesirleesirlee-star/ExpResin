import { reactive } from 'vue'
import { StepFunRealtimeClient } from './stepfunRealtime.js'
import { api } from './api.js'
import { auth } from './auth.js'
import { emitVoiceEvent } from './voicePages.js'

/**
 * 全局语音运行时。
 *
 * 语音连接（WebSocket + 音频上下文 + 麦克风）放在模块级，而不是页面组件里：
 * 页面切换时组件会卸载，但语音会话必须活着，否则「在语音台说话 → 跳到新建实验页」
 * 会被迫断线重连，模型上下文和对话记录一起丢。
 *
 * 页面组件只做两件事：bind() 订阅回调渲染自己的 UI，离开时 unbind()。
 * 真正的连接只由这里创建和关闭。
 */

const VOICE_API = (import.meta.env.VITE_VOICE_API_BASE || 'http://127.0.0.1:8010').replace(/\/$/, '')
const MAX_TRANSCRIPT = 120

export const voiceRuntime = reactive({
  status: 'idle', // idle | connecting | live | eof
  sessionId: '',
  pageId: '',
  micOn: false,
  provider: '',
  model: '',
  error: '',
})

/** 跨页面共用的对话记录；语音台与新建实验页都从这里取历史。 */
export const transcript = reactive([])

let client = null
let connecting = null
let handlers = null
let handoff = false
let seq = 0

function fan(name, ...args) {
  try {
    handlers?.[name]?.(...args)
  } catch (error) {
    console.warn(`[voiceRuntime] handler ${name} failed:`, error)
  }
}

function timeLabel(at) {
  try {
    return new Date(at).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })
  } catch {
    return ''
  }
}

/** 记录一轮对话。重复文本（重连回放、字幕抖动）直接丢弃。 */
export function pushTranscript(role, text, at = Date.now(), via = 'voice') {
  const clean = String(text || '').trim()
  if (!clean) return null
  const last = transcript[transcript.length - 1]
  if (last && last.role === role && last.text === clean) return last
  const entry = {
    id: `${role}-${at}-${seq++}`,
    role,
    text: clean,
    at,
    time: timeLabel(at),
    via,
  }
  transcript.push(entry)
  if (transcript.length > MAX_TRANSCRIPT) transcript.splice(0, transcript.length - MAX_TRANSCRIPT)
  emitVoiceEvent('transcript', entry)
  return entry
}

export function clearTranscript() {
  transcript.splice(0, transcript.length)
}

export function getClient() {
  return client
}

export function isLive() {
  return Boolean(client?.ready) && voiceRuntime.status === 'live'
}

/**
 * 绑定当前页面的回调，返回「只撤销自己」的解绑函数。
 * 页面切换时新旧页面会短暂共存，不能用无条件置空，否则新页刚绑上的回调会被
 * 旧页的卸载清掉（表现为跳页后语音字幕/表单回填全部失效）。
 */
export function bind(next) {
  const target = next || null
  handlers = target
  return () => {
    if (handlers === target) handlers = null
  }
}

export function markHandoff() {
  handoff = true
}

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

async function ensurePortalSession(existing) {
  if (existing) return existing
  if (voiceRuntime.sessionId) return voiceRuntime.sessionId
  const created = await api.createSession({ template_id: 'expresin_template_v1', project_id: 'DEMO' })
  return created.id
}

async function requestCredentials(sid, page, voice, speed) {
  const controller = new AbortController()
  const timer = window.setTimeout(() => controller.abort(), 15000)
  try {
    const response = await fetch(`${VOICE_API}/api/voice/session`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${auth.token}`,
      },
      body: JSON.stringify({ session_id: sid, page: page || undefined }),
      signal: controller.signal,
    })
    const body = await response.json().catch(() => ({}))
    if (!response.ok) {
      const detail = body.detail
      const text =
        typeof detail === 'string' ? detail : detail?.message || `创建语音会话失败（HTTP ${response.status}）`
      const missing = detail?.missing_env || body.missing_env
      throw new Error(Array.isArray(missing) && missing.length ? `${text}；缺少 ${missing.join('、')}` : text)
    }
    if (voice) body.voice = voice
    if (speed) body.speed = speed
    return body
  } catch (error) {
    if (error.name === 'AbortError') throw new Error('创建语音会话超时，请检查语音桥（8010）和网络。')
    throw error
  } finally {
    window.clearTimeout(timer)
  }
}

/**
 * 建立（或复用）全局语音连接。
 * 已有活动连接时只切换页面上下文，不重连、不清空记录。
 */
export async function open({ sessionId = '', page = null, voice = '', speed = 1, autoMic = true } = {}) {
  if (isLive()) {
    // 同一个实验会话：只切换页面上下文，保持连续。
    if (!sessionId || sessionId === voiceRuntime.sessionId) {
      sendPage(page, sessionId || voiceRuntime.sessionId)
      return client
    }
    // 换到另一份实验（新实验/别的草稿）：旧会话的写入目标已失效，必须重连。
    close()
  }
  if (connecting) return connecting

  connecting = (async () => {
    voiceRuntime.status = 'connecting'
    voiceRuntime.error = ''
    try {
      const sid = await ensurePortalSession(sessionId)
      voiceRuntime.sessionId = sid
      const credentials = await requestCredentials(sid, page, voice, speed)
      voiceRuntime.provider = credentials.provider || ''
      voiceRuntime.model = credentials.model || ''

      const instance = new StepFunRealtimeClient({
        speed,
        inputSampleRate: Number(credentials.input_rate) || 24000,
        fullDuplex: Boolean(credentials.full_duplex),
        serverSpeed: Boolean(credentials.full_duplex) && credentials.provider === 'doubao',
        onReady: (info) => {
          if (info?.model) voiceRuntime.model = info.model
          fan('onReady', info)
        },
        onState: (state) => {
          if (state === 'listening') voiceRuntime.status = 'live'
          fan('onState', state)
        },
        onCaption: (caption) => {
          if (caption?.final) {
            // 先落跨页面记录，再广播给当前页面（中栏对话、语音台字幕都靠这条事件）。
            pushTranscript(caption.role, caption.text)
            emitVoiceEvent('caption', { role: caption.role, text: caption.text, final: true })
          }
          fan('onCaption', caption)
        },
        onFormState: (message) => {
          emitVoiceEvent('form_state', message)
          fan('onFormState', message)
        },
        onReasoning: (message) => fan('onReasoning', message),
        onMetrics: (message) => fan('onMetrics', message),
        onDelegation: (message) => fan('onDelegation', message),
        onNavigate: (message) => {
          emitVoiceEvent('navigate', message)
          fan('onNavigate', message)
        },
        onPageState: (message) => {
          emitVoiceEvent('page_state', message)
          fan('onPageState', message)
        },
        onError: (message) => {
          voiceRuntime.error = message || ''
          fan('onError', message)
        },
        onClose: (payload) => {
          client = null
          voiceRuntime.status = 'idle'
          voiceRuntime.micOn = false
          fan('onClose', payload)
        },
      })

      const wsUrl = new URL(resolveWsUrl(credentials.ws_url))
      if (voice) wsUrl.searchParams.set('voice', voice)
      if (speed) wsUrl.searchParams.set('speed', String(speed))
      await instance.connect(wsUrl.toString())

      client = instance
      voiceRuntime.status = 'live'
      voiceRuntime.pageId = page?.id || ''
      sendPage(page, sid)

      if (autoMic) {
        try {
          await instance.startMic()
          voiceRuntime.micOn = true
        } catch (error) {
          console.warn('[voiceRuntime] mic unavailable:', error)
          voiceRuntime.micOn = false
        }
      }
      return instance
    } catch (error) {
      voiceRuntime.status = 'idle'
      voiceRuntime.error = error?.message || String(error)
      client?.close()
      client = null
      throw error
    } finally {
      connecting = null
    }
  })()

  return connecting
}

/** 切换页面上下文（不重连）：决定提示词、工具集和写入目标。 */
export function sendPage(page, sessionId = voiceRuntime.sessionId) {
  if (!client?.ready) return false
  const ok = client.sendPage(page, sessionId)
  if (ok) {
    voiceRuntime.pageId = page?.id || voiceRuntime.pageId
    // 页面会话变化时，语音写入目标随之更新（例如切到另一份实验草稿）。
    if (sessionId) voiceRuntime.sessionId = sessionId
  }
  return ok
}

export function sendText(text) {
  return client?.sendText(text) || false
}

export function setSpeed(speed) {
  client?.setSpeed?.(speed)
}

export async function startMic() {
  if (!client) return false
  await client.startMic({ guardMs: 0 })
  voiceRuntime.micOn = true
  return true
}

export function stopMic() {
  client?.stopMic()
  voiceRuntime.micOn = false
}

export function close() {
  handoff = false
  try {
    client?.close()
  } catch {
    /* already closed */
  }
  client = null
  voiceRuntime.status = 'idle'
  voiceRuntime.micOn = false
}

/** 只有「语音驱动的跳页」才保留连接；用户主动离开语音页面时交给调用方 close()。 */
export function isHandoff() {
  return handoff
}
