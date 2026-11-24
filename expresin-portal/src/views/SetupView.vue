<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import WorkbenchLayout from '../layouts/WorkbenchLayout.vue'
import ChatPanel from '../components/ChatPanel.vue'
import TemplateForm from '../components/TemplateForm.vue'
import MetadataInspector from '../components/MetadataInspector.vue'
import PanelHead from '../components/PanelHead.vue'
import { useToast } from '../composables/useToast.js'
import { useI18n } from '../composables/useI18n.js'
import { useVoicePage } from '../composables/useVoicePage.js'
import { onVoiceEvent, voicePagePayload } from '../data/voicePages.js'
import { sendPage, transcript, voiceRuntime } from '../data/voiceRuntime.js'
import {
  appendMessage,
  applyFormState,
  confirmSession,
  deferField,
  deferredFields,
  flushDrafts,
  initSession,
  missingFields,
  preSheets,
  resumeSession,
  sendMessage,
  session,
  setField,
  startNewSession,
} from '../data/session.js'

const route = useRoute()
const router = useRouter()
const { show } = useToast()
const { t } = useI18n()

const streaming = ref(false)
const archiving = ref(false)

/* 页面意识：新建实验页是本轮语音改造的主战场。
   语音桥据此声明“左侧表单”并开放写入工具，同时复用本页的实验会话。 */
useVoicePage({
  id: 'setup',
  label: '新建实验',
  path: '/setup',
  hasForm: true,
  formPosition: '左侧',
  canRecord: true,
  chatSync: true,
  sessionId: () => session.sessionId,
  onTypedText: (text) => onSend(text),
})

/* 语音写字段后把快照并进同一份 drafts；语音字幕也进入中栏对话，形成完整记录。 */
/* 模型可能连发两次 open_page，这里防抖，避免把刚建好的草稿又清一次。 */
let lastFreshAt = 0
const stopVoiceEvents = onVoiceEvent(async (type, payload) => {
  if (type === 'form_state') {
    applyFormState(payload)
    return
  }
  if (type === 'navigate' && payload?.page === 'setup') {
    /* 已经站在新建实验页还说「去新建页面」：说明想开一份新草稿，
       否则路由不变、用户会以为没反应。开完后让语音桥跟着切写入目标。 */
    const now = Date.now()
    if (now - lastFreshAt < 1500) return
    lastFreshAt = now
    await startNewSession()
    if (voiceRuntime.sessionId) sendPage(voicePagePayload(), session.sessionId)
    return
  }
  if (type === 'caption' && payload?.role && payload?.text) {
    appendMessage(payload.role, payload.text, { via: payload.via || 'voice' })
  }
})

const STEPS = [
  { id: 'pre', label: '录入' },
  { id: 'post', label: '识别' },
  { id: 'archive', label: '归档' },
]

/**
 * 从语音台带过来的会话：把跨页面语音记录补进中栏对话。
 * 只有「语音会话与本页实验会话是同一个」时才补，避免污染无关实验。
 */
function seedVoiceHistory() {
  if (!voiceRuntime.sessionId || voiceRuntime.sessionId !== session.sessionId) return
  const seen = new Set(
    session.messages.map((item) => `${item.role}:${String(item.content || '').trim()}`),
  )
  for (const item of transcript) {
    const text = String(item.text || '').trim()
    if (!text) continue
    const key = `${item.role}:${text}`
    if (seen.has(key)) continue
    seen.add(key)
    appendMessage(item.role, text, { via: item.via || 'voice' })
  }
}

onMounted(async () => {
  const resumeId = typeof route.query.session === 'string' ? route.query.session : ''
  if (resumeId) await resumeSession(resumeId)
  else await initSession()
  seedVoiceHistory()
})

onBeforeUnmount(() => {
  stopVoiceEvents()
  void flushDrafts()
})

