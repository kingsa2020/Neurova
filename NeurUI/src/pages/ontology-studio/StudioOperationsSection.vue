<template>
  <div class="operations-section" data-testid="studio-operations">
    <div class="ops-head">
      <div>
        <h4 class="ops-title">{{ t('ontology.operationsTitle') }}</h4>
        <p class="ops-note">{{ t('ontology.operationsSubtitle') }}</p>
      </div>
      <button type="button" class="ops-refresh" :disabled="loading" data-testid="operations-refresh"
              @click="loadOperations">
        {{ t('common.refresh') }}
      </button>
    </div>

    <p v-if="loadFailed" class="ops-error" data-testid="operations-load-error">
      {{ t('ontology.operationsLoadFailed') }}
    </p>
    <p v-else-if="!loading && !readout" class="ops-note" data-testid="operations-empty">
      {{ t('ontology.operationsEmpty') }}
    </p>
    <template v-else-if="readout">
      <div class="ops-grid" data-testid="operations-usage">
        <div class="ops-stat">
          <span class="ops-value" data-testid="ops-fact-count">{{ usage.fact_count ?? 0 }}</span>
          <span class="ops-label">{{ t('ontology.operationsFactCount') }}</span>
        </div>
        <div class="ops-stat">
          <span class="ops-value" data-testid="ops-injected-total">{{ usage.injected_total ?? 0 }}</span>
          <span class="ops-label">{{ t('ontology.operationsInjected') }}</span>
        </div>
        <div class="ops-stat">
          <span class="ops-value" data-testid="ops-adoption-rate">{{ adoptionPct }}</span>
          <span class="ops-label">{{ t('ontology.operationsAdoptionRate') }}</span>
        </div>
        <div class="ops-stat">
          <span class="ops-value" data-testid="ops-outcomes">
            {{ usage.outcome_success ?? 0 }}/{{ usage.outcome_failure ?? 0 }}
          </span>
          <span class="ops-label">{{ t('ontology.operationsOutcomes') }}</span>
        </div>
      </div>

      <div class="ops-panel" data-testid="operations-by-term">
        <h5 class="ops-subtitle">{{ t('ontology.operationsByTerm') }}</h5>
        <table v-if="byTerm.length" class="ops-table">
          <thead>
            <tr>
              <th>{{ t('ontology.operationsTerm') }}</th>
              <th>{{ t('ontology.operationsFactCount') }}</th>
              <th>{{ t('ontology.operationsInjected') }}</th>
              <th>{{ t('ontology.operationsAdoptionRate') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="term in byTerm" :key="String(term.term_id ?? '')">
              <td>{{ term.label || term.term_id || '-' }}</td>
              <td>{{ term.fact_count ?? 0 }}</td>
              <td>{{ term.injected_total ?? 0 }}</td>
              <td>{{ formatRate(term.adoption_rate) }}</td>
            </tr>
          </tbody>
        </table>
        <p v-else class="ops-note">{{ t('ontology.operationsEmpty') }}</p>
      </div>

      <div class="ops-panel" data-testid="operations-gap-queue">
        <h5 class="ops-subtitle">{{ t('ontology.operationsGapQueue') }}</h5>
        <ul v-if="gapQueue.length" class="ops-list">
          <li v-for="(gap, index) in gapQueue" :key="index">
            <span class="ops-target">{{ gap.query || '-' }}</span>
            · {{ t('ontology.operationsOccurrences') }}: {{ gap.occurrences ?? 0 }}
            <template v-if="missingEntities(gap).length">
              · {{ t('ontology.operationsMissing') }}: {{ missingEntities(gap).join(', ') }}
            </template>
          </li>
        </ul>
        <p v-else class="ops-note">{{ t('ontology.operationsEmpty') }}</p>
      </div>

      <div class="ops-panel" data-testid="operations-suggestions">
        <h5 class="ops-subtitle">{{ t('ontology.operationsSuggestions') }}</h5>
        <ul v-if="suggestions.length" class="ops-list">
          <li v-for="(item, index) in suggestions" :key="index">
            <span class="ops-kind">{{ item.kind || '-' }}</span>
            <span class="ops-target">{{ item.target || '-' }}</span>
            <span v-if="item.impact_estimate" class="ops-impact">
              · {{ t('ontology.operationsImpact') }}: {{ compactImpact(item.impact_estimate) }}
            </span>
            <span v-if="item.suggested_action" class="ops-action"> — {{ item.suggested_action }}</span>
          </li>
        </ul>
        <p v-else class="ops-note">{{ t('ontology.operationsEmpty') }}</p>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { getOntologyOperations } from '@/api/modules/ontology'
import type { OntologyOperationsReadout } from '@/types/ontology'

const props = defineProps<{ agentId?: string }>()
const { t } = useI18n()

const readout = ref<OntologyOperationsReadout | null>(null)
const loading = ref(false)
const loadFailed = ref(false)

const usage = computed<Record<string, any>>(() => readout.value?.usage ?? {})
const byTerm = computed(() => (readout.value?.by_term ?? []).slice(0, 8))
const gapQueue = computed(() => (readout.value?.gap_queue ?? []).slice(0, 8))
const suggestions = computed(() => (readout.value?.suggestions ?? []).slice(0, 10))

const adoptionPct = computed(() => formatRate(usage.value.adoption_rate))

function formatRate(raw: unknown): string {
  const value = Number(raw ?? 0)
  if (!Number.isFinite(value)) return '-'
  return `${Math.round(value * 1000) / 10}%`
}

function missingEntities(gap: Record<string, any>): string[] {
  return (gap.missing_entities ?? [])
    .map((item: any) => (typeof item === 'string' ? item : item?.entity))
    .filter(Boolean)
    .slice(0, 5)
}

function compactImpact(impact: Record<string, any>): string {
  return Object.entries(impact)
    .map(([key, value]) => `${key}=${value}`)
    .join(', ')
}

async function loadOperations() {
  loading.value = true
  loadFailed.value = false
  try {
    const res: any = await getOntologyOperations({ agent_id: props.agentId || 'default' })
    readout.value = (res?.data ?? res ?? null) as OntologyOperationsReadout | null
  } catch {
    readout.value = null
    loadFailed.value = true
  } finally {
    loading.value = false
  }
}

onMounted(loadOperations)
watch(() => props.agentId, () => loadOperations())
</script>

<style scoped>
.operations-section {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.ops-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
}
.ops-title {
  margin: 0 0 4px;
  font-size: 14px;
  font-weight: 600;
}
.ops-subtitle {
  margin: 0 0 6px;
  font-size: 13px;
  font-weight: 600;
}
.ops-note {
  margin: 0;
  font-size: 12px;
  color: var(--nr-text-secondary, inherit);
}
.ops-error {
  margin: 0;
  font-size: 12px;
  color: var(--nr-error);
}
.ops-refresh {
  border: 1px solid var(--nr-border);
  border-radius: 8px;
  padding: 4px 10px;
  background: transparent;
  color: var(--nr-text-primary);
  cursor: pointer;
  font-size: 12px;
}
.ops-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(110px, 1fr));
  gap: 8px;
}
.ops-stat {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 8px 10px;
  border: 1px solid var(--nr-border);
  border-radius: 8px;
}
.ops-value {
  font-size: 18px;
  font-weight: 600;
}
.ops-label {
  font-size: 12px;
  color: var(--nr-text-secondary, inherit);
}
.ops-panel {
  padding: 10px 12px;
  border: 1px solid var(--nr-border);
  border-radius: 10px;
}
.ops-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}
.ops-table th,
.ops-table td {
  text-align: left;
  padding: 4px 6px;
  border-bottom: 1px solid var(--nr-border-light);
}
.ops-list {
  margin: 0;
  padding-left: 16px;
  font-size: 12px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.ops-kind {
  font-family: var(--nr-font-mono);
  color: var(--nr-accent, var(--nr-primary));
  margin-right: 6px;
}
.ops-target {
  font-weight: 600;
}
.ops-impact,
.ops-action {
  color: var(--nr-text-secondary, inherit);
}
</style>
