<template>
  <div class="nr-citation-feedback" data-testid="message-citation-feedback">
    <span class="nr-citation-feedback-title">{{ t('chat.citationsTitle', { n: citationIds.length }) }}</span>
    <div class="nr-citation-list">
      <div v-for="citationId in citationIds" :key="citationId" class="nr-citation-row">
        <code class="nr-citation-id" :title="citationId">{{ citationId }}</code>
        <div class="nr-citation-actions">
          <button
            class="nr-citation-btn"
            :class="{ 'nr-citation-btn--active': feedbackState[citationId] === 'success' }"
            :title="t('chat.citationUseful')"
            :disabled="pending[citationId] === true"
            :data-testid="`citation-success-${citationId}`"
            @click="rateCitation(citationId, 'success')"
          ><UiIcon name="like" :size="13" /></button>
          <button
            class="nr-citation-btn nr-citation-btn--negative"
            :class="{ 'nr-citation-btn--active-negative': feedbackState[citationId] === 'failure' }"
            :title="t('chat.citationUseless')"
            :disabled="pending[citationId] === true"
            :data-testid="`citation-failure-${citationId}`"
            @click="rateCitation(citationId, 'failure')"
          ><UiIcon name="dislike" :size="13" /></button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * UO-6 逐引用结果反馈（回答带知识引用 id 时显示）。
 *
 * 只调 `/knowledge/feedback` 的 citations 写面：每个引用结果单独写既有采纳三态
 * （success/failure；后端按 fact 优先、item 兜底推断层），与整轮点赞/点踩
 * （/console/chat/feedback）分开，避免同一轮双写。回执 recorded=false（如
 * not_found_or_forbidden）如实回滚并提示，不谎报成功。
 */
import { reactive } from 'vue'
import { useI18n } from 'vue-i18n'
import UiIcon from '@/components/UiIcon.vue'
import { submitKnowledgeFeedback } from '@/api/modules/knowledge'
import { uiMessage } from '@/utils/message'

defineProps<{
  citationIds: string[]
}>()

const { t } = useI18n()
const feedbackState = reactive<Record<string, 'success' | 'failure' | undefined>>({})
const pending = reactive<Record<string, boolean>>({})

async function rateCitation(citationId: string, outcome: 'success' | 'failure'): Promise<void> {
  if (pending[citationId]) return
  const previous = feedbackState[citationId]
  feedbackState[citationId] = outcome
  pending[citationId] = true
  try {
    const res: any = await submitKnowledgeFeedback({
      citations: [citationId],
      outcome,
    })
    const payload = res?.data ?? res
    const receipt = Array.isArray(payload?.results)
      ? payload.results.find((row: any) => row?.id === citationId)
      : undefined
    if (!receipt?.recorded) {
      feedbackState[citationId] = previous
      uiMessage.error(t('chat.citationFeedbackRejected'))
      return
    }
    uiMessage.success(t('chat.citationFeedbackSaved'))
  } catch {
    feedbackState[citationId] = previous
    uiMessage.error(t('chat.citationFeedbackFailed'))
  } finally {
    delete pending[citationId]
  }
}
</script>

<style scoped>
.nr-citation-feedback {
  margin-top: 8px;
  border-radius: 10px;
  border: 1px solid var(--nr-border, rgba(129, 140, 248, 0.22));
  background: var(--nr-bg-glass, rgba(20, 24, 44, 0.55));
  backdrop-filter: blur(8px);
  overflow: hidden;
  font-size: 12px;
}

.nr-citation-feedback-title {
  display: block;
  padding: 6px 10px;
  font-weight: 600;
  color: var(--nr-text-secondary, rgba(226, 232, 240, 0.75));
  border-bottom: 1px solid var(--nr-border, rgba(129, 140, 248, 0.14));
}

.nr-citation-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 5px 10px;
}

.nr-citation-row + .nr-citation-row {
  border-top: 1px solid rgba(129, 140, 248, 0.08);
}

.nr-citation-id {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--nr-text-tertiary, rgba(148, 163, 184, 0.75));
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 11px;
}

.nr-citation-actions {
  display: flex;
  gap: 4px;
  flex: none;
}

.nr-citation-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  border-radius: 7px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--nr-text-tertiary, rgba(148, 163, 184, 0.8));
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
}

.nr-citation-btn:hover:not(:disabled) {
  background: var(--nr-glass-bg-active, rgba(129, 140, 248, 0.12));
  color: var(--nr-text-primary, rgba(241, 245, 249, 0.92));
}

.nr-citation-btn:disabled {
  opacity: 0.55;
  cursor: default;
}

.nr-citation-btn--active {
  color: var(--nr-primary, #818cf8);
  background: var(--nr-primary-soft, rgba(129, 140, 248, 0.14));
}

.nr-citation-btn--active-negative {
  color: var(--nr-error);
  background: var(--nr-error-soft-bg);
}
</style>
