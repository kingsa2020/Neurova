package top.neurova.mobile.core.capability

/**
 * 设备操作资源独占调度（2026-12-01 Mika 对照计划卡 V3）：
 *
 * 屏幕操作（read/write 屏）独占系统级单座位——与 Mika 的手机座位（1–3 个）
 * 同形态，防止多任务并发操作同一块屏造成竞态与动作错乱。
 *
 * 纪律：
 * - acquire 只能成功一次同一资源；同 task 重复获取幂等；
 * - 执行成功后按 taskId 释放座位；失败回执同样释放（executeNow 内 finally 语义
 *   由派发器保证——scheduler 只管座位，不管生命周期）；
 * - 座位键 = resource 名（当前只有 "screen"，未来 focus/settings 可并行分座）。
 */
class ResourceScheduler(
    private val maxSeats: Int = DEFAULT_MAX_SEATS,
) {
    /** resource 名 → 占用它的 taskId（座位表） */
    private val seats = mutableMapOf<String, String>()

    /**
     * 占用座位。已被任何 task 占用时拒绝；
     * 同一 task 对同一资源重复获取幂等成功。
     */
    fun acquire(taskId: String, resource: String = DEFAULT_RESOURCE): Boolean {
        if (taskId.isBlank() || resource.isBlank()) return false
        seats[resource]?.let { heldBy ->
            return heldBy == taskId
        }
        if (seats.size >= maxSeats) return false
        seats[resource] = taskId
        return true
    }

    /** 释放座位；未知 task 不影响他人座位 */
    fun release(taskId: String, resource: String = DEFAULT_RESOURCE) {
        if (seats[resource] == taskId) seats.remove(resource)
    }

    /** 资源是否被占（任意 task） */
    fun isHeld(resource: String = DEFAULT_RESOURCE): Boolean = seats.containsKey(resource)

    /** 当前占用者；未占用返回 null */
    fun holderOf(resource: String = DEFAULT_RESOURCE): String? = seats[resource]

    companion object {
        const val DEFAULT_RESOURCE = "screen"
        const val DEFAULT_MAX_SEATS = 1
    }
}