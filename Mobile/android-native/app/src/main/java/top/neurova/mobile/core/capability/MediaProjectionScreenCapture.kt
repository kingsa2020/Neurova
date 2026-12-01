package top.neurova.mobile.core.capability

import android.content.Context
import android.graphics.Bitmap
import android.graphics.PixelFormat
import android.hardware.display.DisplayManager
import android.media.Image
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import androidx.activity.result.ActivityResultLauncher
import java.nio.ByteBuffer

/**
 * V2 截图兜底的真机采集器（2026-12-01 Mika 对照计划卡 V2）：
 * MediaProjection 截屏（需用户在系统弹窗授权一次），ImageReader 同步取帧。
 *
 * 纪律：
 * - 授权前/未启动时 capture() 返回 null（诚实失败面，不抛异常冒充有图）；
 * - 截屏内容是全屏敏感信息——回执走既有 device:result 通道，
 *   后端多模态模型读图（截屏感知不落端上 OCR，无第二套解析体系）；
 * - release() 后 capture() 不得再返回数据（投影已停，ImageReader 收不到新帧）。
 */
class MediaProjectionScreenCapture(private val context: Context) :
    ScreenExecutors.ScreenCaptureProvider {

    @Volatile
    private var projection: MediaProjection? = null

    /**
     * 用户弹窗授权入口：Activity 侧注册 launcher 后调用；
     * 授权一次后 MediaProjection 长期有效，直到 release()。
     */
    fun requestPermission(launcher: ActivityResultLauncher<android.content.Intent>) {
        val manager = context.getSystemService(Context.MEDIA_PROJECTION_SERVICE)
            as? MediaProjectionManager ?: return
        launcher.launch(manager.createScreenCaptureIntent())
    }

    /** onActivityResult 授予后调用；之后 capture() 可用 */
    fun start(resultCode: Int, data: android.content.Intent) {
        val manager = context.getSystemService(Context.MEDIA_PROJECTION_SERVICE)
            as? MediaProjectionManager ?: return
        projection = manager.getMediaProjection(resultCode, data)
    }

    override fun capture(): ByteArray? {
        val projection = projection ?: return null
        val metrics = context.resources.displayMetrics
        val reader = ImageReader.newInstance(
            metrics.widthPixels.coerceAtLeast(1),
            metrics.heightPixels.coerceAtLeast(1),
            PixelFormat.RGBA_8888,
            2,
        )
        try {
            val display = projection.createVirtualDisplay(
                "NeurovaScreenCapture",
                metrics.widthPixels,
                metrics.heightPixels,
                metrics.densityDpi,
                DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR,
                reader.surface,
                null,  // callback
                null,  // handler
            )
            display
            val image = reader.acquireLatestImage() ?: return null
            try {
                return image.toJpegBytes()
            } finally {
                image.close()
            }
        } catch (e: Exception) {
            return null
        } finally {
            reader.close()
        }
    }

    fun release() {
        projection?.stop()
        projection = null
    }

    private fun Image.toJpegBytes(): ByteArray {
        val plane = planes[0]
        val buffer: ByteBuffer = plane.buffer
        val pixelStride = plane.pixelStride
        val rowStride = plane.rowStride
        val rowPadding = rowStride - pixelStride * width
        val bitmap = Bitmap.createBitmap(
            width + rowPadding / pixelStride,
            height,
            Bitmap.Config.ARGB_8888,
        )
        bitmap.copyPixelsFromBuffer(buffer)
        val stream = java.io.ByteArrayOutputStream()
        bitmap.compress(Bitmap.CompressFormat.JPEG, 85, stream)
        bitmap.recycle()
        return stream.toByteArray()
    }
}