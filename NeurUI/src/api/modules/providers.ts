import api from '@/api'

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

export interface Provider {
  provider_id: string
  name: string
  provider_type?: string
  base_url?: string
  api_key?: string
  api_key_configured?: boolean
  api_key_masked?: string
  enabled?: boolean
  /** S3：管理员发布全局共用（只读选用，不可更改） */
  shared_globally?: boolean
  shared_models?: string[]
  readonly_shared?: boolean
  owner_scope?: string
  /** GET /providers 真实字段：启用态与最近健康检查结果（healthy/unhealthy/unknown） */
  is_active?: boolean
  status?: string
  models?: string[]
  config?: Record<string, unknown>
}

/** S1 凭据池条目（掩码读面，绝不回显明文；S2 增封禁剩余秒） */
export interface ProviderCredential {
  credential_id: string
  label: string
  masked_api_key: string
  api_key?: string
  enabled: boolean
  priority: number
  weight: number
  blocked_remaining_seconds?: number | null
}

export interface ActiveModel {
  model_id: string
  name: string
  provider_name?: string
  provider?: string
}

export interface ConnectionTestResult {
  success?: boolean
  connected?: boolean
  latency_ms?: number
  error?: string
  message?: string
  status?: string
  http_status?: number | null
  retryable?: boolean | null
  checked_at?: string | null
  verification?: 'live' | 'provider_only' | 'catalog' | 'unverified' | null
  /** 五类归一错误(error_mapping):auth_failed/rate_limited/connection_failed/service_unavailable/bad_request */
  error_category?: string | null
  /** 用户可行动提示(脱敏,可直接展示) */
  error_hint?: string
}

// ---------------------------------------------------------------------------
// API
// ---------------------------------------------------------------------------

const BASE = '/providers'

/** List all providers. */
export function listProviders() {
  return api.get<Provider[]>(BASE)
}

/** Get a single provider. */
export function getProvider(providerId: string) {
  return api.get<Provider>(`${BASE}/${providerId}`)
}

/** Create a new provider. */
export function createProvider(data: {
  name: string
  provider_type?: string
  base_url?: string
  api_key?: string
}) {
  return api.post<Provider>(BASE, data)
}

/** Update a provider (API key, config, base_url, etc.). */
export function updateProvider(providerId: string, data: Record<string, unknown>) {
  return api.put<Provider>(`${BASE}/${providerId}`, data)
}

/** Delete a provider. */
export function deleteProvider(providerId: string) {
  return api.delete<null>(`${BASE}/${providerId}`)
}

/** S1 凭据池：列出（掩码）/ 新增 / 更新 / 删除。 */
export function listCredentials(providerId: string) {
  return api.get<ProviderCredential[]>(`${BASE}/${providerId}/credentials`)
}

export function createCredential(providerId: string, data: {
  api_key: string
  label?: string
  priority?: number
  weight?: number
}) {
  return api.post<ProviderCredential>(`${BASE}/${providerId}/credentials`, data)
}

export function updateCredential(providerId: string, credentialId: string, data: {
  api_key?: string
  label?: string
  enabled?: boolean
  priority?: number
  weight?: number
}) {
  return api.put<ProviderCredential>(`${BASE}/${providerId}/credentials/${credentialId}`, data)
}

export function deleteCredential(providerId: string, credentialId: string) {
  return api.delete<{ code: number; message: string }>(`${BASE}/${providerId}/credentials/${credentialId}`)
}

/** Get the currently active model. */
export function getActiveModel() {
  return api.get<ActiveModel>(`${BASE}/active-model`)
}

/** Activate a model as the default. */
export function activateModel(data: { provider_id: string; model_id: string }) {
  return api.post<null>(`${BASE}/activate-model`, data)
}

/** Test connection to a provider. */
export function testConnection(providerId: string) {
  return api.post<ConnectionTestResult>(`${BASE}/${providerId}/check-connection`)
}

/** Discover available models from a provider. */
export function discoverModels(providerId: string) {
  return api.get<{ models: Record<string, unknown>[] }>(`${BASE}/${providerId}/models/discover`)
}

/** 结构化发现结果：元数据全量透传。 */
export interface DiscoverResult {
  provider_id: string
  models: Record<string, unknown>[]
  success: boolean
  discovered_count: number
  last_synced_at: string | null
  used_static_fallback: boolean
  error_kind: string | null
  message: string
}

export function discoverModelsStructured(providerId: string) {
  return api.get<{ code: number; data: DiscoverResult }>(`${BASE}/${providerId}/models/discover`)
}

// ---------------------------------------------------------------------------
// Filter / merge 
// ---------------------------------------------------------------------------

export interface FilterModelsBody {
  providers?: string[]
  input_modalities?: string[]
  output_modalities?: string[]
  max_prompt_price?: number
  is_free?: boolean
}

export interface FilteredProviderModel {
  id: string
  name: string
  provider?: string
  provider_type?: string
  capabilities?: string[]
  max_tokens?: number
  context_window?: number
  pricing?: Record<string, number>
  is_free?: boolean
}

/** Filter provider models by series/modality/price/free. */
export function filterProviderModels(
  providerId: string,
  body: FilterModelsBody = {},
) {
  return api.post<{
    code: number
    data: { provider_id: string; models: FilteredProviderModel[]; total_count: number }
  }>(`${BASE}/${providerId}/models/filter`, body)
}

/** Get the series list for a provider (e.g. OpenRouter providers). */
export function getProviderSeries(providerId: string) {
  return api.get<{ code: number; data: { provider_id: string; series: string[] } }>(
    `${BASE}/${providerId}/models/series`,
  )
}

/** Merge discovered model candidates into the configured list (null = all). */
export function mergeDiscoveredModels(
  providerId: string,
  modelIds: string[] | null = null,
) {
  return api.post<{ code: number; data: { provider_id: string; merged_count: number } }>(
    `${BASE}/${providerId}/models/discover/merge`,
    { model_ids: modelIds },
  )
}
