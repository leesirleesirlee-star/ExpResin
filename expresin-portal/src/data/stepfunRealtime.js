const SAMPLE_RATE = 24000
const INPUT_BUFFER_SIZE = 1024
const READY_TIMEOUT_MS = 20000
const PLAYBACK_RATE = 1.25
const PLAYBACK_GUARD_MS = 280
const MIC_START_GUARD_MS = 800

/**
 * 停播/取消后，短时间内的无 id 音频一律丢弃（防止旧响应尾包被重新排队）。
 * 豆包打断使用上游原生事件，不在浏览器里用音量阈值猜测用户意图。
 */
const AUDIO_DROP_AFTER_CLEAR_MS = 260
const BLOCKED_RESPONSE_TTL_MS = 8000

/**
 * 播放线程的 AudioWorklet。
 *
 * 原来用 AudioBufferSourceNode 在主线程按 nextTime 逐段 start()，一旦路由切换、
 * WebGL 编译等把主线程卡住 100ms 以上，播放队列就会断粮，听感就是「每次跳页都卡一下」。
 * 把 PCM 队列放到音频线程后，主线程抖动只会让环形缓冲变浅，不会直接造成断音。
 */
const PLAYER_WORKLET_SOURCE = `
class ExpResinPcmPlayer extends AudioWorkletProcessor {
  constructor() {
    super()
    this.chunks = []
    this.offset = 0
    this.port.onmessage = (event) => {
      const data = event.data || {}
      if (data.type === 'push' && data.samples && data.samples.length) {
        this.chunks.push(data.samples)
      } else if (data.type === 'clear') {
        this.chunks = []
        this.offset = 0
      }
    }
  }
  process(inputs, outputs) {
    const channel = outputs[0] && outputs[0][0]
    if (!channel) return true
    let index = 0
    while (index < channel.length) {
      const head = this.chunks[0]
      if (!head) {
        channel.fill(0, index)
        break
      }
      const take = Math.min(channel.length - index, head.length - this.offset)
      channel.set(head.subarray(this.offset, this.offset + take), index)
      index += take
      this.offset += take
      if (this.offset >= head.length) {
        this.chunks.shift()
        this.offset = 0
      }
    }
    return true
  }
}
registerProcessor('expresin-pcm-player', ExpResinPcmPlayer)
`

/**
 * 采集线程的 AudioWorklet。
 *
 * `createScriptProcessor` 已废弃，且 onaudioprocess 在主线程回调，路由过渡、WebGL
 * 编译、Vue 大量更新时主线程一抖就丢上行帧。这里把采集挪到音频线程，按
 * INPUT_BUFFER_SIZE 累积成帧再 postMessage 回主线程，主线程只做下采样 + base64 + 发送。
 */
const MIC_WORKLET_SOURCE = `
class ExpResinMicCapture extends AudioWorkletProcessor {
  constructor() {
    super()
    this.buffer = new Float32Array(0)
    this.frameSize = ${INPUT_BUFFER_SIZE}
    this.port.onmessage = (event) => {
      const data = event.data || {}
      if (data.type === 'set-frame' && data.frameSize > 0) {
        this.frameSize = data.frameSize
      }
    }
  }
  process(inputs) {
    const channel = inputs[0] && inputs[0][0]
    if (channel && channel.length) {
      const next = new Float32Array(this.buffer.length + channel.length)
      next.set(this.buffer)
      next.set(channel, this.buffer.length)
      this.buffer = next
      while (this.buffer.length >= this.frameSize) {
        const frame = this.buffer.slice(0, this.frameSize)
        this.buffer = this.buffer.slice(this.frameSize)
        this.port.postMessage({ samples: frame })
      }
    }
    return true
  }
}
registerProcessor('expresin-mic-capture', ExpResinMicCapture)
`

function base64ToBytes(value) {
  if (!value) return new Uint8Array(0)
  const binary = atob(value)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i)
  return bytes
}

function bytesToBase64(bytes) {
  if (!bytes.length) return ''
  let binary = ''
  const chunk = 0x8000
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk))
  }
  return btoa(binary)
}

