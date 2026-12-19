/**
 * 鸿蒙端能力授权仓（2026-12-01 MOB-C 审计修复，纯逻辑 Node 可测）。
 *
 * 对齐安卓 DeviceAuthStore D4 口径：端上能力默认全关——hello 只上报用户
 * 开启的子集，未开启的动作在派发器直接拒绝（capability_disabled），
 * 与后端总闸构成双闸。
 *
 * 存储适配（preferences 持久化）由服务装配点注入；本类只管内存 + 读写回调。
 */

/** 端上可宣称的能力全集（hello 只能报已实现 ∩ 已授权） */
export const CLAIMED_CAPABILITIES: string[] =
  ['open_url', 'clipboard_read', 'clipboard_write', 'device_env', 'screen_capture'];

export class CapabilityAuthStore {
  private granted: Map<string, boolean> = new Map();
  private persist: (key: string, value: string) => void;
  private load: (key: string) => string | Promise<string>;
  private pendingLoad: Promise<void> = Promise.resolve();

  constructor(
    persist: (key: string, value: string) => void,
    load: (key: string) => string | Promise<string>,
  ) {
    this.persist = persist;
    this.load = load;
    // 启动恢复（MOB-C：能力开关不随进程死亡消失）；StorageAdapter.get 返回
    // Promise 时必须等待落定，否则 capability 恢复恒空（NEW-MOB-7/C10）。
    const raw: string | Promise<string> = load(STORE_KEY);
    if (typeof raw === 'string') {
      this.applyRaw(raw);
    } else {
      this.pendingLoad = raw
        .then((text: string) => { this.applyRaw(text); })
        .catch(() => {});
    }
  }

  /** 等待异步持久化恢复完成（同步 load 时立即 resolve）。 */
  async ensureLoaded(): Promise<void> {
    await this.pendingLoad;
  }

  private applyRaw(raw: string): void {
    if (raw.length === 0) return;
    this.granted.clear();
    const fields = raw.split(',');
    for (const field of fields) {
      if (field.length > 0) {
        this.granted.set(field, true);
      }
    }
  }

  /** 是否已授权（默认全关） */
  isEnabled(action: string): boolean {
    return this.granted.get(action) === true;
  }

  /** 授权/撤销（持久化，空集写空串） */
  setEnabled(action: string, enabled: boolean): void {
    if (enabled) {
      this.granted.set(action, true);
    } else {
      this.granted.delete(action);
    }
    const fields: string[] = [];
    this.granted.forEach((value: boolean, key: string) => {
      if (value) {
        fields.push(key);
      }
    });
    this.persist(STORE_KEY, fields.join(','));
  }

  /** hello 能力快照 = 已授权 ∩ 可宣称集 */
  claimedCapabilities(): string[] {
    const out: string[] = [];
    for (const capability of CLAIMED_CAPABILITIES) {
      if (this.isEnabled(capability)) {
        out.push(capability);
      }
    }
    return out;
  }
}

const STORE_KEY = 'device_bridge.capabilities';