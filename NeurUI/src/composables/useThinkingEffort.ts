import { ref } from 'vue'

/**
 * 聊天页思考程度选择（旧三档 light / standard / deep；模型级推理等级通用）
 *
 * 通过 localStorage 持久化，随 sendMessage 以 thinking_effort 字段发给后端；
 * 聊天页模型切换处会按所选模型的 `reasoning_levels` 渲染对应档位，
 * 后端按模型 `reasoning_param_map[level]` 合并请求参数并回退旧 compat 映射。
 */

export type ThinkingEffort = string

export const THINKING_EFFORTS: ThinkingEffort[] = ['light', 'standard', 'deep']

const STORAGE_KEY = 'neurova.thinkingEffort'

/** 合法档位标识：1–32 位小写字母/数字/下划线/连字符（与后端入口校验同口径）。 */
export function isValidThinkingEffort(value: unknown): value is string {
  if (typeof value !== 'string') return false
  const text = value.trim().toLowerCase()
  return /^[a-z0-9_-]{1,32}$/.test(text)
}

function normalized(value: unknown): string {
  return typeof value === 'string' ? value.trim().toLowerCase() : ''
}

function loadStored(): ThinkingEffort {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (isValidThinkingEffort(raw)) return normalized(raw)
  } catch {
    // localStorage 不可用（隐私模式等）时使用默认值
  }
  return 'standard'
}

// 模块级单例：同一页面内所有调用方共享同一档位
const effort = ref<ThinkingEffort>(loadStored())

function persist(value: ThinkingEffort) {
  try {
    localStorage.setItem(STORAGE_KEY, value)
  } catch {
    // 忽略持久化失败
  }
}

export function useThinkingEffort() {
  function setEffort(value: string) {
    if (!isValidThinkingEffort(value)) return
    const next = normalized(value)
    effort.value = next
    // 同步写透，避免异步 watch 造成读改不一致
    persist(next)
  }

  return { effort, setEffort }
}

/** 仅供测试：清空 localStorage 后调用，使单例按存储重新加载 */
export function _resetThinkingEffortForTest() {
  effort.value = loadStored()
}
