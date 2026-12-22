import { describe, it, expect, vi, beforeEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'
import { useNotificationStore } from '@/stores/notifications'

vi.mock('@/api/modules/notifications', () => ({
  getNotifications: vi.fn(),
  getUnreadCount: vi.fn(),
  markRead: vi.fn(),
  markAllRead: vi.fn(),
  deleteNotification: vi.fn(),
}))

import { getNotifications, getUnreadCount, markRead, markAllRead, deleteNotification } from '@/api/modules/notifications'

describe('useNotificationStore', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('starts with empty state', () => {
    const store = useNotificationStore()
    expect(store.notifications).toEqual([])
    expect(store.unreadTotal).toBe(0)
    expect(store.hasUnread).toBe(false)
  })

  it('fetchNotifications loads items', async () => {
    vi.mocked(getNotifications).mockResolvedValue({
      data: { items: [{ id: '1', title: 'Test', read: false }], total: 1 },
    } as any)

    const store = useNotificationStore()
    await store.fetchNotifications()

    expect(store.notifications).toHaveLength(1)
    expect(store.total).toBe(1)
    expect(store.loading).toBe(false)
  })

  it('fetchNotifications 翻页发 limit/offset（P1-13：后端不认 page/size）', async () => {
    vi.mocked(getNotifications).mockResolvedValue({
      data: { items: [], total: 0 },
    } as any)

    const store = useNotificationStore()
    await store.fetchNotifications(1)
    expect(vi.mocked(getNotifications)).toHaveBeenLastCalledWith({ limit: 20, offset: 0 })

    await store.fetchNotifications(3)
    expect(vi.mocked(getNotifications)).toHaveBeenLastCalledWith({ limit: 20, offset: 40 })
  })

  it('fetchUnreadCount updates badge', async () => {
    vi.mocked(getUnreadCount).mockResolvedValue({
      data: { total: 5, unread_count: 5 },
    } as any)

    const store = useNotificationStore()
    await store.fetchUnreadCount()

    expect(store.unreadTotal).toBe(5)
    expect(store.hasUnread).toBe(true)
  })

  it('markAsRead updates notification and badge', async () => {
    vi.mocked(markRead).mockResolvedValue({} as any)
    vi.mocked(getUnreadCount).mockResolvedValue({
      data: { total: 4, unread_count: 4 },
    } as any)

    const store = useNotificationStore()
    store.notifications = [{ id: '1', title: 'Test', read: false }] as any

    await store.markAsRead('1')

    expect(store.notifications[0].read).toBe(true)
  })

  it('markAllAsRead clears all unread', async () => {
    vi.mocked(markAllRead).mockResolvedValue({} as any)

    const store = useNotificationStore()
    store.notifications = [
      { id: '1', title: 'A', read: false },
      { id: '2', title: 'B', read: false },
    ] as any

    await store.markAllAsRead()

    expect(store.notifications.every((n) => n.read)).toBe(true)
    expect(store.unreadCounts.total).toBe(0)
  })

  it('remove deletes notification', async () => {
    vi.mocked(deleteNotification).mockResolvedValue({} as any)
    vi.mocked(getUnreadCount).mockResolvedValue({
      data: { total: 0, unread_count: 0 },
    } as any)

    const store = useNotificationStore()
    store.notifications = [
      { id: '1', title: 'A', read: false },
      { id: '2', title: 'B', read: false },
    ] as any

    await store.remove('1')

    expect(store.notifications).toHaveLength(1)
    expect(store.notifications[0].id).toBe('2')
  })
})

describe('useNotificationStore 失败诚实面（§4.7 F-26）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('markAllAsRead 失败返回 false 且不改本地已读态', async () => {
    vi.mocked(markAllRead).mockRejectedValueOnce(new Error('500'))
    const store = useNotificationStore()
    store.notifications = [{ id: '1', title: 'A', read: false }] as any
    const ok = await store.markAllAsRead()
    expect(ok).toBe(false)
    expect(store.notifications[0].read).toBe(false)
  })

  it('remove 失败返回 false 且不删本地项', async () => {
    vi.mocked(deleteNotification).mockRejectedValueOnce(new Error('500'))
    const store = useNotificationStore()
    store.notifications = [{ id: '1', title: 'A', read: false }] as any
    const ok = await store.remove('1')
    expect(ok).toBe(false)
    expect(store.notifications).toHaveLength(1)
  })
})
