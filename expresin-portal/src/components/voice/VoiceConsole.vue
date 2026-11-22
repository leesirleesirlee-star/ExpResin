<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import VoiceOrb from './VoiceOrb.vue'
import { useI18n } from '../../composables/useI18n.js'

const { t } = useI18n()

const props = defineProps({
  state: { type: String, default: 'idle' },
  messages: { type: Array, default: () => [] },
  interimUser: { type: String, default: '' },
  interimAssistant: { type: String, default: '' },
  fields: { type: Array, default: () => [] },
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
})

const emit = defineEmits([
  'start',
  'end',
  'toggle-mic',
  'toggle-preview',
  'send-text',
  'update:voice',
  'update:speed',
])

const orbRef = ref(null)
const transcriptRef = ref(null)
const expanded = ref(false)
const captionsEnabled = ref(true)
const keyboardOpen = ref(false)
const settingsOpen = ref(false)
const draftText = ref('')
const elapsedSeconds = ref(0)
let elapsedTimer = null

const prompts = [
  '新建一个标定曲线实验',
  '记录今天的实验参数',
  '帮我检查还缺哪些信息',
]

const stateMeta = {
  idle: { label: '待命', title: '说句话，开始记录实验', description: '点击语音球或下方按钮，Jarvis 会陪你完成实验草稿。' },
  listening: { label: '聆听中', title: '我在听，请继续说', description: '说完稍作停顿即可，临时转写会在确认后转为正文。' },
  thinking: { label: '思考中', title: '正在整理实验信息', description: '对话保持在线，字段抽取和查询结果会以卡片返回。' },
  speaking: { label: '播报中', title: 'Jarvis 正在回答', description: '点击麦克风可随时打断，并直接补充新的信息。' },
  muted: { label: '已静音', title: '麦克风已暂停', description: '会话仍然在线。恢复麦克风，或切换键盘继续输入。' },
  error: { label: '连接中断', title: '语音连接需要恢复', description: '可以重试语音连接，也可以先用键盘继续当前实验。' },
}

const meta = computed(() => {
  const item = stateMeta[props.state] || stateMeta.idle
  return {
    label: t(item.label),
    title: t(item.title),
    description: t(item.description),
  }
})
const interrupting = computed(() => props.connected && (props.state === 'speaking' || props.audioActive))
const elapsedLabel = computed(() => {
  const minutes = Math.floor(elapsedSeconds.value / 60)
  const seconds = elapsedSeconds.value % 60
  return `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`
})
const latestCaption = computed(() => {
  if (props.interimAssistant) return props.interimAssistant
  if (props.interimUser) return props.interimUser
  for (let index = props.messages.length - 1; index >= 0; index -= 1) {
    if (props.messages[index]?.text) return props.messages[index].text
  }
  return meta.value.description
})
const activeDelegations = computed(() => props.delegations.slice(0, 3))

function openSurface() {
  expanded.value = true
}

function closeSurface() {
  expanded.value = false
  settingsOpen.value = false
}

function startConversation() {
  openSurface()
  emit('start')
}

function endConversation() {
  emit('end')
  keyboardOpen.value = false
  settingsOpen.value = false
}

function usePrompt(text) {
  openSurface()
  keyboardOpen.value = false
  emit('send-text', text)
}

function submitText() {
  const clean = draftText.value.trim()
  if (!clean || props.textSending) return
  emit('send-text', clean)
  draftText.value = ''
}

function toggleKeyboard() {
  keyboardOpen.value = !keyboardOpen.value
  if (keyboardOpen.value) {
    captionsEnabled.value = true
    nextTick(() => document.getElementById('voice-text-input')?.focus())
  }
}

function toggleCaptions() {
  captionsEnabled.value = !captionsEnabled.value
  if (!captionsEnabled.value) keyboardOpen.value = false
}

async function scrollTranscript() {
  await nextTick()
  if (transcriptRef.value) transcriptRef.value.scrollTop = transcriptRef.value.scrollHeight
}

