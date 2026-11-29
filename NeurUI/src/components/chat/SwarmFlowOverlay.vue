<template>
  <div v-if="hasActivity" class="swarm-flow-overlay">
    <transition name="swarm-flow-pop">
      <section
        v-if="open"
        id="swarm-flow-popover"
        class="swarm-flow-popover"
        data-testid="swarm-flow-popover"
        :aria-label="t('swarmFlow.title')"
      >
        <button
          class="swarm-flow-close"
          type="button"
          data-testid="swarm-flow-close"
          :aria-label="t('swarmFlow.title')"
          @click="open = false"
        >
          <UiIcon name="x" :size="15" />
        </button>
        <SwarmFlowPanel :projection="projection" :loading="loading" />
      </section>
    </transition>

    <button
      class="swarm-flow-trigger"
      type="button"
      data-testid="swarm-flow-trigger"
      :title="t('swarmFlow.title')"
      :aria-label="t('swarmFlow.title')"
      :aria-expanded="open"
      aria-controls="swarm-flow-popover"
      @click="open = !open"
    >
      <UiIcon name="fork" :size="18" />
    </button>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import SwarmFlowPanel from '@/components/chat/SwarmFlowPanel.vue'
import UiIcon from '@/components/UiIcon.vue'
import type { SwarmGraphResult } from '@/types/swarmGraph'

const props = defineProps<{
  projection: SwarmGraphResult | null
  loading?: boolean
}>()

const { t } = useI18n()
const open = ref(false)
const hasActivity = computed(() => (props.projection?.nodes.length ?? 0) > 0)

watch(hasActivity, (active) => {
  if (!active) open.value = false
})
</script>

<style scoped>
.swarm-flow-overlay {
  position: absolute;
  left: 16px;
  bottom: calc(var(--nr-composer-h, 0px) + 16px);
  z-index: 93;
}

.swarm-flow-trigger,
.swarm-flow-close {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 0;
  border: 1px solid var(--nr-glass-border);
  color: var(--nr-text-secondary);
  background: rgba(var(--nr-glass-rgb), 0.12);
  backdrop-filter: blur(var(--nr-glass-blur)) saturate(180%);
  -webkit-backdrop-filter: blur(var(--nr-glass-blur)) saturate(180%);
  box-shadow:
    inset 0 1px 0 var(--nr-glass-specular-top),
    var(--nr-shadow-sm);
  cursor: pointer;
  transition: transform 0.18s ease, background 0.18s ease, border-color 0.18s ease, color 0.18s ease;
}

.swarm-flow-trigger {
  width: 38px;
  height: 38px;
  border-radius: 50%;
}

.swarm-flow-trigger:hover,
.swarm-flow-close:hover {
  transform: translateY(-1px);
  color: var(--nr-text-primary);
  background: rgba(var(--nr-glass-rgb), 0.2);
  border-color: var(--nr-glass-border-hover);
}

.swarm-flow-trigger:active,
.swarm-flow-close:active {
  transform: scale(0.94);
}

.swarm-flow-popover {
  position: absolute;
  left: 0;
  bottom: 50px;
  width: min(560px, calc(100vw - 32px));
  max-height: min(70vh, 640px);
  overflow: auto;
  padding: 12px;
  border: 1px solid var(--nr-glass-border);
  border-radius: 14px;
  background: color-mix(in srgb, var(--nr-bg-elevated) 94%, transparent);
  box-shadow:
    inset 0 1px 0 var(--nr-glass-specular-top),
    var(--nr-shadow-lg);
  backdrop-filter: blur(var(--nr-glass-blur)) saturate(180%);
  -webkit-backdrop-filter: blur(var(--nr-glass-blur)) saturate(180%);
}

.swarm-flow-close {
  position: absolute;
  top: 8px;
  right: 8px;
  z-index: 2;
  width: 28px;
  height: 28px;
  border-radius: 50%;
}

.swarm-flow-popover :deep(.swarm-flow-head) {
  padding-right: 32px;
}

.swarm-flow-pop-enter-active,
.swarm-flow-pop-leave-active {
  transition: opacity 0.18s ease, transform 0.18s ease;
}

.swarm-flow-pop-enter-from,
.swarm-flow-pop-leave-to {
  opacity: 0;
  transform: translateY(8px) scale(0.97);
}
</style>
