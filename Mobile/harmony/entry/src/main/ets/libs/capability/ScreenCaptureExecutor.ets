/**
 * 截屏上报执行器（2026-12-01 MOB-C + §8.4，框架胶水真机档）。
 *
 * 截屏感知（无障碍读屏在鸿蒙是系统接口-only，见实施方案 §8）：
 * - screenshot.capture（@kit.ArkUIKit，API 14+，CUSTOM_SCREEN_CAPTURE
 *   normal 级用户弹窗授权一次）可截当前屏 → base64 回执 → 后端多模态
 *   模型读图（端上不建 OCR 解析体系，接 §8 唯一可行增量）；
 * - 采集失败/未授权诚实结构化拒绝（capture_unavailable），不冒充有图；
 * - 截屏内容是全屏敏感信息：后端落敏感值打码口径（复用安卓 M3 凭据
 *   防线的后端侧既有链路），端上只负责采集与回传。
 */
import { screenshot } from '@kit.ArkUIKit';
import { image } from '@kit.ImageKit';
import { util } from '@kit.ArkTS';
import { common } from '@kit.AbilityKit';
import { fileIo } from '@kit.CoreFileKit';
import { DeviceActionExecutor, DeviceExecuteOutcome, errorOutcome, okOutcome } from './DeviceBridgeDispatcher';
import { Logger } from '../logger/Logger';

const TAG = 'ScreenCaptureExecutor';

/** 单边像素上限（降采样目标，超限按比例缩，有界带宽） */
const MAX_EDGE = 1280;

export class ScreenCaptureExecutor implements DeviceActionExecutor {
  readonly action = 'screen_capture';
  private context: common.UIAbilityContext;
  private logger: Logger = Logger.getInstance();

  constructor(context: common.UIAbilityContext) {
    this.context = context;
  }

  async execute(payload: Record<string, Object>): Promise<DeviceExecuteOutcome> {
    let pixelMap: image.PixelMap | undefined;
    try {
      pixelMap = await screenshot.capture();
      if (pixelMap === undefined) {
        return errorOutcome('capture_unavailable', '截屏采集失败（未授权或已停止）');
      }
      const size = pixelMap.getSize();
      const scale = Math.min(1, MAX_EDGE / Math.max(size.width, size.height));
      const encodeWidth = Math.max(1, Math.round(size.width * scale));
      const encodeHeight = Math.max(1, Math.round(size.height * scale));
      let b64: string;
      if (scale < 1) {
        const resized = await pixelMap.scale(encodeWidth / size.width, encodeHeight / size.height);
        b64 = await encodeToBase64Jpeg(resized, `${this.context.cacheDir}/neurova_capture_${Date.now()}.jpg`);
        resized.release();
      } else {
        b64 = await encodeToBase64Jpeg(pixelMap, `${this.context.cacheDir}/neurova_capture_${Date.now()}.jpg`);
      }
      if (b64.length === 0) {
        return errorOutcome('capture_failed', '截图编码失败');
      }
      const data: Record<string, Object> = {
        'screenshot_b64': b64,
        'width': encodeWidth,
        'height': encodeHeight,
      };
      return okOutcome(data);
    } catch (e) {
      const err = e as Error;
      this.logger.error(TAG, `截屏失败: ${err.message}`);
      return errorOutcome('capture_failed', err.message ?? '截屏失败');
    } finally {
      if (pixelMap !== undefined) {
        pixelMap.release();
      }
    }
  }
}

/** PixelMap → JPEG base64（经临时文件通道，鸿蒙无内存直编 API；全链路异步不阻塞事件循环） */
async function encodeToBase64Jpeg(map: image.PixelMap, path: string): Promise<string> {
  let file: fileIo.File | undefined = undefined;
  let packer: image.ImagePacker | undefined = undefined;
  try {
    file = await fileIo.open(path, fileIo.OpenMode.READ_WRITE | fileIo.OpenMode.CREATE);
    packer = image.createImagePacker();
    const opts: image.PackingOption = { format: 'image/jpeg', quality: 85 };
    await packer.packToFile(map, file, opts);
    const stat = await fileIo.stat(file.fd);
    const buffer = new ArrayBuffer(stat.size);
    await fileIo.read(file.fd, buffer);
    const helper = new util.Base64Helper();
    return await helper.encodeToString(new Uint8Array(buffer));
  } finally {
    if (packer !== undefined) {
      packer.release();
    }
    if (file !== undefined) {
      try {
        await fileIo.close(file);
      } catch (e) {
        // 关闭失败不掩盖主链结果
      }
      try {
        await fileIo.unlink(path);
      } catch (e) {
        // 临时文件清理失败不掩盖主链结果
      }
    }
  }
}