function downsampleToPcm16(input, inputRate, outputRate = SAMPLE_RATE) {
  const ratio = inputRate / outputRate
  const length = Math.max(1, Math.floor(input.length / ratio))
  const out = new Int16Array(length)
  for (let i = 0; i < length; i += 1) {
    const position = i * ratio
    const index = Math.floor(position)
    const next = Math.min(index + 1, input.length - 1)
    const mix = input[index] * (1 - (position - index)) + input[next] * (position - index)
    const sample = Math.max(-1, Math.min(1, Number.isFinite(mix) ? mix : 0))
    out[i] = sample < 0 ? Math.round(sample * 0x8000) : Math.round(sample * 0x7fff)
  }
  return out
}

function analyserLevel(analyser, buffer) {
  if (!analyser || !buffer) return 0
  analyser.getFloatTimeDomainData(buffer)
  let sum = 0
  for (let i = 0; i < buffer.length; i += 1) {
    const value = buffer[i]
    sum += value * value
  }
  return Math.min(1, Math.sqrt(sum / buffer.length) * 6.2)
}

const STRETCH_FRAME = 1024
const STRETCH_HOP_OUT = STRETCH_FRAME / 2
const STRETCH_SEARCH = 192
const STRETCH_WINDOW = (() => {
  const window = new Float32Array(STRETCH_FRAME)
  for (let i = 0; i < STRETCH_FRAME; i += 1) {
    window[i] = 0.5 * (1 - Math.cos((2 * Math.PI * i) / (STRETCH_FRAME - 1)))
  }
  return window
})()

// WSOLA：用波形相似搜索 + Hann 交叠，实现不变调的 1.25x 语速。
export class PCMTimeStretcher {
  constructor(speed = PLAYBACK_RATE) {
    this.hopOut = STRETCH_HOP_OUT
    this.hopIn = Math.round(this.hopOut * speed)
    this.input = new Float32Array(0)
    this.inputStart = 0
    this.output = new Float32Array(0)
    this.windowSum = new Float32Array(0)
    this.outputStart = 0
    this.nextInput = 0
    this.outputPos = 0
    this.emitted = 0
    this.prevStart = 0
  }

  setSpeed(speed) {
    const value = Number(speed)
    if (Number.isFinite(value) && value >= 0.75 && value <= 2) {
      this.hopIn = Math.round(this.hopOut * value)
    }
  }

  /**
   * 1x 时不需要时间伸缩：直通既省 CPU，也避免 WSOLA 的交叠窗让首字更迟。
   * 豆包把语速放在服务端（serverSpeed），前端固定 1x，正好走这条快路。
   */
  isBypass() {
    return Math.abs(this.hopIn - this.hopOut) < 2
  }

  push(floats) {
    if (!floats.length) return null
    const next = new Float32Array(this.input.length + floats.length)
    next.set(this.input)
    next.set(floats, this.input.length)
    this.input = next
    while (this._canFrame()) this._frame()
    return this._drain()
  }

  reset() {
    this.input = new Float32Array(0)
    this.inputStart = 0
    this.output = new Float32Array(0)
    this.windowSum = new Float32Array(0)
    this.outputStart = 0
    this.nextInput = 0
    this.outputPos = 0
    this.emitted = 0
    this.prevStart = 0
  }

  _inputEnd() {
    return this.inputStart + this.input.length
  }

  _canFrame() {
    return this._inputEnd() >= this.nextInput + STRETCH_SEARCH + STRETCH_FRAME
  }