watch(() => [props.messages.length, props.interimUser, props.interimAssistant], scrollTranscript)
watch(
  () => props.connected,
  (online) => {
    if (online) {
      expanded.value = true
      elapsedSeconds.value = 0
      if (elapsedTimer) clearInterval(elapsedTimer)
      elapsedTimer = setInterval(() => { elapsedSeconds.value += 1 }, 1000)
    } else if (elapsedTimer) {
      clearInterval(elapsedTimer)
      elapsedTimer = null
    }
  },
)

function setLevels(input, output) {
  orbRef.value?.setLevels(input, output)
}

defineExpose({ setLevels, open: openSurface, close: closeSurface })

onBeforeUnmount(() => {
  if (elapsedTimer) clearInterval(elapsedTimer)
})
</script>

<template>
  <section
    class="voice-console"
    :class="[`is-${state}`, { 'is-expanded': expanded, 'is-caption-only': !captionsEnabled }]"
    :aria-label="t('Jarvis 语音助手，{state}', { state: meta.label })"
  >
    <div v-if="!expanded" class="hero-view">
      <div class="hero-kicker">
        <span class="live-dot" :class="{ 'is-online': connected }"></span>
        JARVIS · {{ t('实验语音助手') }}
      </div>

      <button class="hero-orb" type="button" :aria-label="t('展开语音控制台，当前{state}', { state: meta.label })" @click="openSurface">
        <span class="orb-ripple orb-ripple--one" aria-hidden="true"></span>
        <span class="orb-ripple orb-ripple--two" aria-hidden="true"></span>
        <VoiceOrb ref="orbRef" :state="state" :reduced-motion="reducedMotion" />
        <span v-if="state === 'muted'" class="orb-state-badge" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M4 4l16 16M9 5a3 3 0 0 1 6 0v5M5 10a7 7 0 0 0 11 5.7M12 17v4M9 21h6" /></svg>
        </span>
      </button>

      <div class="hero-copy" aria-live="polite">
        <span class="state-label">{{ meta.label }}</span>
        <h2>{{ meta.title }}</h2>
        <p>{{ errorText || meta.description }}</p>
      </div>

      <div class="prompt-chips" :aria-label="t('语音指令示例')">
        <button v-for="prompt in prompts" :key="prompt" type="button" @click="usePrompt(prompt)">
          {{ t(prompt) }}
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M5 12h14m-5-5 5 5-5 5" /></svg>
        </button>
      </div>

      <div class="hero-actions">
        <button class="start-button" type="button" :disabled="starting" @click="startConversation">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M12 3v9m0 0a3 3 0 0 0 3-3V6a3 3 0 1 0-6 0v3a3 3 0 0 0 3 3Z" /><path d="M5 10a7 7 0 0 0 14 0M12 17v4M9 21h6" /></svg>
          {{ starting ? t('正在连接…') : connected ? t('回到语音会话') : t('开始语音') }}
        </button>
        <button class="preview-button" type="button" :disabled="connected" @click="emit('toggle-preview')">
          {{ previewing ? t('停止状态预览') : t('预览六种状态') }}
        </button>
      </div>
      <span class="hero-footnote">{{ t('语音与文字可随时混用 · 最终归档始终由你确认') }}</span>
    </div>

    <div v-else class="console-view">
      <header class="console-head">
        <div class="console-identity">
          <span class="live-badge" :class="`live-badge--${state}`">
            <i></i>{{ connected ? 'LIVE' : previewing ? 'PREVIEW' : 'VOICE' }}
          </span>
          <div>
            <h2>{{ t('实验助手') }}</h2>
            <p>{{ meta.label }}<span v-if="connected"> · {{ elapsedLabel }}</span></p>
          </div>
        </div>
        <div class="head-actions">
          <label class="voice-select" :title="t('选择播报音色')">
            <span class="sr-only">{{ t('播报音色') }}</span>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M4 10v4h4l5 4V6L8 10H4Zm12-1a5 5 0 0 1 0 6m2-9a9 9 0 0 1 0 12" /></svg>
            <select :value="voice" :disabled="starting || voiceRestarting" @change="emit('update:voice', $event.target.value)">
              <option v-for="item in voices" :key="item.id" :value="item.id">{{ item.label }}</option>
            </select>
          </label>
          <button class="head-button" type="button" :aria-expanded="settingsOpen" :aria-label="t('声音设置')" @click="settingsOpen = !settingsOpen">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M4 7h10m4 0h2M4 17h2m4 0h10M14 4v6M6 14v6" /></svg>
          </button>
          <button class="head-button" type="button" :aria-label="t('收起语音控制台')" @click="closeSurface">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="m7 10 5 5 5-5" /></svg>
          </button>
        </div>
      </header>

      <div v-if="settingsOpen" class="settings-row">
        <label for="voice-speed">{{ t('播报速度') }} <b>{{ speedLabel }}</b></label>
        <input id="voice-speed" type="range" min="0.9" max="1.5" step="0.05" :value="speed" :disabled="starting" @input="emit('update:speed', $event.target.value)" />
        <span>{{ t('切换音色会重新连接，当前转写保留在本页。') }}</span>
      </div>

      <div v-if="errorText" class="error-card" role="alert">
        <span class="error-icon">!</span>
        <div><b>{{ t('语音连接已中断') }}</b><p>{{ errorText }}</p></div>
        <button type="button" :disabled="starting" @click="startConversation">{{ t('重试') }}</button>
        <button type="button" @click="toggleKeyboard">{{ t('转文字') }}</button>
      </div>

      <div v-if="captionsEnabled" ref="transcriptRef" class="transcript-stream" aria-live="polite">
        <div v-if="!messages.length && !interimUser && !interimAssistant" class="transcript-empty">
          <div class="mini-orb" :class="`mini-orb--${state}`" aria-hidden="true"><i></i><i></i><i></i></div>
          <h3>{{ meta.title }}</h3>
          <p>{{ meta.description }}</p>
        </div>

        <template v-for="message in messages" :key="message.id">
          <article class="message" :class="`message--${message.role}`">
            <span class="message-role">{{ message.role === 'user' ? t('你') : 'Jarvis' }}</span>
            <div class="message-bubble"><p>{{ message.text }}</p><time>{{ message.time }}</time></div>
          </article>
        </template>

        <article v-if="interimUser" class="message message--user message--interim">
          <span class="message-role">{{ t('你') }}</span>
          <div class="message-bubble"><p>{{ interimUser }}</p><span>{{ t('正在转写…') }}</span></div>
        </article>
        <article v-if="interimAssistant" class="message message--assistant message--interim">
          <span class="message-role">Jarvis</span>
          <div class="message-bubble"><p>{{ interimAssistant }}</p><span>{{ t('正在回答…') }}</span></div>
        </article>

        <section v-if="fields.length" class="extraction-card">
          <div class="extraction-head">
            <span><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M9 3h6M10 3v6l-5 9a2 2 0 0 0 2 3h10a2 2 0 0 0 2-3l-5-9V3M8 15h8" /></svg>{{ t('已识别 {count} 个实验字段', { count: fields.length }) }}</span>
            <b>{{ t('草稿已同步') }}</b>
          </div>
          <div class="extraction-fields">
            <div v-for="item in fields.slice(0, 3)" :key="item.field_path">
              <span>{{ item.label || item.field_path }}</span>
              <strong>{{ item.value }}<small v-if="item.unit"> {{ item.unit }}</small></strong>
              <i :aria-label="t('已同步')">✓</i>
            </div>
          </div>
          <p>{{ t('请在右侧逐项核对；只有完成人工确认后才会创建正式实验档案。') }}</p>
        </section>

        <section v-if="activeDelegations.length" class="delegation-card">
          <div v-for="job in activeDelegations" :key="job.job_id || job.call_id" class="delegation-row">
            <span class="delegation-pulse" :class="`is-${job.status}`"></span>
            <div><b>{{ job.label }}</b><small>{{ job.status === 'running' ? t('后台处理中，语音对话不会中断') : job.summary || job.status }}</small></div>
            <time v-if="job.elapsed_ms">{{ (job.elapsed_ms / 1000).toFixed(1) }}s</time>
          </div>
        </section>
      </div>

      <div v-else class="caption-focus" aria-live="polite">
        <span>{{ meta.label }}</span>
        <p>{{ latestCaption }}</p>
        <small>{{ t('纯字幕模式 · 点击字幕按钮可恢复完整转写') }}</small>
      </div>

      <form v-if="keyboardOpen" class="keyboard-composer" @submit.prevent="submitText">
        <label class="sr-only" for="voice-text-input">{{ t('给 Jarvis 输入文字') }}</label>
        <input id="voice-text-input" v-model="draftText" type="text" :placeholder="t('补充实验信息，按 Enter 发送…')" :disabled="textSending" />
        <button type="submit" :disabled="!draftText.trim() || textSending" :aria-label="t('发送文字')">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="m4 4 17 8-17 8 3-8-3-8Zm3 8h14" /></svg>
        </button>
      </form>

      <footer class="control-dock">
        <div class="dock-primary">
          <button
            class="dock-button dock-button--mic"
            :class="{ 'is-muted': connected && !micEnabled && !interrupting }"
            type="button"
            :disabled="starting"
            :aria-label="!connected ? t('开始语音会话') : interrupting ? t('打断回答并开始说话') : micEnabled ? t('静音麦克风') : t('恢复麦克风')"
            @click="connected ? emit('toggle-mic') : startConversation()"
          >
            <svg v-if="!connected || micEnabled || interrupting" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M12 3v9m0 0a3 3 0 0 0 3-3V6a3 3 0 1 0-6 0v3a3 3 0 0 0 3 3Z" /><path d="M5 10a7 7 0 0 0 14 0M12 17v4M9 21h6" /></svg>
            <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M4 4l16 16M9 5a3 3 0 0 1 6 0v5M5 10a7 7 0 0 0 11 5.7M12 17v4M9 21h6" /></svg>
            <span>{{ starting ? t('连接中') : !connected ? t('开始') : interrupting ? t('打断') : micEnabled ? t('静音') : t('恢复') }}</span>
          </button>
          <button class="dock-button" :class="{ 'is-active': !captionsEnabled }" type="button" :aria-pressed="!captionsEnabled" @click="toggleCaptions">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M4 5h16v14H4zM7 14h4m2 0h4M7 10h10" /></svg>
            <span>{{ t('字幕') }}</span>
          </button>
          <button class="dock-button" :class="{ 'is-active': keyboardOpen }" type="button" :aria-pressed="keyboardOpen" @click="toggleKeyboard">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M3 6h18v12H3zM7 10h.01M11 10h.01M15 10h.01M7 14h10" /></svg>
            <span>{{ t('键盘') }}</span>
          </button>
          <button class="dock-button dock-button--end" type="button" :disabled="!connected" @click="endConversation">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18" /></svg>
            <span>{{ t('结束') }}</span>
          </button>
        </div>
        <p>{{ interrupting ? t('点击打断即可接着说') : connected ? t('语音与键盘共享同一上下文') : t('也可以点击示例，先用文字建立草稿') }}</p>
      </footer>
    </div>
  </section>
