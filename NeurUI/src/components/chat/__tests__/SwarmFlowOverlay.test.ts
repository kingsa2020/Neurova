import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import type { SwarmGraphNode, SwarmGraphResult } from '@/types/swarmGraph'
import SwarmFlowOverlay from '../SwarmFlowOverlay.vue'

function runNode(id: string): SwarmGraphNode {
  return {
    id,
    nodeType: 'run',
    run_id: `run-${id}`,
    member_name: id,
    kind: 'internal',
    executor_tool: '',
    status: 'completed',
    depth: 1,
    team_id: 'team-1',
    started_at: 1000,
    finished_at: 1100,
    duration_ms: 100,
    error_type: '',
    level: '',
    decision: '',
    decided_by: '',
    request_id: '',
    candidate_id: '',
    artifact_keys: [],
    base_revision: 0,
    note: '',
  }
}

function projection(ids: string[]): SwarmGraphResult {
  return {
    parent_session_id: 'session-1',
    nodes: ids.map(runNode),
    edges: [],
    meta: {
      revision: 1,
      generated_at: 1,
      truncated: false,
      candidates_incomplete: false,
      counts: { nodes: ids.length, edges: 0 },
    },
  }
}

function mountOverlay(initial: SwarmGraphResult | null, loading = false) {
  const i18n = createI18n({
    legacy: false,
    locale: 'zh-CN',
    messages: { 'zh-CN': { swarmFlow: { title: '协作拓扑' } } },
  })
  return mount(SwarmFlowOverlay, {
    props: { projection: initial, loading },
    global: {
      plugins: [i18n],
      stubs: {
        SwarmFlowPanel: {
          props: ['projection', 'loading'],
          template: '<div data-testid="swarm-flow-stub">{{ projection?.nodes?.length ?? 0 }} nodes</div>',
        },
      },
    },
  })
}

describe('SwarmFlowOverlay', () => {
  it('无拓扑节点时不显示浮动入口', () => {
    const wrapper = mountOverlay(null)

    expect(wrapper.find('[data-testid="swarm-flow-trigger"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="swarm-flow-popover"]').exists()).toBe(false)
  })

  it('空投影与仅加载状态不显示浮动入口', () => {
    const empty = mountOverlay(projection([]))
    const loading = mountOverlay(null, true)

    expect(empty.find('[data-testid="swarm-flow-trigger"]').exists()).toBe(false)
    expect(loading.find('[data-testid="swarm-flow-trigger"]').exists()).toBe(false)
  })

  it('有拓扑节点时显示浮动入口，点击展开并传递投影', async () => {
    const graph = projection(['swarm-a'])
    const wrapper = mountOverlay(graph)
    const trigger = wrapper.get('[data-testid="swarm-flow-trigger"]')

    expect(trigger.attributes('aria-label')).toBe('协作拓扑')
    expect(trigger.attributes('aria-expanded')).toBe('false')
    expect(wrapper.find('[data-testid="swarm-flow-popover"]').exists()).toBe(false)

    await trigger.trigger('click')

    expect(trigger.attributes('aria-expanded')).toBe('true')
    expect(wrapper.get('[data-testid="swarm-flow-popover"]').text()).toContain('1 nodes')
  })

  it('再次点击浮动入口收起拓扑', async () => {
    const wrapper = mountOverlay(projection(['swarm-a']))
    const trigger = wrapper.get('[data-testid="swarm-flow-trigger"]')

    await trigger.trigger('click')
    await trigger.trigger('click')

    expect(trigger.attributes('aria-expanded')).toBe('false')
    expect(wrapper.find('[data-testid="swarm-flow-popover"]').exists()).toBe(false)
  })

  it('点击关闭按钮收起拓扑', async () => {
    const wrapper = mountOverlay(projection(['swarm-a']))
    await wrapper.get('[data-testid="swarm-flow-trigger"]').trigger('click')

    await wrapper.get('[data-testid="swarm-flow-close"]').trigger('click')

    expect(wrapper.find('[data-testid="swarm-flow-popover"]').exists()).toBe(false)
  })

  it('投影清空时隐藏入口并重置展开状态', async () => {
    const wrapper = mountOverlay(projection(['swarm-a']))
    await wrapper.get('[data-testid="swarm-flow-trigger"]').trigger('click')

    await wrapper.setProps({ projection: projection([]) })

    expect(wrapper.find('[data-testid="swarm-flow-trigger"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="swarm-flow-popover"]').exists()).toBe(false)

    await wrapper.setProps({ projection: projection(['swarm-b']) })

    expect(wrapper.get('[data-testid="swarm-flow-trigger"]').attributes('aria-expanded')).toBe('false')
    expect(wrapper.find('[data-testid="swarm-flow-popover"]').exists()).toBe(false)
  })
})