  _frame() {
    const base = this.nextInput
    const inputStart = this.inputStart
    const inputEnd = this._inputEnd()
    const lower = Math.max(inputStart, base - STRETCH_SEARCH)
    const upper = Math.min(inputEnd - STRETCH_FRAME, base + STRETCH_SEARCH)
    let best = Math.max(inputStart, Math.min(base, inputEnd - STRETCH_FRAME))

    if (this.outputPos > 0) {
      const refStart = this.prevStart + this.hopOut
      if (refStart >= inputStart && refStart + this.hopOut <= inputEnd) {
        let bestScore = -Infinity
        const refOffset = refStart - inputStart
        for (let candidate = lower; candidate <= upper; candidate += 2) {
          const offset = candidate - inputStart
          let score = 0
          for (let i = 0; i < this.hopOut; i += 2) {
            score += this.input[offset + i] * this.input[refOffset + i]
          }
          if (score > bestScore) {
            bestScore = score
            best = candidate
          }
        }
      }
    }

    best = Math.max(inputStart, Math.min(best, inputEnd - STRETCH_FRAME))
    const outAbs = this.outputPos
    this._ensureOutput(outAbs + STRETCH_FRAME)
    const outOffset = outAbs - this.outputStart
    const inOffset = best - inputStart
    for (let i = 0; i < STRETCH_FRAME; i += 1) {
      const weight = STRETCH_WINDOW[i]
      this.output[outOffset + i] += this.input[inOffset + i] * weight
      this.windowSum[outOffset + i] += weight
    }
    this.prevStart = best
    this.nextInput += this.hopIn
    this.outputPos += this.hopOut
    this._trimInput()
  }

  _ensureOutput(absEnd) {
    if (absEnd <= this.outputStart + this.output.length) return
    const needed = absEnd - this.outputStart
    const output = new Float32Array(needed)
    output.set(this.output)
    this.output = output
    const sum = new Float32Array(needed)
    sum.set(this.windowSum)
    this.windowSum = sum
  }

  _drain() {
    const finalized = this.outputPos
    if (finalized <= this.emitted) return null
    const from = this.emitted - this.outputStart
    const to = finalized - this.outputStart
    if (from < 0 || to > this.output.length) return null
    const chunk = new Float32Array(to - from)
    for (let i = 0; i < chunk.length; i += 1) {
      const sum = this.windowSum[from + i]
      chunk[i] = sum > 1e-6 ? this.output[from + i] / sum : 0
    }
    this.emitted = finalized
    this.output = this.output.slice(to)
    this.windowSum = this.windowSum.slice(to)
    this.outputStart = finalized
    return chunk
  }

  _trimInput() {
    const keepFrom = Math.max(
      this.inputStart,
      this.nextInput - this.hopIn - STRETCH_SEARCH * 2,
    )
    const drop = keepFrom - this.inputStart
    if (drop <= 0) return
    this.input = this.input.slice(drop)
    this.inputStart = keepFrom
  }
}

class PCMPlayer {
  constructor(context, speed = PLAYBACK_RATE) {
    this.context = context
    this.gain = context.createGain()
    this.analyser = context.createAnalyser()
    this.analyser.fftSize = 512
    this.analyser.smoothingTimeConstant = 0.84
    this.levels = new Float32Array(this.analyser.fftSize)
    this.gain.connect(this.analyser)
    this.analyser.connect(context.destination)
    this.stretcher = new PCMTimeStretcher(speed)
    this.sources = new Set()
    this.nextTime = context.currentTime
    this.accepting = true
    this.muted = false
    this.onIdle = null

    /** 'init' → worklet 加载中；'worklet' → 音频线程播放；'fallback' → 主线程调度。 */
    this._mode = 'init'
    this._node = null
    this._pending = []
    this._queuedUntil = 0
    this._idleTimer = 0
    this._destroyed = false
    this._ready = this._initWorklet()
  }

  async _initWorklet() {
    try {
      if (!this.context?.audioWorklet?.addModule || typeof AudioWorkletNode === 'undefined') {
        throw new Error('AudioWorklet 不可用')
      }
      const url = URL.createObjectURL(
        new Blob([PLAYER_WORKLET_SOURCE], { type: 'application/javascript' }),
      )
      try {
        await this.context.audioWorklet.addModule(url)
      } finally {
        URL.revokeObjectURL(url)
      }
      if (this._destroyed) return
      const node = new AudioWorkletNode(this.context, 'expresin-pcm-player', {
        numberOfInputs: 0,
        numberOfOutputs: 1,
        outputChannelCount: [1],
      })
      node.connect(this.gain)
      this._node = node
      this._mode = 'worklet'
      const pending = this._pending
      this._pending = []
      for (const chunk of pending) this._pushWorklet(chunk)
    } catch (error) {
      console.warn('[voice] AudioWorklet 回退到主线程播放：', error)
      if (this._destroyed) return
      this._mode = 'fallback'
      const pending = this._pending
      this._pending = []
      for (const chunk of pending) this._schedule(chunk)
    }
  }

