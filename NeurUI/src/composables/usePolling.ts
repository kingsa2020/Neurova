import { ref, onMounted, onUnmounted } from 'vue'

/**
 * Composable for polling an API endpoint at a regular interval.
 *
 * Usage:
 * ```ts
 * const { data, active, start, stop } = usePolling(
 *   () => getHealthStatus(),
 *   30000 // poll every 30s
 * )
 * start()
 * ```
 */
export function usePolling<T>(
  fetcher: () => Promise<T>,
  intervalMs = 30000,
) {
  const data = ref<T | null>(null)
  const loading = ref(false)
  const error = ref<string | null>(null)
  const active = ref(false)

  let timer: ReturnType<typeof setTimeout> | null = null
  let inFlight = false

  async function poll() {
    if (inFlight) return
    inFlight = true
    loading.value = true
    error.value = null
    try {
      data.value = await fetcher()
    } catch (e: any) {
      error.value = e?.message || 'Polling error'
    } finally {
      loading.value = false
      inFlight = false
    }
    // 下一次轮询在本次完成后调度：慢请求不再叠加并发，也不会用旧响应
    // 覆盖新结果（旧 setInterval 在请求未返回时会持续叠加调用）。
    if (active.value) {
      timer = setTimeout(poll, intervalMs)
    }
  }

  function start() {
    if (active.value) return
    active.value = true
    void poll() // immediate first call
  }

  function stop() {
    active.value = false
    if (timer) {
      clearTimeout(timer)
      timer = null
    }
  }

  // Auto-cleanup on unmount
  onUnmounted(() => stop())

  return { data, loading, error, active, start, stop, poll }
}

/**
 * Composable for debounced search.
 *
 * Usage:
 * ```ts
 * const { query, results, loading, search } = useDebouncedSearch(
 *   (q) => searchKnowledge(q),
 *   300
 * )
 * ```
 */
export function useDebouncedSearch<T>(
  searcher: (query: string) => Promise<T>,
  debounceMs = 300,
) {
  const query = ref('')
  const results = ref<T | null>(null)
  const loading = ref(false)

  let debounceTimer: ReturnType<typeof setTimeout> | null = null

  function search(q: string) {
    query.value = q
    if (debounceTimer) clearTimeout(debounceTimer)
    if (!q.trim()) {
      results.value = null
      return
    }
    debounceTimer = setTimeout(async () => {
      loading.value = true
      try {
        results.value = await searcher(q)
      } catch {
        results.value = null
      } finally {
        loading.value = false
      }
    }, debounceMs)
  }

  function clear() {
    query.value = ''
    results.value = null
    if (debounceTimer) clearTimeout(debounceTimer)
  }

  onUnmounted(() => {
    if (debounceTimer) clearTimeout(debounceTimer)
  })

  return { query, results, loading, search, clear }
}
