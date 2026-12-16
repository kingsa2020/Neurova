import { beforeEach, describe, expect, it, vi } from 'vitest'

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }))

vi.mock('@/api', () => ({
  default: { get, post },
}))

import { getOntologyTermDerived, listCqMatrix, runOntologySparql } from '../ontology'

describe('listCqMatrix', () => {
  beforeEach(() => {
    get.mockReset()
    get.mockResolvedValue({ data: { code: 0, data: { items: [] } } })
  })

  it('默认请求 accuracy，读数面不再是恒 unevidenced', async () => {
    await listCqMatrix()

    expect(get).toHaveBeenCalledWith('/knowledge/ontology/cq-matrix?with_accuracy=true')
  })

  it('显式关闭时仍可只要名册', async () => {
    await listCqMatrix(false)

    expect(get).toHaveBeenCalledWith('/knowledge/ontology/cq-matrix?with_accuracy=false')
  })
})

describe('AK 批读面 API', () => {
  beforeEach(() => {
    get.mockReset()
    post.mockReset()
    get.mockResolvedValue({ data: { code: 0, data: {} } })
    post.mockResolvedValue({ data: { code: 0, data: {} } })
  })

  it('getOntologyTermDerived 路径含编码后的 term_id', async () => {
    await getOntologyTermDerived('Risk Order/x')
    expect(get).toHaveBeenCalledWith('/knowledge/ontology/terms/Risk%20Order%2Fx/derived')
  })

  it('runOntologySparql 请求体保持 {query}（诊断字段由后端默认返回）', async () => {
    await runOntologySparql('SELECT ?s WHERE { ?s ?p ?o } LIMIT 1')
    expect(post).toHaveBeenCalledWith('/knowledge/ontology/sparql', {
      query: 'SELECT ?s WHERE { ?s ?p ?o } LIMIT 1',
    })
  })
})
