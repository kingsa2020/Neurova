import { describe, it, expect, vi } from 'vitest'

const { apiPost } = vi.hoisted(() => ({ apiPost: vi.fn() }))

vi.mock('@/api', () => ({
  default: { get: vi.fn(), post: apiPost, put: vi.fn(), delete: vi.fn() },
  request: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
}))

import { desktopEmergencyStop, desktopEmergencyResume } from '../computer'

/**
 * 租户级紧急停止前后端契约（P2）：
 * 后端 `/v1/computer/desktop/emergency-stop|resume` 是 admin-only 全域停止，
 * 前端此前零消费（写面无读面）。这里钉死两个函数的实际路径与无参形态。
 */
describe('computer 模块——租户紧急停止契约', () => {
  it('desktopEmergencyStop 打 POST /computer/desktop/emergency-stop', () => {
    desktopEmergencyStop()
    expect(apiPost).toHaveBeenCalledWith('/computer/desktop/emergency-stop')
  })

  it('desktopEmergencyResume 打 POST /computer/desktop/emergency-resume', () => {
    desktopEmergencyResume()
    expect(apiPost).toHaveBeenCalledWith('/computer/desktop/emergency-resume')
  })
})
