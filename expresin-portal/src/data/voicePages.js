/**
 * 语音助手的页面上下文。
 *
 * 语音模型原来只有一套全局提示词，所以在没有表单的页面上也会说「已填入右侧表单」。
 * 这里把「当前在哪个页面、这页有什么、绑定哪个实验会话」变成运行时事实：
 *
 *   1. PAGE_CATALOG 是页面目录（id 与后端 pages.py 一一对应），即使某个视图忘记
 *      登记，路由变化也会回落到目录里的保守画像；
 *   2. 视图通过 useVoicePage 登记更细的信息（是否可填表、如何把语音字幕并进对话、
 *      打字时走哪个处理器）以及本页绑定的实验会话；
 *   3. FloatingVoiceOrb 每次建立/切换语音会话时把 page 与 session_id 一起上报，
 *      后端据此裁剪工具并切换写入口径。
 *
 * 这里不依赖 vue-router，避免与 router/index.js 形成循环引用。
 */

import { computed, reactive, ref } from 'vue'

/** 路由名 → 页面 id。未登记的页面统一落到 generic（只读，不声明表单能力）。 */
const ROUTE_PAGE = {
  home: 'home',
  setup: 'setup',
  recognize: 'recognize',
  archive: 'archive',
  'archive-detail': 'archive',
  jarvis: 'jarvis',
  admin: 'admin',
  'api-docs': 'api-docs',
  welcome: 'welcome',
  auth: 'auth',
}

/** 页面目录：id 必须与 expresin-voice/pages.py 的 PAGE_PROFILES 对齐。 */
export const PAGE_CATALOG = {
  home: {
    id: 'home',
    path: '/',
    label: '工作台',
    hasForm: false,
    canRecord: false,
    canReadStatus: false,
    chatSync: false,
    note: '档案总览与快捷入口，没有实验表单',
  },
  setup: {
    id: 'setup',
    path: '/setup',
    label: '新建实验',
    hasForm: true,
    formPosition: '左侧',
    canRecord: true,
    canReadStatus: true,
    chatSync: true,
    note: '左侧实验表单 · 中间对话 · 右侧录入检查',
  },
  recognize: {
    id: 'recognize',
    path: '/recognize',
    label: '数据识别',
    hasForm: false,
    canRecord: false,
    canReadStatus: true,
    chatSync: true,
    note: '识别结果与列映射，没有实验信息表单',
  },
  archive: {
    id: 'archive',
    path: '/archive',
    label: '实验档案',
    hasForm: false,
    canRecord: false,
    canReadStatus: false,
    chatSync: false,
    note: '已归档实验的检索、详情与导出',
  },
  jarvis: {
    id: 'jarvis',
    path: '/jarvis',
    label: '语音实验台',
    hasForm: false,
    formScope: 'draft',
    canRecord: true,
    canReadStatus: true,
    chatSync: false,
    note: '语音对话与草稿状态面板，没有可填表单',
  },
  admin: {
    id: 'admin',
    path: '/admin',
    label: '管理员',
    hasForm: false,
    canRecord: false,
    canReadStatus: false,
    chatSync: false,
  },
  'api-docs': {
    id: 'api-docs',
    path: '/api-docs',
    label: 'API 文档',
    hasForm: false,
    canRecord: false,
    canReadStatus: false,
    chatSync: false,
  },
  welcome: { id: 'welcome', path: '/welcome', label: '欢迎页', hasForm: false },
  auth: { id: 'auth', path: '/auth', label: '登录页', hasForm: false },
}

export const GENERIC_PAGE = {
  id: 'generic',
  path: '',
  label: '当前页面',
  hasForm: false,
  canRecord: false,
  canReadStatus: false,
  chatSync: false,
}

/** 视图登记的具体页面配置（含函数，不放进目录）。 */
const registrations = reactive({})

/** 当前激活页面 id，由路由变化驱动。 */
const activeId = ref('')

/** 合并后的当前页面：目录默认值 + 视图登记细节。 */
export const voicePage = computed(() => {
  const id = activeId.value
  const base = PAGE_CATALOG[id] || GENERIC_PAGE
  return { ...base, ...(registrations[id] || {}), id: registrations[id]?.id || base.id }
})

export function pageIdForRoute(routeName) {
  const name = String(routeName || '')
  return ROUTE_PAGE[name] || 'generic'
}

/** 路由切换时调用：即使目标页没登记，也会落到目录中的保守画像。 */
export function syncRoutePage(routeName) {
  const id = pageIdForRoute(routeName)
  if (activeId.value !== id) activeId.value = id
  return id
}

export function registerVoicePage(config) {
  if (!config?.id) return () => {}
  const existing = registrations[config.id] || {}
  registrations[config.id] = { ...existing, ...config }
  if (!activeId.value) activeId.value = config.id
  return config.id
}

export function unregisterVoicePage(id) {
  if (!id) return
  delete registrations[id]
}

/** 视图把本页会话 ID 同步给语音桥（会话可能异步创建）。 */
export function setVoicePageSession(id, sessionId) {
  if (!id || !registrations[id]) return
  registrations[id].sessionId = String(sessionId || '')
}

export function voicePagePayload() {
  const page = voicePage.value
  return {
    id: page.id,
    label: page.label,
    path: page.path,
    has_form: Boolean(page.hasForm),
    form_scope: page.formScope || '',
  }
}

export function voicePagePayloadFor(id) {
  const page = registrations[id] || PAGE_CATALOG[id]
  if (!page) return { id: 'generic' }
  return {
    id: page.id,
    label: page.label,
    path: page.path,
    has_form: Boolean(page.hasForm),
    form_scope: page.formScope || '',
  }
}

export function currentPageSessionId() {
  return String(voicePage.value.sessionId || '')
}

/* ---------------- 语音 → 页面事件总线 ---------------- */

const listeners = new Set()

export function onVoiceEvent(handler) {
  if (typeof handler !== 'function') return () => {}
  listeners.add(handler)
  return () => listeners.delete(handler)
}

export function emitVoiceEvent(type, payload) {
  for (const handler of listeners) {
    try {
      handler(type, payload)
    } catch (error) {
      console.warn('[voicePages] listener failed:', type, error)
    }
  }
}
