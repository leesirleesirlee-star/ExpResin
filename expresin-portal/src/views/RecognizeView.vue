<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import WorkbenchLayout from '../layouts/WorkbenchLayout.vue'
import ChatPanel from '../components/ChatPanel.vue'
import DynamicForm from '../components/DynamicForm.vue'
import MappingInspector from '../components/MappingInspector.vue'
import PanelHead from '../components/PanelHead.vue'
import BaseModal from '../components/BaseModal.vue'
import { useToast } from '../composables/useToast.js'
import { useI18n } from '../composables/useI18n.js'
import { useVoicePage } from '../composables/useVoicePage.js'
import { onVoiceEvent } from '../data/voicePages.js'
import { collectIssues } from '../data/demo.js'
import {
  analyteOptions,
  appendMessage,
  confirmSession,
  initSession,
  loadSchemaColumns,
  resumeSession,
  reviewColumn,
  schemaColumns,
  sendMessage,
  session,
  uploadRawFile,
} from '../data/session.js'

const router = useRouter()
const route = useRoute()
const { show } = useToast()
const { t } = useI18n()

const STEPS = [
  { id: 'pre', label: '录入' },
  { id: 'post', label: '识别' },
  { id: 'archive', label: '归档' },
]

/* 数据识别页没有实验信息表单：语音只做解释与跳转，不写字段。
   会话 ID 仍然上报，方便用户问“还缺哪些必填项”时读到正确草稿。 */
useVoicePage({
  id: 'recognize',
  label: '数据识别',
  path: '/recognize',
  hasForm: false,
  canRecord: false,
  chatSync: true,
  sessionId: () => session.sessionId,
})

const stopVoiceEvents = onVoiceEvent((type, payload) => {
  if (type === 'caption' && payload?.role && payload?.text) {
    appendMessage(payload.role, payload.text, { via: 'voice' })
  }
})

const MAX_UPLOAD_MB = 50
const fileInput = ref(null)
const sheetName = ref('')
const regions = ref([])
const sourceInfo = ref(null)
const selected = ref(null)
const uploading = ref(false)
const uploadElapsed = ref(0)
let uploadTimer = null

// 解析耗时以秒计，必须让等待可见，否则用户会以为页面卡死。
function startUploadClock() {
  stopUploadClock()
  uploadElapsed.value = 0
  uploadTimer = window.setInterval(() => {
    uploadElapsed.value += 1
  }, 1000)
}

function stopUploadClock() {
  if (uploadTimer !== null) {
    window.clearInterval(uploadTimer)
    uploadTimer = null
  }
}

onUnmounted(() => { stopVoiceEvents() });
onUnmounted(stopUploadClock)
const streaming = ref(false)
const archiving = ref(false)
const resolving = ref(false)
// 归档被拦截时列出的缺失必填项；用模态承载，避免用户错过 toast
const missingOpen = ref(false)
const missingItems = ref([])

const messages = computed(() => session.messages)

const issues = computed(() => collectIssues(regions.value, sourceInfo.value?.failedBlocks ?? []))

/**
 * 「待确认」只统计可由人工就地处置的列级问题。
 * 列块识别失败无法在列级处置（需重新上传），若混入此计数，用户点完所有可处置项
 * 后计数仍不为零，会误以为还有遗漏。
 */
const pendingTotal = computed(
  () =>
    issues.value.pending.length +
    issues.value.lowConfidence.length +
    issues.value.missing.length +
    issues.value.unitErrors.length +
    issues.value.analyteConflicts.length,
)

/** 识别失败的列块数单独展示，它指向的是「重试」而不是「确认」。 */
const failedTotal = computed(() => issues.value.failedBlocks.length)

const REVIEW_TOAST = {
  confirm: () => t('已确认映射正确'),
  remap: (target) => t('已改判为 {target}', { target }),
  ignore: () => t('已标记为非数据列'),
}

/**
 * 提交人工判定。
 * 后端以「追加新版本」保存修正快照，前端用返回的快照整体刷新，保证与后端一致。
 */
