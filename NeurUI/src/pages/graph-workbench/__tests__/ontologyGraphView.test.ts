/**
 * UO-9 纯函数构图判据：本体关系页 → 有向边 + 不可见链接计数。
 *
 * 输入是 `/knowledge-graph/{agentId}/studio` 的 `schema.terms`（本体术语投影）：
 * - `concept` / `property` 术语成为节点；
 * - `relation` 术语按 domain_terms × range_terms_effective（或 range_terms）变成
 *   **有向边**（定义域 → 值域），边标签为关系标签/term_id；
 * - 端点未登记、关系缺定义域或值域等画不出来的链接不落边，改为计入相关节点卡片的
 *   `hiddenLinks` 计数（两端都无节点时记入 `undrawnRelations`）；
 * - 输出排序确定（同输入不同顺序得到相同结果）。
 */
import { describe, it, expect } from 'vitest'
import {
  buildOntologyGraphView,
  ontologyNodeId,
  type OntologyViewTerm,
} from '@/pages/graph-workbench/ontologyGraphView'

const terms: OntologyViewTerm[] = [
  { term_id: 'Order', kind: 'concept', label: '订单' },
  { term_id: 'OrderLine', kind: 'concept', label: '订单明细' },
  { term_id: 'amount', kind: 'property', label: '金额', range_terms: [] },
  {
    term_id: 'hasItem',
    kind: 'relation',
    label: '有明细',
    domain_terms: ['Order'],
    range_terms: ['OrderLine'],
    cardinality: 1,
    symmetric: false,
  },
  {
    term_id: 'hasMissingRange',
    kind: 'relation',
    label: '悬空值域',
    domain_terms: ['Order'],
    range_terms: ['Ghost'],
  },
  {
    term_id: 'missingDomain',
    kind: 'relation',
    label: '悬空定义域',
    domain_terms: ['GhostDomain'],
    range_terms: ['Order'],
  },
  {
    term_id: 'noRange',
    kind: 'relation',
    label: '无值域',
    domain_terms: ['Order'],
    range_terms: [],
  },
  {
    term_id: 'noDomain',
    kind: 'relation',
    label: '无定义域',
    domain_terms: [],
    range_terms: ['Order'],
  },
  {
    term_id: 'nowhere',
    kind: 'relation',
    label: '无两端',
    domain_terms: [],
    range_terms: [],
  },
]

describe('buildOntologyGraphView — 关系页 → 有向边', () => {
  it('概念/属性成为节点，关系不成为节点', () => {
    const view = buildOntologyGraphView(terms)
    expect(view.nodeCount).toBe(3)
    expect(view.relationCount).toBe(6)
    expect(view.nodes.map((n) => n.termId).sort()).toEqual(['Order', 'OrderLine', 'amount'])
    expect(view.nodes.every((n) => n.id === ontologyNodeId(n.termId))).toBe(true)
    expect(view.nodes.find((n) => n.termId === 'Order')?.label).toBe('订单')
    expect(view.nodes.find((n) => n.termId === 'amount')?.type).toBe('property')
  })

  it('关系按定义域 → 值域生成有向边并携带标签/基数/对称标记', () => {
    const view = buildOntologyGraphView(terms)
    const edge = view.edges.find((e) => e.relationId === 'hasItem')
    expect(edge).toBeDefined()
    expect(edge!.source).toBe(ontologyNodeId('Order'))
    expect(edge!.target).toBe(ontologyNodeId('OrderLine'))
    expect(edge!.relation).toBe('有明细')
    expect(edge!.directed).toBe(true)
    expect(edge!.cardinality).toBe(1)
    expect(edge!.symmetric).toBe(false)
  })

  it('range_terms_effective 优先于声明的 range_terms（range_kinds 展开）', () => {
    const view = buildOntologyGraphView([
      { term_id: 'A', kind: 'concept' },
      { term_id: 'B', kind: 'concept' },
      { term_id: 'C', kind: 'concept' },
      {
        term_id: 'rel',
        kind: 'relation',
        domain_terms: ['A'],
        range_terms: [],
        range_terms_effective: ['B', 'C'],
      },
    ])
    expect(view.edges.map((e) => `${e.source}->${e.target}`).sort()).toEqual([
      'term:A->term:B',
      'term:A->term:C',
    ])
  })

  it('多定义域 × 多值域展开且去重，输出顺序确定', () => {
    const view = buildOntologyGraphView([
      { term_id: 'A', kind: 'concept' },
      { term_id: 'B', kind: 'concept' },
      { term_id: 'C', kind: 'concept' },
      {
        term_id: 'rel',
        kind: 'relation',
        domain_terms: ['A', 'B', 'A'],
        range_terms: ['C', 'C'],
      },
    ])
    expect(view.edges.map((e) => `${e.source}->${e.target}`).sort()).toEqual([
      'term:A->term:C',
      'term:B->term:C',
    ])
    const shuffled = buildOntologyGraphView([...terms].reverse())
    expect(shuffled).toEqual(buildOntologyGraphView(terms))
  })
})

describe('buildOntologyGraphView — 卡片不可见链接计数', () => {
  it('端点缺失/关系缺域或值域的链接不落边而计入节点 hiddenLinks', () => {
    const view = buildOntologyGraphView(terms)
    const byTerm = new Map(view.nodes.map((n) => [n.termId, n]))
    // Order：悬空值域 + 悬空定义域(值域为 Order) + 无值域 + 无定义域
    expect(byTerm.get('Order')!.hiddenLinks).toBe(4)
    expect(byTerm.get('OrderLine')!.hiddenLinks).toBe(0)
    expect(byTerm.get('amount')!.hiddenLinks).toBe(0)
    // 仅无两端的 nowhere 画不出任何边且两端无节点
    expect(view.undrawnRelations).toBe(1)
    expect(view.hiddenLinksByNode[ontologyNodeId('Order')]).toBe(4)
    // 所有 key 都能落到节点上
    expect(Object.keys(view.hiddenLinksByNode).sort()).toEqual(
      view.nodes.map((n) => n.id).sort(),
    )
  })

  it('两端均未登记的链接计入 undrawnRelations', () => {
    const view = buildOntologyGraphView([
      { term_id: 'A', kind: 'concept' },
      {
        term_id: 'rel',
        kind: 'relation',
        domain_terms: ['GhostDomain'],
        range_terms: ['GhostRange'],
      },
    ])
    expect(view.edges).toEqual([])
    expect(view.undrawnRelations).toBe(1)
    expect(view.nodes.find((n) => n.termId === 'A')!.hiddenLinks).toBe(0)
  })

  it('同一条关系的同一端点对只成一条边（不重复计数）', () => {
    const view = buildOntologyGraphView([
      { term_id: 'A', kind: 'concept' },
      { term_id: 'B', kind: 'concept' },
      { term_id: 'rel', kind: 'relation', domain_terms: ['A', 'A'], range_terms: ['B', 'B'] },
    ])
    expect(view.edges).toHaveLength(1)
    expect(view.nodes.every((n) => n.hiddenLinks === 0)).toBe(true)
  })

  it('空术语表返回空视图且计数归零', () => {
    const view = buildOntologyGraphView([])
    expect(view).toEqual({
      nodes: [],
      edges: [],
      hiddenLinksByNode: {},
      undrawnRelations: 0,
      relationCount: 0,
      nodeCount: 0,
    })
  })
})
