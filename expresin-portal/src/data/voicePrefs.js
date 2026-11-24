import { reactive } from 'vue'

/**
 * 全局语音偏好（音色 / 语速）。
 *
 * 语音台和小语音球读写同一份状态，并持久化到 localStorage：
 * 在任何一处改过音色，后续所有页面、所有新连接都用这个音色，直到再次修改。
 */

const VOICE_KEY = 'expresin.voice'
const SPEED_KEY = 'expresin.speed'

export const DEFAULT_VOICE = 'zh_female_xiaohe_jupiter_bigtts'
export const SPEED_MIN = 0.9
export const SPEED_MAX = 1.5

export const VOICE_FALLBACK = [
  { id: 'zh_female_xiaohe_jupiter_bigtts', label: '小何 2.0' },
  { id: 'zh_female_vv_jupiter_bigtts', label: 'Vivi 2.0' },
  { id: 'zh_male_xiaotian_jupiter_bigtts', label: '小天 2.0' },
  { id: 'zh_male_yunzhou_jupiter_bigtts', label: '云舟 2.0' },
]

export function clampSpeed(value) {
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

function persist(key, value) {
  try {
    localStorage.setItem(key, String(value))
  } catch {
    /* ignore storage errors */
  }
}

export const voicePrefs = reactive({
  voice: readStored(VOICE_KEY, DEFAULT_VOICE),
  speed: clampSpeed(readStored(SPEED_KEY, '1.25')),
  /** 最近一次从语音桥拿到的音色表；没有网络时回落到内置列表。 */
  voices: VOICE_FALLBACK.map((item) => ({ ...item })),
})

export function setVoicePreference(id) {
  const next = String(id || '').trim()
  if (!next || next === voicePrefs.voice) return voicePrefs.voice
  voicePrefs.voice = next
  persist(VOICE_KEY, next)
  return next
}

export function setSpeedPreference(value) {
  const next = clampSpeed(value)
  voicePrefs.speed = next
  persist(SPEED_KEY, next)
  return next
}

/** 合并语音桥返回的音色表，保证当前选中项始终在列表中。 */
export function rememberVoices(list) {
  const items = Array.isArray(list) ? list.filter((item) => item && item.id) : []
  if (!items.length) return voicePrefs.voices
  const merged = items.map((item) => ({ id: item.id, label: item.label || item.id }))
  if (!merged.some((item) => item.id === voicePrefs.voice)) {
    merged.unshift({ id: voicePrefs.voice, label: voicePrefs.voice })
  }
  voicePrefs.voices.splice(0, voicePrefs.voices.length, ...merged)
  return voicePrefs.voices
}

export function voiceLabel(id) {
  const found = voicePrefs.voices.find((item) => item.id === id)
  return found?.label || id
}