  appendBase64(value) {
    if (!this.accepting) return
    if (this.muted) this.unmute()
    const bytes = base64ToBytes(value)
    if (bytes.byteLength < 2) return
    const pcm = new Int16Array(bytes.buffer, bytes.byteOffset, bytes.byteLength >> 1)
    const floats = new Float32Array(pcm.length)
    for (let i = 0; i < pcm.length; i += 1) floats[i] = pcm[i] / 32768
    const stretched = this.stretcher.isBypass() ? floats : this.stretcher.push(floats)
    if (stretched?.length) this._play(stretched)
  }

  _play(floats) {
    if (this._mode === 'worklet') {
      this._pushWorklet(floats)
      return
    }
    if (this._mode === 'init') {
      this._pending.push(floats)
      return
    }
    this._schedule(floats)
  }

  _pushWorklet(floats) {
    if (!this._node || this._destroyed) return
    // 队列在音频线程消费，主线程只负责投递；转移所有权避免再复制一份。
    this._node.port.postMessage({ type: 'push', samples: floats }, [floats.buffer])
    const now = this.context.currentTime
    this._queuedUntil = Math.max(this._queuedUntil, now) + floats.length / SAMPLE_RATE
    this._armIdle()
  }

  _schedule(floats) {
    const buffer = this.context.createBuffer(1, floats.length, SAMPLE_RATE)
    buffer.copyToChannel(floats, 0)
    const source = this.context.createBufferSource()
    source.buffer = buffer
    source.connect(this.gain)
    const now = this.context.currentTime
    if (this.nextTime < now + 0.02) this.nextTime = now + 0.02
    source.start(this.nextTime)
    this.nextTime += buffer.duration
    this.sources.add(source)
    source.onended = () => {
      this.sources.delete(source)
      if (this.sources.size === 0) this.onIdle?.()
    }
  }

  /** 用播放时长估算「什么时候播完」，避免音频线程每帧回传造成的抖动。 */
  _armIdle() {
    if (this._mode !== 'worklet') return
    window.clearTimeout(this._idleTimer)
    const remaining = Math.max(0, this._queuedUntil - this.context.currentTime)
    this._idleTimer = window.setTimeout(() => {
      this._idleTimer = 0
      if (this.isActive()) {
        this._armIdle()
        return
      }
      this.onIdle?.()
    }, Math.ceil(remaining * 1000) + 60)
  }

  setSpeed(speed) {
    this.stretcher.setSpeed(speed)
  }

  setAccepting(value) {
    this.accepting = Boolean(value)
  }

  unmute() {
    if (!this.context) return
    const now = this.context.currentTime
    this.muted = false
    this.gain.gain.cancelScheduledValues(now)
    this.gain.gain.setValueAtTime(1, now)
  }

  /**
   * 打断时做 18ms 淡出再清队列：既不会「拖完这句话」，也不会在波形中间硬切出爆音。
   */
  mute(fade = 0.018) {
    if (!this.context) return
    const now = this.context.currentTime
    this.muted = true
    this.gain.gain.cancelScheduledValues(now)
    this.gain.gain.setValueAtTime(this.gain.gain.value, now)
    this.gain.gain.linearRampToValueAtTime(0, now + fade)
  }

  isActive() {
    if (!this.context) return false
    if (this._mode === 'worklet') {
      return this._queuedUntil > this.context.currentTime + 0.004
    }
    if (this._mode === 'init') return this._pending.length > 0
    return this.sources.size > 0 || this.nextTime > this.context.currentTime + 0.02
  }

  interrupt() {
    this.accepting = false
    this.mute()
    window.clearTimeout(this._idleTimer)
    this._idleTimer = 0
    this._pending = []
    this._queuedUntil = 0
    try {
      this._node?.port.postMessage({ type: 'clear' })
    } catch {
      /* 端口已关闭 */
    }
    for (const source of this.sources) {
      try {
        source.stop()
      } catch {
        /* source may have ended */
      }
    }
    this.sources.clear()
    this.stretcher.reset()
    this.nextTime = this.context.currentTime
    this.onIdle?.()
  }

