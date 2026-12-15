import { beforeEach, describe, expect, it, vi } from 'vitest'

const { get } = vi.hoisted(() => ({ get: vi.fn() }))

vi.mock('@/api', () => ({
  default: { get },
}))

import { listCqMatrix } from '../ontology'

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