const draftStatus = computed(() => {
  if (!session.online) return { label: t('本地草稿模式'), tone: 'warning' }
  if (session.draftSaving) return { label: t('正在保存草稿…'), tone: 'neutral' }
  if (session.draftSaveError) return { label: t('自动保存失败'), tone: 'error' }
  if (session.lastDraftSavedAt) return { label: t('草稿已自动保存'), tone: 'success' }
  return { label: t('已连接后端'), tone: 'success' }
})

async function onSend(text) {
  streaming.value = true
  try {
    /* 返回值给语音球的字幕用；中栏渲染逻辑不变。 */
    return await sendMessage(text)
  } finally {
    streaming.value = false
  }
}

const focusPath = ref("")

/**
 * 从右侧录入检查面板定位字段。
 * 先清空再赋值，保证连续点击同一字段也能重新触发滚动。
 */
async function onFocusField(path) {
  if (!path) return
  focusPath.value = ""
  await nextTick()
  focusPath.value = path
}

async function onConfirm() {
  if (missingFields.value.length) {
    show(t('还有 {n} 项必填信息未填写，请先补全或标记「稍后补」。', {
      n: missingFields.value.length,
    }), {
      tone: 'warning',
    })
    return
  }
  archiving.value = true
  try {
    const exp = await confirmSession()
    if (exp.local) {
      show(t('本地草稿模式：未写入后端归档，请先启动后端服务。'), { tone: 'warning' })
      return
    }
    show(t('实验已归档：{id}，接着上传这次实验的原始数据表格。', { id: exp.id }), { tone: 'success' })
    router.push({ name: 'recognize' })
  } catch (e) {
    const missing = e.payload?.detail?.missing || []
    if (e.status === 409) {
      show(t('还缺 {n} 项必填信息，无法归档', { n: missing.length }), { tone: 'warning' })
      return
    }
    show(t('归档失败：{message}', { message: e.message }), { tone: 'error' })
  } finally {
    archiving.value = false
  }
}
</script>

<template>
  <WorkbenchLayout
    title="新建实验"
    subtitle="录入初始信息，形成记录草稿"
    :steps="STEPS"
    active-step="pre"
  >
    <template #actions>
      <span
        class="badge"
        :class="`badge-${draftStatus.tone}`"
        :title="session.draftSaveError || t('字段变更会防抖批量保存；归档前自动刷新。')"
      >
        {{ draftStatus.label }}
      </span>
    </template>

    <template #chat>
      <ChatPanel
        :messages="session.messages"
        :streaming="streaming"
        placeholder="例：120 mg A600 树脂 + 50 mL 溶液做 SO4 吸附"
        hint="支持中文自然语言，也可以点右下角语音球直接说，两条路径都会填进左侧表单。Jarvis 只负责记录与校验，不做科学推理。"
        @send="onSend"
      />
    </template>

    <template #form>
      <PanelHead label="FormDraft">
        <template #actions>
          <span class="muted count">
            {{
              t('{sections} 个分区 · {fields} 个字段', {
                sections: preSheets.length,
                fields: preSheets.reduce((n, s) => n + s.fields.length, 0),
              })
            }}
          </span>
        </template>
      </PanelHead>
      <div class="pane-body">
        <TemplateForm
          :sheets="preSheets"
          :drafts="session.drafts"
          :focus-path="focusPath"
          @change="({ field_path, value }) => setField(field_path, value)"
          @defer="(field) => deferField(field.path)"
        />
      </div>
    </template>

    <template #inspector>
      <MetadataInspector
        :sheets="preSheets"
        :drafts="session.drafts"
        :missing="missingFields"
        :deferred="deferredFields"
        @focus="onFocusField"
        @defer="(path) => deferField(path)"
        @confirm="onConfirm"
      />
    </template>
  </WorkbenchLayout>
</template>

<style scoped>
.count {
  font: var(--text-xs);
}
.pane-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: var(--space-5) var(--space-5) var(--space-7);
  /* 透明，让父级 .pane--form 的磨砂玻璃透出 */
}
</style>