  level() {
    return analyserLevel(this.analyser, this.levels)
  }

  close() {
    this._destroyed = true
    this.interrupt()
    window.clearTimeout(this._idleTimer)
    try {
      this._node?.disconnect()
      this.gain.disconnect()
      this.analyser.disconnect()
    } catch {
      /* already disconnected */
    }
    this._node = null
  }
}

export class StepFunRealtimeClient {
  constructor({
    speed = PLAYBACK_RATE,
    inputSampleRate = SAMPLE_RATE,
    fullDuplex = false,
    serverSpeed = false,
    onReady,
    onState,
    onCaption,
    onFormState,
    onReasoning,
    onMetrics,
    onDelegation,
    onNavigate,
    onPageState,
    onSetTheme,
    onEndConversation,
    onError,
    onClose,
  } = {}) {
    this.speed = Math.max(0.75, Math.min(2, Number(speed) || PLAYBACK_RATE))
    this.inputSampleRate = Math.max(8000, Math.min(48000, Number(inputSampleRate) || SAMPLE_RATE))
    this.fullDuplex = Boolean(fullDuplex)
    this.serverSpeed = Boolean(serverSpeed)
    this.onReady = onReady
    this.onState = onState
    this.onCaption = onCaption
    this.onFormState = onFormState
    this.onReasoning = onReasoning
    this.onMetrics = onMetrics
    this.onDelegation = onDelegation
    this.onNavigate = onNavigate
    this.onPageState = onPageState
    this.onSetTheme = onSetTheme
    this.onEndConversation = onEndConversation
    this.onError = onError
    this.onClose = onClose

    this.ws = null
    this.context = null
    this.player = null
    this.stream = null
    this.source = null
    this.inputAnalyser = null
    this.inputLevels = null
    this.processor = null
    this.micWorkletNode = null
    this.silentGain = null
    this.micEnabled = false
    this.ready = false
    this.closed = false
    this.explicitClose = false
    this._readyResolve = null
    this._readyReject = null
    this._micGateUntil = 0
    this._assistantActive = false
    this._deferredListening = false
    this._interruptBlockedUntil = 0
    /** 当前正在播放/接收的 response；打断后旧 id 的尾包一律丢弃。 */
    this._activeResponseId = ''
    this._blockedResponses = new Map()
    /** 电平采样缓存：同一帧内多个组件重复读 analyser 时只读一次。 */
    this._levelsCache = null
    this._levelsCacheAt = 0
  }

  async connect(wsUrl) {
    if (this.ws) throw new Error('语音连接已经建立')
    if (!wsUrl) throw new Error('缺少语音 WebSocket 地址')

    const Ctx = window.AudioContext || window.webkitAudioContext
    if (!Ctx) throw new Error('当前浏览器不支持 Web Audio API，无法进行语音对话')

    this.context = new Ctx({ sampleRate: SAMPLE_RATE })
    if (this.context.state === 'suspended') await this.context.resume()
    this.player = new PCMPlayer(this.context, this.serverSpeed ? 1 : this.speed)
    this.player.onIdle = () => {
      this._assistantActive = false
      if (!this._deferredListening) return
      this._deferredListening = false
      this.onState?.('listening')
    }

    const ready = new Promise((resolve, reject) => {
      this._readyResolve = resolve
      this._readyReject = reject
    })
    let readyTimer = null
    const readyWithTimeout = Promise.race([
      ready,
      new Promise((_, reject) => {
        readyTimer = window.setTimeout(() => {
          reject(new Error('语音桥就绪超时，请检查 8010 服务和 StepFun 配置'))
        }, READY_TIMEOUT_MS)
      }),
    ])

    try {
      await new Promise((resolve, reject) => {
        this.ws = new WebSocket(wsUrl)
        this.ws.onopen = () => resolve()
        this.ws.onerror = () => reject(new Error('无法连接语音桥'))
        this.ws.onmessage = (event) => this._handleMessage(event.data)
        this.ws.onclose = (event) => this._handleClose(event)
      })
      await readyWithTimeout
      this.ready = true
      return this
    } catch (error) {
      this._dispose()
      throw error
    } finally {
      if (readyTimer) window.clearTimeout(readyTimer)
    }
  }