async function onResolve({ block, col, action, target_field }) {
  if (resolving.value) return
  resolving.value = true
  try {
    const res = await reviewColumn(block, col, action, target_field)
    if (!res.ok) {
      show(res.reason, { tone: 'warning' })
      return
    }
    regions.value = session.recognized?.regions ?? regions.value
    const label =
      typeof REVIEW_TOAST[action] === 'function'
        ? REVIEW_TOAST[action](target_field)
        : REVIEW_TOAST[action]
    show(`${block} / ${col} ${label}`, { tone: 'success' })
    selected.value = null
  } catch (e) {
    show(t('人工判定保存失败：{message}', { message: e.message }), { tone: 'error' })
  } finally {
    resolving.value = false
  }
}

const mappedStats = computed(() => {
  let total = 0
  let mapped = 0
  for (const region of regions.value) {
    for (const block of region.blocks ?? []) {
      for (const col of block.columns ?? []) {
        total += 1
        if (col.target) mapped += 1
      }
    }
  }
  return { total, mapped }
})

onMounted(async () => {
  // 从实验档案点进来时带上 ?session=，须沿用该实验原来的会话继续识别，
  // 否则上传的数据会落到新会话，归档时实验编号冲突。
  const resumeId = typeof route.query.session === 'string' ? route.query.session : ''
  if (resumeId) {
    await resumeSession(resumeId)
  } else {
    await initSession()
  }
  await loadSchemaColumns()
  if (session.recognized?.regions?.length) {
    regions.value = session.recognized.regions
    sourceInfo.value = session.recognized.source || null
    sheetName.value = sourceInfo.value?.sheet || ''
    return
  }
  // 尚未上传时，加载链路已跑通的示例结果，便于核对界面
  try {
    const res = await fetch(`${import.meta.env.BASE_URL}data/analysis.json`, { cache: 'no-store' })
    const data = await res.json()
    const first = data.experiments?.[0]
    if (first) {
      regions.value = first.regions
      sourceInfo.value = { ...data.source, file: data.source?.file, sheet: first.sheet, demo: true }
    }
  } catch {
    /* 无示例数据时保持空态 */
  }
})

async function onPickFile(event) {
  const file = event.target.files?.[0]
  event.target.value = ''
  if (!file) return
  if (!file.size) {
    show(t('文件为空，请重新选择。'), { tone: 'warning' })
    return
  }
  if (file.size > MAX_UPLOAD_MB * 1024 * 1024) {
    show(t('文件不能超过 {mb} MB，请先拆分或压缩后再上传。', { mb: MAX_UPLOAD_MB }), {
      tone: 'warning',
    })
    return
  }

  uploading.value = true
  startUploadClock()
  try {
    const res = await uploadRawFile(file, sheetName.value.trim() || null)
    if (!res.ok) {
      show(res.reason, { tone: 'warning' })
      return
    }
    const payload = res.result
    regions.value = payload.recognized?.regions ?? []
    sourceInfo.value = payload.recognized?.source ?? { file: file.name }
    sheetName.value = sourceInfo.value.sheet || sheetName.value

    const stats = mappedStats.value
    const sheetNote = sourceInfo.value.sheet
      ? t('（工作表 {sheet}）', { sheet: sourceInfo.value.sheet })
      : ''
    const cacheNote = sourceInfo.value.cached ? t('（命中缓存，未重复调用模型）') : ''
    const failed = sourceInfo.value.failedBlocks ?? []
    const failNote = failed.length
      ? t('，其中 {n} 个列块识别失败（已降级为待确认，可重新上传重试）', {
          n: failed.length,
        })
      : ''
    session.messages.push({
      role: 'assistant',
      content: t(
        '已解析《{file}》{sheetNote}{cacheNote}，识别到 {regions} 个数据区、{total} 列，其中 {mapped} 列已映射到标准字段{failNote}。请在中间栏逐列核对，低置信度与缺失项列在右侧。',
        {
          file: file.name,
          sheetNote,
          cacheNote,
          regions: regions.value.length,
          total: stats.total,
          mapped: stats.mapped,
          failNote,
        },
      ),
    })
    show(
      sourceInfo.value.cached
        ? t('已命中识别缓存，结果与上次一致。')
        : failed.length
          ? t('解析完成，但有 {n} 个列块失败，可重新上传重试。', { n: failed.length })
          : t('文件解析完成，请逐列确认映射。'),
      { tone: failed.length && !sourceInfo.value.cached ? 'warning' : 'success' },
    )
  } catch (e) {
    show(
      e.offline
        ? t('后端服务不可达，请先启动后端再上传。')
        : t('解析失败：{message}', { message: e.message }),
      { tone: 'error' },
    )
  } finally {
    stopUploadClock()
    uploading.value = false
  }
}

