<template>
  <div class="subject-source-panel" data-testid="subject-source-panel">
    <div class="kb-review-header">
      <h3 class="kb-review-title">{{ t('knowledge.subjectSourceIdsTitle') }}</h3>
    </div>
    <div class="source-lookup">
      <a-input
        v-model:value="subjectKey"
        size="small"
        class="mono"
        :placeholder="t('knowledge.subjectSourceKeyPh')"
        data-testid="subject-source-key"
        @press-enter="loadSourceIds"
      />
      <GlassButton size="sm" :loading="loading" data-testid="subject-source-load" @click="loadSourceIds">
        {{ t('knowledge.subjectSourceLoad') }}
      </GlassButton>
    </div>
    <div v-if="error" class="inline-error" data-testid="subject-source-error">{{ error }}</div>
    <template v-if="loadedKey">
      <a-empty v-if="!items.length" :description="t('knowledge.subjectSourceEmpty')" data-testid="subject-source-empty" />
      <a-list v-else :data-source="items" row-key="source_scope">
        <template #renderItem="{ item }">
          <a-list-item :data-testid="`subject-source-${item.source_scope}-${item.source_id}`">
            <a-list-item-meta
              :title="`${item.source_scope}: ${item.source_id}`"
              :description="item.subject_key"
            />
            <template #actions>
              <a-button
                size="small"
                danger
                data-testid="subject-source-remove"
                @click="removeItem(item)"
              >
                {{ t('knowledge.subjectSourceRemove') }}
              </a-button>
            </template>
          </a-list-item>
        </template>
      </a-list>
      <div class="source-add">
        <a-input
          v-model:value="newScope"
          size="small"
          :placeholder="t('knowledge.subjectSourceScopePh')"
          data-testid="subject-source-scope"
        />
        <a-input
          v-model:value="newId"
          size="small"
          :placeholder="t('knowledge.subjectSourceIdPh')"
          data-testid="subject-source-id"
          @press-enter="addItem"
        />
        <GlassButton
          size="sm"
          :loading="saving"
          :disabled="!newScope.trim() || !newId.trim()"
          data-testid="subject-source-bind"
          @click="addItem"
        >
          {{ t('knowledge.subjectSourceBind') }}
        </GlassButton>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import GlassButton from '@/components/GlassButton.vue'
import {
  addSubjectSourceIds,
  listSubjectSourceIds,
  removeSubjectSourceId,
} from '@/api/modules/knowledge'
import type { SubjectSourceIdItem } from '@/api/modules/knowledge'
import { extractApiDetail } from '@/utils/error'

const { t } = useI18n()
const subjectKey = ref('')
const loadedKey = ref('')
const items = ref<SubjectSourceIdItem[]>([])
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const newScope = ref('')
const newId = ref('')

async function loadSourceIds() {
  const key = subjectKey.value.trim()
  if (!key) return
  loading.value = true
  error.value = ''
  try {
    const res: any = await listSubjectSourceIds(key)
    items.value = res?.data?.items ?? []
    loadedKey.value = res?.data?.subject_key ?? key
  } catch (err: any) {
    items.value = []
    loadedKey.value = ''
    error.value = extractApiDetail(err) || t('knowledge.subjectSourceLoadError')
  } finally {
    loading.value = false
  }
}

async function addItem() {
  const scope = newScope.value.trim()
  const sourceId = newId.value.trim()
  if (!loadedKey.value || !scope || !sourceId) return
  saving.value = true
  error.value = ''
  try {
    await addSubjectSourceIds(loadedKey.value, [{ source_scope: scope, source_id: sourceId }])
    message.success(t('knowledge.subjectSourceBind'))
    newScope.value = ''
    newId.value = ''
    await loadSourceIds()
  } catch (err: any) {
    error.value = extractApiDetail(err) || t('knowledge.subjectSourceBindError')
  } finally {
    saving.value = false
  }
}

async function removeItem(item: SubjectSourceIdItem) {
  if (!loadedKey.value) return
  error.value = ''
  try {
    await removeSubjectSourceId(loadedKey.value, item.source_scope, item.source_id)
    message.success(t('knowledge.subjectSourceRemove'))
    await loadSourceIds()
  } catch (err: any) {
    error.value = extractApiDetail(err) || t('knowledge.subjectSourceBindError')
  }
}
</script>

<style scoped>
.subject-source-panel {
  margin-top: 16px;
}
.kb-review-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 12px;
}
.kb-review-title {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
  color: var(--nr-text-primary);
}
.source-lookup,
.source-add {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin: 8px 0;
}
.source-lookup :deep(input),
.source-add :deep(input) {
  min-width: 160px;
}
.inline-error {
  margin: 6px 0;
  color: var(--nr-error, #ef4444);
  font-size: 12px;
}
</style>
