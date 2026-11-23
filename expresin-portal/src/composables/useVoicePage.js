/**
 * 页面登记语音上下文。
 *
 * 用法（在视图 setup 中）：
 *
 *   useVoicePage({
 *     id: 'setup',
 *     label: '新建实验',
 *     hasForm: true,
 *     chatSync: true,
 *     sessionId: () => session.sessionId,
 *     onTypedText: (text) => onSend(text),
 *   })
 *
 * - 登记发生在 setup 阶段，早于挂载，语音球按需读取时已经能看到本页能力；
 * - `sessionId` 可传 ref、getter 或普通值，异步创建会话后会自动同步给语音桥；
 * - 卸载时注销，但不清空激活页面（激活页面只由路由切换决定）。
 */

import { onBeforeUnmount, watch } from 'vue'
import {
  registerVoicePage,
  setVoicePageSession,
  unregisterVoicePage,
} from '../data/voicePages.js'

function readSessionId(source) {
  if (typeof source === 'function') return String(source() || '')
  if (source && typeof source === 'object' && 'value' in source) {
    return String(source.value || '')
  }
  return String(source || '')
}

export function useVoicePage(config = {}) {
  const id = String(config.id || '')
  if (!id) return { id: '' }

  registerVoicePage({ ...config })

  const source = config.sessionId
  let stop = null
  if (source !== undefined) {
    const initial = readSessionId(source)
    if (initial) setVoicePageSession(id, initial)
    stop = watch(
      () => readSessionId(source),
      (sessionId) => setVoicePageSession(id, sessionId),
      { immediate: true, flush: 'post' },
    )
  }

  onBeforeUnmount(() => {
    stop?.()
    unregisterVoicePage(id)
  })

  return { id }
}
