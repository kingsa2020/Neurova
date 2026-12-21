/**
 * UO-9：本体关系视图的纯函数构图（现有 GraphWorkbench 的视图选项，不另造图）。
 *
 * 输入是 `/knowledge-graph/{agentId}/studio` 返回的 `schema.terms`（本体术语投影）：
 * - `concept` / `property` 术语成为节点卡片；
 * - `relation` 术语按定义域 × 值域（优先 `range_terms_effective`，含 `range_kinds`
 *   展开）变成**有向边**（定义域 → 值域），关系标签取 `label` 缺省退 `term_id`；
 * - 画不出来的链接（端点未登记 / 关系缺定义域 / 关系缺值域）不落边，改计入相关
 *   节点卡片的 `hiddenLinks`；两端都没有节点的计入 `undrawnRelations`；
 * - 排序确定：节点按 term_id，边按 (source, target, relationId)，同输入顺序无关。
 */

export interface OntologyViewTerm {
  term_id: string
  kind?: string | null
  label?: string | null
  parent_term_id?: string | null
  domain_terms?: string[] | null
  range_terms?: string[] | null
  range_terms_effective?: string[] | null
  cardinality?: number | null
  symmetric?: boolean | null
  inverse_of?: string | null
  deprecated?: boolean | null
}

export interface OntologyViewNode {
  /** 统一节点 id：`term:<term_id>`（与实例图节点 id 空间隔离，避免串图） */
  id: string
  termId: string
  label: string
  type: string
  /** 不可见（未绘制）链接计数：端点未登记/缺定义域/缺值域等画不出的关系 */
  hiddenLinks: number
}

export interface OntologyViewEdge {
  id: string
  source: string
  target: string
  relationId: string
  relation: string
  directed: true
  cardinality: number | null
  symmetric: boolean
  deprecated: boolean
}

export interface OntologyGraphView {
  nodes: OntologyViewNode[]
  edges: OntologyViewEdge[]
  hiddenLinksByNode: Record<string, number>
  undrawnRelations: number
  relationCount: number
  nodeCount: number
}

export function ontologyNodeId(termId: string): string {
  return `term:${termId}`
}

function uniqueStrings(values: unknown): string[] {
  if (!Array.isArray(values)) return []
  const seen = new Set<string>()
  const out: string[] = []
  for (const value of values) {
    const text = typeof value === 'string' ? value.trim() : ''
    if (!text || seen.has(text)) continue
    seen.add(text)
    out.push(text)
  }
  return out
}

function effectiveRanges(term: OntologyViewTerm): string[] {
  const effective = uniqueStrings(term.range_terms_effective)
  if (effective.length) return effective
  return uniqueStrings(term.range_terms)
}

export function buildOntologyGraphView(terms: OntologyViewTerm[]): OntologyGraphView {
  const nodeByTerm = new Map<string, OntologyViewNode>()
  for (const term of terms ?? []) {
    const termId = String(term?.term_id ?? '').trim()
    const kind = String(term?.kind ?? '').trim()
    if (!termId || (kind !== 'concept' && kind !== 'property')) continue
    if (nodeByTerm.has(termId)) continue
    const label = String(term?.label ?? '').trim() || termId
    nodeByTerm.set(termId, {
      id: ontologyNodeId(termId),
      termId,
      label,
      type: kind,
      hiddenLinks: 0,
    })
  }

  const relations = (terms ?? [])
    .filter((term) => String(term?.kind ?? '').trim() === 'relation'
      && String(term?.term_id ?? '').trim())
    .slice()
    .sort((a, b) => String(a.term_id).localeCompare(String(b.term_id)))

  const edges: OntologyViewEdge[] = []
  const edgeSeen = new Set<string>()
  let undrawnRelations = 0

  const addHidden = (termId: string) => {
    const node = nodeByTerm.get(termId)
    if (node) node.hiddenLinks += 1
    return Boolean(node)
  }

  for (const relation of relations) {
    const relationId = String(relation.term_id).trim()
    const relationLabel = String(relation.label ?? '').trim() || relationId
    const domains = uniqueStrings(relation.domain_terms)
    const ranges = effectiveRanges(relation)

    if (!domains.length && !ranges.length) {
      undrawnRelations += 1
      continue
    }
    if (!domains.length) {
      let attributed = false
      for (const range of ranges) {
        if (addHidden(range)) attributed = true
      }
      if (!attributed) undrawnRelations += 1
      continue
    }
    if (!ranges.length) {
      let attributed = false
      for (const domain of domains) {
        if (addHidden(domain)) attributed = true
      }
      if (!attributed) undrawnRelations += 1
      continue
    }
    for (const domain of domains) {
      const domainNode = nodeByTerm.get(domain)
      for (const range of ranges) {
        const rangeNode = nodeByTerm.get(range)
        if (domainNode && rangeNode) {
          const source = domainNode.id
          const target = rangeNode.id
          const edgeId = `rel:${relationId}:${source}->${target}`
          if (edgeSeen.has(edgeId)) continue
          edgeSeen.add(edgeId)
          edges.push({
            id: edgeId,
            source,
            target,
            relationId,
            relation: relationLabel,
            directed: true,
            cardinality: relation.cardinality ?? null,
            symmetric: Boolean(relation.symmetric),
            deprecated: Boolean(relation.deprecated),
          })
          continue
        }
        let attributed = false
        if (domainNode) attributed = addHidden(domain) || attributed
        if (rangeNode) attributed = addHidden(range) || attributed
        if (!attributed) undrawnRelations += 1
      }
    }
  }

  const nodes = Array.from(nodeByTerm.values())
    .sort((a, b) => a.termId.localeCompare(b.termId))
  edges.sort((a, b) => a.source.localeCompare(b.source)
    || a.target.localeCompare(b.target)
    || a.relationId.localeCompare(b.relationId))

  const hiddenLinksByNode: Record<string, number> = {}
  for (const node of nodes) hiddenLinksByNode[node.id] = node.hiddenLinks

  return {
    nodes,
    edges,
    hiddenLinksByNode,
    undrawnRelations,
    relationCount: relations.length,
    nodeCount: nodes.length,
  }
}
