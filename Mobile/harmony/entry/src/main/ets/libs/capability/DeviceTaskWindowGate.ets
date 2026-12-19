/**
 * DeviceTaskWindowGate - 鸿蒙端本地任务窗口 armed 门（H-03，与 Android ExecutorGate 对等）。
 *
 * 边界：
 * - 只有服务端 device:task 确认 active 的任务窗口才允许武装（taskId + expires_at）；
 * - 本地闲置超时（默认 60s）未收到新命令自动解除，每次有效命令活动续期；
 * - 窗口到期时间以服务端为准（min(服务端到期, 本地闲置)），不得晚于服务端；
 * - 纯逻辑无 Kit 依赖，Node 直跑可测。
 */
export class DeviceTaskWindowGate {
  private idleTimeoutMs: number;
  private clock: () => number;
  private taskId: string = '';
  private windowExpiresAtMs: number = 0;
  private idleUntilMs: number = 0;

  constructor(idleTimeoutMs: number = 60_000, clock: () => number = (): number => Date.now()) {
    this.idleTimeoutMs = idleTimeoutMs;
    this.clock = clock;
  }

  /** 收到 device:task active 确认：武装窗口；taskId 为空或已过期返回 false。 */
  arm(taskId: string, expiresAtMs: number): boolean {
    const now = this.clock();
    if (taskId.length === 0 || expiresAtMs <= now) {
      this.disarm();
      return false;
    }
    this.taskId = taskId;
    this.windowExpiresAtMs = expiresAtMs;
    this.idleUntilMs = Math.min(expiresAtMs, now + this.idleTimeoutMs);
    return true;
  }

  /** 每次命令活动续期（只续当前匹配且仍 armed 的窗口，且不超过服务端到期）。 */
  onActivity(taskId: string): void {
    if (taskId.length === 0 || taskId !== this.taskId || !this.isArmed(taskId)) {
      return;
    }
    this.idleUntilMs = Math.min(this.windowExpiresAtMs, this.clock() + this.idleTimeoutMs);
  }

  /** 解除武装：传 taskId 时仅在匹配当前窗口时解除。 */
  disarm(taskId?: string): void {
    if (taskId !== undefined && taskId !== this.taskId) {
      return;
    }
    this.taskId = '';
    this.windowExpiresAtMs = 0;
    this.idleUntilMs = 0;
  }

  /** 当前是否 armed；传 taskId 时要求匹配。 */
  isArmed(taskId?: string): boolean {
    const now = this.clock();
    if (this.taskId.length === 0 || now > this.idleUntilMs || now > this.windowExpiresAtMs) {
      return false;
    }
    return taskId === undefined || taskId === this.taskId;
  }

  /** 命令进入执行前校验：窗口 armed 且命令携带的到期时间未过期。 */
  acceptsCommand(taskId: string, windowExpiresAtMs: number): boolean {
    if (!this.isArmed(taskId)) {
      return false;
    }
    if (windowExpiresAtMs > 0 && windowExpiresAtMs <= this.clock()) {
      return false;
    }
    return true;
  }

  currentTaskId(): string {
    return this.isArmed() ? this.taskId : '';
  }
}