async function onSend(text) {
  streaming.value = true
  try {
    await sendMessage(text)
  } finally {
    streaming.value = false
  }
}

async function onConfirm() {
  if (archiving.value) return
  archiving.value = true
  try {
    const exp = await confirmSession()
    if (exp.local) {
      show(t('本地草稿模式：未写入后端归档，请先启动后端服务。'), { tone: 'warning' })
      return
    }
    session.messages.push({
      role: 'assistant',
      content: '实验 {id} 已归档。',
      params: { id: exp.id },
    })
    show(t('实验已归档：{id}', { id: exp.id }), { tone: 'success' })
    router.push({ name: 'archive' })
  } catch (e) {
    const missing = e.payload?.detail?.missing || []
    if (e.status === 409) {
      const labels = missing.map((m) => t(m.label || m.field_path)).join(t('、'))
      session.messages.push({
        role: 'assistant',
        content: t(
          '归档被拦截：还有 {n} 项必填信息未填写 —— {labels}。请到「实验前 · 新建实验」补全后再回来归档。',
          { n: missing.length, labels },
        ),
      })
      show(t('还缺 {n} 项必填信息，无法归档', { n: missing.length }), { tone: 'warning' })
      missingItems.value = missing
      missingOpen.value = true
    } else {
      show(t('归档失败：{message}', { message: e.message }), { tone: 'error' })
    }
  } finally {
    archiving.value = false
  }
}

function goSetup() {
  missingOpen.value = false
  router.push({ name: 'setup' })
}
</script>