  setSpeed(speed) {
    const value = Math.max(0.75, Math.min(2, Number(speed) || this.speed))
    this.speed = value
    if (this.serverSpeed) {
      if (this.ready && this.ws?.readyState === WebSocket.OPEN) {
        this.ws.send(JSON.stringify({ type: 'speed', speed: this.speed }))
      }
      return
    }
    this.player?.setSpeed(value)
  }

  async startMic({ guardMs = MIC_START_GUARD_MS } = {}) {
    if (this.micEnabled) return
    if (!this.context || !this.ws || this.ws.readyState !== WebSocket.OPEN) {
      throw new Error('语音连接尚未就绪')
    }
    if (!navigator.mediaDevices?.getUserMedia) {
      throw new Error('当前浏览器不支持麦克风采集')
    }
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    })
    const source = this.context.createMediaStreamSource(stream)
    const analyser = this.context.createAnalyser()
    analyser.fftSize = 512
    analyser.smoothingTimeConstant = 0.82
    const silentGain = this.context.createGain()
    silentGain.gain.value = 0

    // 采集迁到 AudioWorklet（音频线程累积成帧）；不可用时回退到 ScriptProcessor。
    let processor = null
    let micNode = null
    if (this.context.audioWorklet?.addModule && typeof AudioWorkletNode !== 'undefined') {
      try {
        const url = URL.createObjectURL(
          new Blob([MIC_WORKLET_SOURCE], { type: 'application/javascript' }),
        )
        try {
          await this.context.audioWorklet.addModule(url)
        } finally {
          URL.revokeObjectURL(url)
        }
        micNode = new AudioWorkletNode(this.context, 'expresin-mic-capture', {
          numberOfInputs: 1,
          numberOfOutputs: 1,
          outputChannelCount: [1],
        })
        micNode.port.postMessage({ type: 'set-frame', frameSize: INPUT_BUFFER_SIZE })
        micNode.port.onmessage = (event) => {
          const samples = event.data?.samples
          if (samples?.length) this._sendInputSamples(samples)
        }
      } catch (error) {
        console.warn('[voice] AudioWorklet 采集不可用，回退 ScriptProcessor：', error)
        micNode = null
      }
    }

    if (micNode) {
      analyser.connect(micNode)
      micNode.connect(silentGain)
    } else {
      processor = this.context.createScriptProcessor(INPUT_BUFFER_SIZE, 1, 1)
      analyser.connect(processor)
      processor.connect(silentGain)
      processor.onaudioprocess = (event) => this._sendInputAudio(event)
    }
    silentGain.connect(this.context.destination)
    source.connect(analyser)

    this.stream = stream
    this.source = source
    this.inputAnalyser = analyser
    this.inputLevels = new Float32Array(analyser.fftSize)
    this.processor = processor
    this.micWorkletNode = micNode
    this.silentGain = silentGain
    this.micEnabled = true
    this._micGateUntil = this.fullDuplex
      ? 0
      : performance.now() + Math.max(0, Number(guardMs) || 0)
  }

  stopMic({ clear = true } = {}) {
    this.micEnabled = false
    if (this.processor) this.processor.onaudioprocess = null
    if (this.micWorkletNode) this.micWorkletNode.port.onmessage = null
    try {
      this.processor?.disconnect()
      this.micWorkletNode?.disconnect()
      this.inputAnalyser?.disconnect()
      this.source?.disconnect()
      this.silentGain?.disconnect()
    } catch {
      /* already disconnected */
    }
    this.stream?.getTracks().forEach((track) => track.stop())
    this.stream = null
    this.source = null
    this.inputAnalyser = null
    this.inputLevels = null
    this.processor = null
    this.micWorkletNode = null
    this.silentGain = null
    if (clear && this.ready && this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify({ type: 'clear_audio' }))
    }
  }

  sendText(text) {
    const clean = String(text || '').trim()
    if (!clean || !this.ready || this.ws?.readyState !== WebSocket.OPEN) return false
    this.ws.send(JSON.stringify({ type: 'text', text: clean.slice(0, 4000) }))
    return true
  }

  /** 上报当前页面与本页绑定的实验会话，让语音桥切换提示词与写入目标。 */
  sendPage(page, sessionId = '') {
    if (!this.ready || this.ws?.readyState !== WebSocket.OPEN) return false
    const source = page && typeof page === 'object' ? page : { id: String(page || '') }
    const payload = {
      type: 'page',
      page: {
        id: source.id || '',
        label: source.label || '',
        path: source.path || '',
      },
    }
    if (sessionId) payload.session_id = String(sessionId)
    this.ws.send(JSON.stringify(payload))
    return true
  }

  /**
   * 立刻停掉当前回答：本地先静音并清空播放队列，再通知桥取消上游生成。
   *
   * 顺序很关键——等 response.canceled 回来再停（网络往返 100~600ms），
   * 用户听到的就是「上一句还是播完了」。所以本地停播必须同步完成。
   */
  cancelResponse() {
    const responseId = this._activeResponseId
    this._activeResponseId = ''
    this._blockResponse(responseId)
    if (this.ready && this.ws?.readyState === WebSocket.OPEN) {
      const payload = { type: 'cancel' }
      if (responseId) payload.response_id = responseId
      this.ws.send(JSON.stringify(payload))
    }
    this._interruptBlockedUntil = performance.now() + AUDIO_DROP_AFTER_CLEAR_MS
    this._deferredListening = false
    this.player?.setAccepting(false)
    this.player?.interrupt()
    this._assistantActive = false
    this._micGateUntil = 0
    // 本地已经停了，UI 不该还显示「正在说」等桥回包。
    this.onState?.('listening')
  }

  interrupt() {
    this.cancelResponse()
  }

  isPlaying() {
    return Boolean(this.player?.isActive())
  }

  /** 记住「这个 response 已经作废」，晚到的音频尾包不会再被排进播放队列。 */
  _blockResponse(responseId) {
    const key = String(responseId || '')
    if (!key) return
    const now = performance.now()
    this._blockedResponses.set(key, now + BLOCKED_RESPONSE_TTL_MS)
    if (this._blockedResponses.size <= 16) return
    for (const [id, until] of this._blockedResponses) {
      if (until <= now) this._blockedResponses.delete(id)
    }
    while (this._blockedResponses.size > 16) {
      const oldest = this._blockedResponses.keys().next().value
      this._blockedResponses.delete(oldest)
    }
  }

  _isBlockedResponse(responseId) {
    const key = String(responseId || '')
    if (!key) return false
    const until = this._blockedResponses.get(key)
    if (!until) return false
    if (until <= performance.now()) {
      this._blockedResponses.delete(key)
      return false
    }
    return true
  }

  _canRouteMic() {
    if (!this.micEnabled) return false
    if (this.fullDuplex) return true
    if (this._assistantActive) return false
    if (this.player?.isActive()) return false
    return performance.now() >= this._micGateUntil
  }

  getLevels() {
    const now = performance.now()
    // 16ms 内复用上一次结果：多个组件同一帧读电平，或降频采样时避免重复 getFloatTimeDomainData。
    if (this._levelsCache && now - this._levelsCacheAt < 16) {
      return this._levelsCache
    }
    const input = this._canRouteMic()
      ? analyserLevel(this.inputAnalyser, this.inputLevels)
      : 0
    const result = { input, output: this.player?.level() || 0 }
    this._levelsCache = result
    this._levelsCacheAt = now
    return result
  }

  close() {
    this.explicitClose = true
    this.closed = true
    this.stopMic({ clear: false })
    this.player?.close()
    this.player = null
    try {
      this.ws?.close(1000, 'client closed')
    } catch {
      /* already closed */
    }
    this.ws = null
    if (this.context) {
      this.context.close().catch(() => {})
      this.context = null
    }
    this._readyReject?.(new Error('语音连接已关闭'))
  }

  _sendInputSamples(channel) {
    if (!this._canRouteMic() || !this.ready || this.ws?.readyState !== WebSocket.OPEN) return
    const pcm = downsampleToPcm16(
      channel,
      this.context.sampleRate,
      this.inputSampleRate,
    )
    const audio = bytesToBase64(new Uint8Array(pcm.buffer))
    if (audio) this.ws.send(JSON.stringify({ type: 'audio', audio }))
  }

  _sendInputAudio(event) {
    this._sendInputSamples(event.inputBuffer.getChannelData(0))
  }

  _handleMessage(raw) {
    let message
    try {
      message = JSON.parse(raw)
    } catch {
      return
    }
    switch (message.type) {
      case 'ready':
        this.ready = true
        this._readyResolve?.(message)
        this.onReady?.(message)
        break
      case 'state': {
        const state = String(message.state || '')
        const responseId = String(message.response_id || '')
        if (state === 'speaking') {
          if (responseId) {
            this._activeResponseId = responseId
            this._blockedResponses.delete(responseId)
          }
          this._assistantActive = true
          this._deferredListening = false
          this._interruptBlockedUntil = 0
          // 只有「新回答开始」才恢复接收音频；任何音频包都不能自己把开关打开。
          this.player?.setAccepting(true)
          this._micGateUntil = performance.now() + PLAYBACK_GUARD_MS
          this.onState?.(state)
          break
        }
        this._assistantActive = false
        if (state === 'listening' && this.player?.isActive()) {
          this._deferredListening = true
          break
        }
        if (state !== 'listening') this._deferredListening = false
        this.onState?.(state)
        break
      }
      case 'caption':
        this.onCaption?.({
          role: message.role,
          text: message.text,
          final: Boolean(message.final),
          item_id: message.item_id,
        })
        break
      case 'audio': {
        const delta = String(message.delta || '')
        if (!delta || !this.player?.accepting) break
        const responseId = String(message.response_id || '')
        if (responseId && this._isBlockedResponse(responseId)) break
        if (responseId && this._activeResponseId && responseId !== this._activeResponseId) break
        // 没带 response_id 的旧协议：只靠一个很短的盲区挡尾包，不做长门控。
        if (!responseId && performance.now() < this._interruptBlockedUntil) break
        this._micGateUntil = performance.now() + PLAYBACK_GUARD_MS
        this.player.appendBase64(delta)
        break
      }
      case 'audio_clear': {
        const wasAssistantActive = this._assistantActive
        const responseId = String(message.response_id || this._activeResponseId || '')
        this._blockResponse(responseId)
        this._deferredListening = false
        this._activeResponseId = ''
        this.player?.setAccepting(false)
        this.player?.interrupt()
        this._assistantActive = false
        this._interruptBlockedUntil = performance.now() + AUDIO_DROP_AFTER_CLEAR_MS
        // 播放中的 audio_clear 多半是 server_vad 回声；保持短门控避免循环。
        // 用户主动打断后响应已经停止，此时不要再次压住用户麦克风。
        this._micGateUntil = wasAssistantActive
          ? performance.now() + PLAYBACK_GUARD_MS
          : 0
        break
      }
      case 'audio_done':
        // 一段回答的音频已经发完：关闭接收，等下一段 speaking 再打开。
        this.player?.setAccepting(false)
        this._micGateUntil = performance.now() + PLAYBACK_GUARD_MS
        break
      case 'form_state':
        this.onFormState?.(message)
        break
      case 'reasoning':
        this.onReasoning?.(message)
        break
      case 'metrics':
        this.onMetrics?.(message)
        break
      case 'delegation':
        this.onDelegation?.(message)
        break
      case 'navigate':
        this.onNavigate?.(message)
        break
      case 'page_state':
        this.onPageState?.(message)
        break
      case 'set_theme':
        this.onSetTheme?.(message)
        break
      case 'end_conversation':
        this.onEndConversation?.(message)
        break
      case 'error':
        this.onError?.(message.message || 'StepFun 语音服务返回错误')
        break
      default:
        break
    }
  }

  _handleClose(event) {
    const wasExplicit = this.explicitClose
    this.ready = false
    this.micEnabled = false
    this._readyReject?.(new Error(event.reason || '语音连接已断开'))
    if (!wasExplicit) {
      this.onClose?.({ code: event.code, reason: event.reason || '' })
    }
    this._dispose()
  }

  _dispose() {
    this.stopMic({ clear: false })
    this.player?.close()
    this.player = null
    if (this.context) {
      this.context.close().catch(() => {})
      this.context = null
    }
    this.ws = null
  }
}