</template>

<style scoped>
.voice-console {
  --console-ink: #29251f;
  --console-muted: #797268;
  --console-line: rgba(82, 67, 50, 0.12);
  --console-paper: #fbfaf6;
  --console-accent: #cf7545;
  position: relative;
  min-width: 0;
  min-height: 620px;
  overflow: hidden;
  border: 1px solid var(--console-line);
  border-radius: 20px;
  background: var(--console-paper);
  color: var(--console-ink);
  box-shadow: 0 1px 2px rgba(60, 45, 30, 0.03), 0 16px 48px rgba(60, 45, 30, 0.07);
}
.hero-view { display: flex; flex-direction: column; align-items: center; min-height: 620px; padding: 28px 32px 24px; text-align: center; }
.hero-kicker { display: inline-flex; align-items: center; gap: 8px; color: var(--console-muted); font-family: var(--font-mono); font-size: 10px; letter-spacing: 0.12em; }
.live-dot { width: 6px; height: 6px; border-radius: 50%; background: #a8a197; }
.live-dot.is-online { background: var(--console-accent); box-shadow: 0 0 0 4px rgba(207,117,69,.12); }
.hero-orb { position: relative; display: grid; place-items: center; width: 254px; height: 254px; flex: none; margin: 8px 0 -6px; padding: 0; border: 0; border-radius: 50%; background: transparent; cursor: pointer; }
.hero-orb :deep(.orb) { width: 254px; transition: filter 250ms ease, transform 250ms var(--ease-decelerate); }
.hero-orb:hover :deep(.orb) { transform: scale(1.025); }
.hero-orb:active :deep(.orb) { transform: scale(.98); }
.orb-ripple { position: absolute; inset: 28px; z-index: -1; border: 1px solid rgba(207,117,69,.16); border-radius: 50%; opacity: 0; pointer-events: none; }
.is-listening .orb-ripple { animation: listening-ripple 2.8s ease-out infinite; }
.is-listening .orb-ripple--two { animation-delay: 1.4s; }
.orb-state-badge { position: absolute; right: 28px; bottom: 36px; display: grid; place-items: center; width: 38px; height: 38px; border: 3px solid var(--console-paper); border-radius: 50%; background: #77716a; color: white; }
.orb-state-badge svg { width: 18px; height: 18px; }
.is-muted .hero-orb :deep(.orb), .is-error .hero-orb :deep(.orb) { filter: grayscale(.9) saturate(.2); opacity: .72; }
.hero-copy { max-width: 510px; }
.state-label { display: inline-flex; padding: 4px 9px; border-radius: 999px; background: #f0ece4; color: #756b5e; font-size: 10px; font-weight: 600; letter-spacing: .08em; }
.is-listening .state-label { background: #f8e8dc; color: #a54f29; }
.is-thinking .state-label { background: #f6ecd7; color: #946c28; }
.is-speaking .state-label { background: #f8e4d7; color: #a54f29; }
.is-muted .state-label, .is-error .state-label { background: #eceae6; color: #6f6b65; }
.hero-copy h2 { margin: 12px 0 8px; font-family: var(--font-display); font-size: clamp(25px, 2.4vw, 34px); font-weight: 500; letter-spacing: -.02em; text-wrap: balance; }
.hero-copy p { margin: 0; color: var(--console-muted); font-size: 13px; line-height: 1.7; text-wrap: pretty; }
.prompt-chips { display: flex; flex-wrap: wrap; justify-content: center; gap: 8px; margin-top: 22px; }
.prompt-chips button { display: inline-flex; align-items: center; gap: 7px; min-height: 36px; padding: 0 13px; border: 1px solid var(--console-line); border-radius: 999px; background: #f6f3ed; color: #625c53; font-size: 11px; cursor: pointer; transition: border-color 150ms ease, background 150ms ease, transform 120ms ease; }
.prompt-chips button:hover { border-color: rgba(207,117,69,.35); background: #faf0e7; color: #944c2a; }
.prompt-chips button:active { transform: scale(.98); }
.prompt-chips svg { width: 13px; height: 13px; }
.hero-actions { display: flex; align-items: center; gap: 10px; margin-top: 24px; }
.start-button, .preview-button { display: inline-flex; align-items: center; justify-content: center; gap: 8px; min-height: 42px; padding: 0 18px; border-radius: 10px; font-size: 12px; font-weight: 600; cursor: pointer; }
.start-button { border: 1px solid #bd663b; background: #c97447; color: #fffaf5; box-shadow: 0 4px 12px rgba(176,91,48,.16); }
.start-button:hover { background: #b9683f; }
.start-button svg { width: 16px; height: 16px; }
.preview-button { border: 1px solid var(--console-line); background: transparent; color: var(--console-muted); }
.preview-button:hover:not(:disabled) { background: #f4f0e9; color: var(--console-ink); }
.start-button:disabled, .preview-button:disabled { opacity: .45; cursor: not-allowed; }
.hero-footnote { margin-top: auto; padding-top: 20px; color: #9a9389; font-size: 10px; }
.console-view { display: grid; grid-template-rows: auto auto auto minmax(0,1fr) auto auto; min-height: 620px; height: 100%; }
.console-head { display: flex; align-items: center; justify-content: space-between; gap: 16px; min-height: 72px; padding: 14px 18px; border-bottom: 1px solid var(--console-line); }
.console-identity { display: flex; align-items: center; gap: 12px; min-width: 0; }
.live-badge { display: inline-flex; align-items: center; gap: 6px; padding: 5px 7px; border: 1px solid rgba(207,117,69,.18); border-radius: 6px; background: #f9ede4; color: #a85831; font-family: var(--font-mono); font-size: 8px; letter-spacing: .08em; }
.live-badge i { width: 5px; height: 5px; border-radius: 50%; background: currentColor; }
.live-badge--listening i, .live-badge--speaking i { animation: status-breathe 1.8s ease-in-out infinite; }
.live-badge--muted, .live-badge--error { border-color: var(--console-line); background: #efedE8; color: #77716a; }
.console-identity h2 { margin: 0; font-size: 14px; font-weight: 650; }
.console-identity p { margin: 3px 0 0; color: var(--console-muted); font-size: 10px; font-variant-numeric: tabular-nums; }
.head-actions { display: flex; align-items: center; gap: 6px; }
.voice-select { display: flex; align-items: center; gap: 4px; height: 34px; padding: 0 5px 0 9px; border: 1px solid var(--console-line); border-radius: 8px; background: #f7f4ee; color: var(--console-muted); }
.voice-select svg { width: 14px; height: 14px; flex: none; }
.voice-select select { max-width: 94px; border: 0; outline: 0; background: transparent; color: var(--console-ink); font-size: 10px; cursor: pointer; }
.head-button { display: grid; place-items: center; width: 34px; height: 34px; padding: 0; border: 1px solid transparent; border-radius: 8px; background: transparent; color: var(--console-muted); cursor: pointer; }
.head-button:hover { border-color: var(--console-line); background: #f5f2ec; color: var(--console-ink); }
.head-button svg { width: 17px; height: 17px; }
.settings-row { display: grid; grid-template-columns: auto minmax(100px,180px) 1fr; align-items: center; gap: 14px; padding: 10px 18px; border-bottom: 1px solid var(--console-line); background: #f6f2eb; }
.settings-row label { color: var(--console-muted); font-size: 10px; white-space: nowrap; }
.settings-row label b { color: var(--console-accent); font-weight: 600; }
.settings-row input { width: 100%; accent-color: var(--console-accent); }
.settings-row > span { color: #938b81; font-size: 9px; text-align: right; }
.error-card { display: grid; grid-template-columns: auto minmax(0,1fr) auto auto; align-items: center; gap: 10px; margin: 12px 18px 0; padding: 10px 12px; border: 1px solid rgba(176,86,56,.18); border-radius: 10px; background: #fbefE9; }
.error-icon { display: grid; place-items: center; width: 22px; height: 22px; border-radius: 50%; background: #b76342; color: white; font-size: 12px; font-weight: 700; }
.error-card b { font-size: 11px; }
.error-card p { margin: 2px 0 0; color: #8c6555; font-size: 10px; line-height: 1.45; }
.error-card button { padding: 5px 8px; border: 1px solid rgba(176,86,56,.2); border-radius: 6px; background: transparent; color: #965337; font-size: 10px; cursor: pointer; }
.transcript-stream { min-height: 0; overflow-y: auto; padding: 20px 22px 12px; scroll-behavior: smooth; }
.transcript-empty { display: flex; flex-direction: column; align-items: center; justify-content: center; min-height: 270px; text-align: center; }
.mini-orb { display: flex; align-items: center; justify-content: center; gap: 4px; width: 62px; height: 62px; margin-bottom: 16px; border-radius: 50%; background: #f1e6dc; }
.mini-orb i { width: 3px; height: 12px; border-radius: 3px; background: #c7774d; animation: mini-wave 1.4s ease-in-out infinite; }
.mini-orb i:nth-child(2) { height: 22px; animation-delay: .18s; }
.mini-orb i:nth-child(3) { animation-delay: .36s; }
.mini-orb--muted i, .mini-orb--error i { animation: none; background: #918b83; }
.transcript-empty h3 { margin: 0; font-family: var(--font-display); font-size: 22px; font-weight: 500; }
.transcript-empty p { max-width: 360px; margin: 8px 0 0; color: var(--console-muted); font-size: 12px; line-height: 1.65; }
.message { display: flex; align-items: flex-start; gap: 10px; margin-bottom: 17px; }
.message--user { flex-direction: row-reverse; }
.message-role { flex: none; padding-top: 9px; color: #958c80; font-size: 9px; }
.message-bubble { max-width: min(78%, 540px); }
.message-bubble p { margin: 0; padding: 10px 13px; border-radius: 5px 14px 14px 14px; background: #f0ede7; color: #39342e; font-size: 13px; line-height: 1.65; text-wrap: pretty; white-space: pre-wrap; }
.message--user .message-bubble p { border-radius: 14px 5px 14px 14px; background: #f6e7db; color: #583a28; }
.message-bubble time, .message-bubble > span { display: block; margin-top: 4px; color: #a39b90; font-size: 8px; }
.message--user .message-bubble time, .message--user .message-bubble > span { text-align: right; }
.message--interim .message-bubble p { color: #918a81; font-style: italic; }
.extraction-card { margin: 6px 0 18px 34px; padding: 13px; border: 1px solid rgba(207,117,69,.18); border-radius: 12px; background: #fbf3eb; }
.extraction-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 10px; }
.extraction-head > span { display: inline-flex; align-items: center; gap: 7px; color: #75462e; font-size: 11px; font-weight: 600; }
.extraction-head svg { width: 15px; height: 15px; }
.extraction-head > b { color: #9b6a4c; font-size: 9px; font-weight: 500; }
.extraction-fields { display: grid; gap: 5px; }
.extraction-fields > div { display: grid; grid-template-columns: minmax(80px,.8fr) minmax(0,1.2fr) auto; align-items: center; gap: 10px; padding: 7px 9px; border-radius: 7px; background: rgba(255,255,255,.58); font-size: 11px; }
.extraction-fields span { color: var(--console-muted); }
.extraction-fields strong { overflow: hidden; font-weight: 550; text-overflow: ellipsis; white-space: nowrap; }
.extraction-fields small { font-size: 9px; font-weight: 400; }
.extraction-fields i { color: #778668; font-style: normal; }
.extraction-card > p { margin: 9px 1px 0; color: #9a7d68; font-size: 9px; line-height: 1.55; }
.delegation-card { margin: 0 0 16px 34px; padding: 6px 12px; border-left: 2px solid #dec5af; }
.delegation-row { display: flex; align-items: center; gap: 9px; padding: 7px 0; }
.delegation-pulse { width: 6px; height: 6px; flex: none; border-radius: 50%; background: #c67b4f; box-shadow: 0 0 0 4px rgba(198,123,79,.1); animation: status-breathe 1.6s ease-in-out infinite; }
.delegation-row > div { display: flex; flex: 1; flex-direction: column; min-width: 0; }
.delegation-row b { font-size: 10px; font-weight: 600; }
.delegation-row small, .delegation-row time { color: var(--console-muted); font-size: 9px; }
.caption-focus { display: flex; flex: 1; flex-direction: column; align-items: center; justify-content: center; min-height: 330px; padding: 36px; text-align: center; }
.caption-focus > span { color: var(--console-accent); font-size: 10px; font-weight: 600; letter-spacing: .08em; }
.caption-focus p { max-width: 580px; margin: 18px 0; font-family: var(--font-display); font-size: clamp(22px,2.5vw,30px); line-height: 1.45; text-wrap: balance; }
.caption-focus small { color: #9b948a; font-size: 10px; }
.keyboard-composer { display: flex; align-items: center; gap: 8px; margin: 0 18px 10px; padding: 5px 5px 5px 13px; border: 1px solid rgba(207,117,69,.28); border-radius: 11px; background: #fffdfa; box-shadow: 0 0 0 3px rgba(207,117,69,.06); }
.keyboard-composer input { flex: 1; min-width: 0; height: 32px; border: 0; outline: 0; background: transparent; font-size: 12px; }
.keyboard-composer input::placeholder { color: #aaa297; }
.keyboard-composer button { display: grid; place-items: center; width: 32px; height: 32px; padding: 0; border: 0; border-radius: 8px; background: var(--console-accent); color: white; cursor: pointer; }
.keyboard-composer button:disabled { background: #ddd6cc; cursor: not-allowed; }
.keyboard-composer svg { width: 15px; height: 15px; }
.control-dock { padding: 12px 18px 13px; border-top: 1px solid var(--console-line); background: #f7f4ee; }
.dock-primary { display: flex; align-items: flex-start; justify-content: center; gap: 22px; }
.dock-button { display: flex; flex-direction: column; align-items: center; gap: 5px; min-width: 44px; min-height: 48px; padding: 0; border: 0; background: transparent; color: #6e675e; font-size: 9px; cursor: pointer; }
.dock-button svg { width: 38px; height: 38px; padding: 10px; border: 1px solid var(--console-line); border-radius: 50%; background: #fffdfa; transition: transform 120ms ease, background 150ms ease, color 150ms ease; }
.dock-button:hover svg { background: #eee9e1; }
.dock-button:active svg { transform: scale(.96); }
.dock-button.is-active svg { border-color: rgba(207,117,69,.3); background: #f8e8dc; color: #a85831; }
.dock-button--mic svg { width: 44px; height: 44px; margin-top: -3px; padding: 12px; border-color: #bd663b; background: #c97447; color: white; box-shadow: 0 4px 12px rgba(176,91,48,.18); }
.dock-button--mic:hover svg { background: #b9683f; }
.dock-button--mic.is-muted svg { border-color: #8e8880; background: #8e8880; box-shadow: none; }
.dock-button--end svg { color: #aa5d4a; }
.dock-button--end:hover svg { background: #f7e7e1; }
.dock-button:disabled { opacity: .35; cursor: not-allowed; }
.control-dock > p { margin: 8px 0 0; color: #9a9288; font-size: 9px; text-align: center; }
.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0,0,0,0); white-space: nowrap; border: 0; }
@keyframes listening-ripple { 0% { opacity: .45; transform: scale(.78); } 100% { opacity: 0; transform: scale(1.25); } }
@keyframes status-breathe { 0%,100% { opacity: .45; } 50% { opacity: 1; } }
@keyframes mini-wave { 0%,100% { transform: scaleY(.65); } 50% { transform: scaleY(1.1); } }
@media (max-width: 620px) {
  .voice-console, .hero-view, .console-view { min-height: 580px; }
  .hero-view { padding: 22px 16px 18px; }
  .hero-orb, .hero-orb :deep(.orb) { width: 220px; height: 220px; }
  .prompt-chips { flex-direction: column; width: 100%; }
  .prompt-chips button { justify-content: center; }
  .hero-actions { flex-direction: column; width: 100%; }
  .start-button, .preview-button { width: 100%; }
  .voice-select { display: none; }
  .console-head { padding: 12px; }
  .transcript-stream { padding: 16px 13px 10px; }
  .message-bubble { max-width: 86%; }
  .extraction-card, .delegation-card { margin-left: 0; }
  .settings-row { grid-template-columns: 1fr; gap: 6px; }
  .settings-row > span { text-align: left; }
  .error-card { grid-template-columns: auto 1fr; }
  .dock-primary { gap: 14px; }
  .control-dock { padding-inline: 12px; }
}
@media (prefers-reduced-motion: reduce) {
  .orb-ripple, .live-badge i, .mini-orb i, .delegation-pulse { animation: none; }
  .transcript-stream { scroll-behavior: auto; }
}
</style>