<template>
  <!-- 单一元素根：路由级 <Transition> 要求子树是可动画的元素，
       BaseModal 不能裸露为第二根节点（Fragment 根会打断 out-in 过渡链，导致整页空白） -->
  <div class="route-root">
  <WorkbenchLayout
    title="数据识别"
    subtitle="上传原始表格，识别列与单位，逐列确认"
    :steps="STEPS"
    active-step="post"
  >
    <template #actions>
      <span v-if="sourceInfo?.demo" class="badge badge-neutral">{{ t('示例数据') }}</span>
      <span class="badge badge-neutral">{{ t('{mapped}/{total} 列已映射', { mapped: mappedStats.mapped, total: mappedStats.total }) }}</span>
      <span
        class="badge"
        :class="failedTotal ? 'badge-error' : pendingTotal ? 'badge-warning' : 'badge-success'"
      >
        <template v-if="failedTotal">
          {{ pendingTotal ? t('{n} 项待确认 · ', { n: pendingTotal }) : '' }}{{ t('{n} 块识别失败', { n: failedTotal }) }}
        </template>
        <template v-else>{{ pendingTotal ? t('{n} 项待确认', { n: pendingTotal }) : t('全部通过') }}</template>
      </span>
    </template>

    <template #chat>
      <ChatPanel
        :messages="messages"
        :streaming="streaming"
        placeholder="说明列含义，或提问识别结果"
        hint="上传后系统会反向解析并填充映射；低置信度的列会在右侧列出，可在那里确认、改判或忽略。"
        show-upload
        @send="onSend"
        @upload="fileInput?.click()"
      />
    </template>

    <template #form>
      <PanelHead :label="t('识别结果')">
        <template #actions>
          <div class="head-right">
          <span v-if="sourceInfo" class="muted src mono">
            {{ sourceInfo.file }}{{ sourceInfo.sheet ? ` · ${sourceInfo.sheet}` : '' }}
          </span>
          <label class="sheet-field">
            <span class="caps">{{ t('工作表') }}</span>
            <input
              v-model="sheetName"
              class="sheet-input"
              type="text"
              :placeholder="t('留空 = 首个')"
              :aria-label="t('工作表名称')"
              :disabled="uploading"
            />
          </label>
          <input
            ref="fileInput"
            class="visually-hidden"
            type="file"
            accept=".xlsx,.xls,.csv"
            @change="onPickFile"
          />
          <button class="btn btn-secondary" type="button" :disabled="uploading" @click="fileInput.click()">
            {{ uploading ? t('解析中 {n}s', { n: uploadElapsed }) : t('上传原始数据') }}
          </button>
          </div>
        </template>
      </PanelHead>

      <div class="pane-body">
        <div v-if="!regions.length" class="empty">
          <div class="skeleton empty-line"></div>
          <div class="skeleton empty-line short"></div>
          <p class="muted">
            {{
              uploading
                ? t('正在解析文件…已用时 {n} 秒', { n: uploadElapsed })
                : t('尚未识别到数据。上传一份 Excel / CSV 原始数据开始。')
            }}
          </p>
        </div>

        <DynamicForm v-else :regions="regions" :selected="selected" @select="selected = $event" />
      </div>
    </template>

    <template #inspector>
      <MappingInspector
        :issues="issues"
        :regions="regions"
        :selected="selected"
        :schema-columns="schemaColumns"
        :analyte-options="analyteOptions"
        :resolving="resolving"
        @select="selected = $event"
        @resolve="onResolve"
        @confirm="onConfirm"
      />
    </template>
  </WorkbenchLayout>

  <BaseModal :open="missingOpen" title="还差必填信息，无法归档" @close="missingOpen = false">
    <p class="muted">{{ t('以下必填信息尚未填写，请到「实验前 · 新建实验」补全后再归档：') }}</p>
    <ul class="missing-list">
      <li v-for="m in missingItems" :key="m.field_path" class="mono">
        {{ t(m.label || m.field_path) }}
      </li>
    </ul>
    <template #footer>
      <button class="btn btn-secondary" type="button" @click="missingOpen = false">{{ t('稍后处理') }}</button>
      <button class="btn btn-primary" type="button" @click="goSetup">{{ t('去补全') }}</button>
    </template>
  </BaseModal>
  </div>
</template>

<style scoped>
/* 单一元素根：作为 .app 网格行项被拉伸，页面过渡动画作用在它上面 */
.route-root {
  height: 100%;
  min-height: 0;
}
.head-right {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  min-width: 0;
}
.src {
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 260px;
}
.sheet-field {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  flex: none;
}
.sheet-input {
  width: 110px;
  height: 40px;
  padding: 0 var(--space-3);
  font: var(--text-sm);
  color: var(--text-primary);
  background: var(--control-bg);
  border: 1px solid var(--control-border);
  border-radius: var(--radius-sm);
  transition: border-color var(--duration-fast) var(--ease-standard),
    box-shadow var(--duration-fast) var(--ease-standard);
}
.sheet-input:focus {
  outline: none;
  border-color: var(--accent);
  box-shadow: var(--focus-ring);
}
.sheet-input:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
.pane-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  /* 透明，让父级 .pane--form 的磨砂玻璃透出 */
}
.visually-hidden {
  position: absolute;
  width: 1px;
  height: 1px;
  opacity: 0;
  pointer-events: none;
}
.empty {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  align-items: center;
  padding: var(--space-8) var(--space-6);
}
.empty-line {
  width: 420px;
  max-width: 70%;
  height: 14px;
}
.empty-line.short {
  width: 260px;
}
.empty p {
  font: var(--text-sm);
}
.missing-list {
  margin: var(--space-3) 0 0;
  padding-left: var(--space-5);
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  font: var(--text-sm);
  color: var(--text-secondary);
}
</style>