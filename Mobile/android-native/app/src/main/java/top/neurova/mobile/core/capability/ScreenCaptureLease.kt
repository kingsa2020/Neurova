package top.neurova.mobile.core.capability

/**
 * 截屏资源租约（NEW-MOB-1）：同一时刻只持有一对 VirtualDisplay/ImageReader。
 *
 * 纯生命周期逻辑无框架依赖（JVM 单测覆盖）；安装新资源前释放旧资源，release()
 * 同时释放两者且幂等，防止每次 capture 新建资源后泄漏图形句柄。
 */
internal class ScreenCaptureLease<TDisplay : Any, TReader : Any>(
    private val releaseDisplay: (TDisplay) -> Unit,
    private val releaseReader: (TReader) -> Unit,
) {
    private var display: TDisplay? = null
    private var reader: TReader? = null

    @Synchronized
    fun install(display: TDisplay, reader: TReader) {
        releaseLocked()
        this.display = display
        this.reader = reader
    }

    @Synchronized
    fun currentReader(): TReader? = reader

    @Synchronized
    fun release() {
        releaseLocked()
    }

    private fun releaseLocked() {
        val oldDisplay = display
        val oldReader = reader
        display = null
        reader = null
        oldDisplay?.let { runCatching { releaseDisplay(it) } }
        oldReader?.let { runCatching { releaseReader(it) } }
    }
}
