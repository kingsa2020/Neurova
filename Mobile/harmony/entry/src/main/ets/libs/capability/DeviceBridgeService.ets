/**
 * 设备桥服务——鸿蒙端装配（2026-11-23 计划卡 H1/H2/H3；MOB-C 审计修复）。
 *
 * 应用级常驻：监听总线上的 device:execute / device:cancel 帧 → 派发器执行 →
 * 经 WebSocketAdapter 同一连接回 device:result；ws:connected 时上报
 * device:hello 能力快照。与聊天页解耦——连接生命周期不再跟随页面栈
 * （H1：ChatPage 离页不再断连，本服务即应用级消费方）。
 *
 * MOB-C（审计修复）：
 * - hello 能力快照 = CapabilityAuthStore 已授权 ∩ 可宣称集（不再固定宣称）；
 * - 派发器接逐能力授权闸（默认全关，未授权动作 capability_disabled 拒绝）；
 * - screen_capture 截屏上报执行器注册（§8.4，截屏感知走截图不落 OCR）。
 */
import { common } from '@kit.AbilityKit';
import { EventBus } from '../bus/EventBus';
import { WebSocketAdapter } from '../adapters/WebSocketAdapter';
import { Logger } from '../logger/Logger';
import { StorageAdapter } from '../adapters/StorageAdapter';
import { DeviceBridgeDispatcher, DeviceActionExecutor } from './DeviceBridgeDispatcher';
import {
  ClipboardReadExecutor,
  ClipboardWriteExecutor,
  DeviceEnvExecutor,
  OpenUrlExecutor,
} from './DeviceCapabilityExecutors';
import { ScreenCaptureExecutor } from './ScreenCaptureExecutor';
import { CapabilityAuthStore, CLAIMED_CAPABILITIES } from './CapabilityAuthStore';
import { DeviceTaskWindowGate } from './DeviceTaskWindowGate';

const TAG = 'DeviceBridgeService';

export class DeviceBridgeService {
  private static instance?: DeviceBridgeService;
  private logger: Logger = Logger.getInstance();
  private bus: EventBus = EventBus.getInstance();
  private ws: WebSocketAdapter = WebSocketAdapter.getInstance();
  private dispatcher?: DeviceBridgeDispatcher;
  private authStore?: CapabilityAuthStore;
  private initPromise?: Promise<void>;
  private executeHandler?: (data: Object) => void;
  private connectedHandler?: (data: Object) => void;
  private foregroundHandler?: (data: Object) => void;
  private backgroundHandler?: (data: Object) => void;
  private taskHandler?: (data: Object) => void;
  private cancelHandler?: (data: Object) => void;
  private taskGate?: DeviceTaskWindowGate;
  private cancelledCommands: Set<string> = new Set();
  private pendingTaskId: string = '';

  private constructor() {
  }

  static getInstance(): DeviceBridgeService {
    if (DeviceBridgeService.instance === undefined) {
      DeviceBridgeService.instance = new DeviceBridgeService();
    }
    return DeviceBridgeService.instance;
  }

  /** EntryAbility/Index 启动时装配一次（异步等待存储初始化与能力恢复，NEW-MOB-7/C10） */
  init(context: common.UIAbilityContext): Promise<void> {
    if (this.dispatcher !== undefined) {
      return Promise.resolve();
    }
    if (this.initPromise !== undefined) {
      return this.initPromise;
    }
    this.initPromise = this.bootstrap(context);
    return this.initPromise;
  }

  private async bootstrap(context: common.UIAbilityContext): Promise<void> {
    try {
      const storage = StorageAdapter.getInstance();
      // MOB-C：能力授权仓（preferences 持久化，默认全关）；StorageAdapter.get 返回
      // Promise，必须 await ensureLoaded，否则恢复恒空
      const authStore = new CapabilityAuthStore(
        (key: string, value: string) => {
          storage.set(key, value).catch((e: Error) => {
            this.logger.error(TAG, `能力授权持久化失败: ${key}`, e);
          });
        },
        (key: string) => { return storage.get<string>(key, ''); },
      );
      await authStore.ensureLoaded();
      this.authStore = authStore;
      const executors: DeviceActionExecutor[] = [
        new OpenUrlExecutor(context),
        new ClipboardReadExecutor(),
        new ClipboardWriteExecutor(),
        new DeviceEnvExecutor(),
        // §8.4：截屏感知（截屏执行器在能力未授权时由派发器闸拒绝）
        new ScreenCaptureExecutor(context),
      ];
      const taskGate = new DeviceTaskWindowGate();
      this.taskGate = taskGate;
      this.dispatcher = new DeviceBridgeDispatcher(
        executors,
        (): string => this.appState(),
        128,
        (action: string): boolean => this.authStore !== undefined && this.authStore.isEnabled(action),
        taskGate,
      );

      this.connectedHandler = (_data: Object) => {
        this.sendHello();
      };
      this.executeHandler = (data: Object) => {
        this.handleFrame(data as Record<string, Object>);
      };
      // MOB-C：hello 恒报 foreground 的修复——app_state 跟随真实前后台
      this.foregroundHandler = (_data: Object) => {
        this.appIsForeground = true;
      };
      this.backgroundHandler = (_data: Object) => {
        this.appIsForeground = false;
      };
      this.taskHandler = (data: Object) => {
        this.handleTaskFrame(data as Record<string, Object>);
      };
      this.cancelHandler = (data: Object) => {
        this.handleCancelFrame(data as Record<string, Object>);
      };
      this.bus.on('ws:connected', this.connectedHandler);
      this.bus.on('device:execute', this.executeHandler);
      this.bus.on('device:task', this.taskHandler);
      this.bus.on('device:cancel', this.cancelHandler);
      this.bus.on('app:foreground', this.foregroundHandler);
      this.bus.on('app:background', this.backgroundHandler);
      this.logger.info(TAG, '设备桥服务已装配（MOB-C 能力闸 + H-03 任务窗口门 + 截屏上报）');
    } finally {
      this.initPromise = undefined;
    }
  }

  /** app_state 真实状态（MOB-C 审计修复） */
  private appIsForeground: boolean = true;
  private appState(): string {
    return this.appIsForeground ? 'foreground' : 'background';
  }

  /** 授权变更后重报 hello（能力快照与真实授权对齐） */
  reportCapabilitiesChanged(): void {
    if (this.authStore !== undefined) {
      this.sendHello();
    }
  }

  /** H-02：当前已授权能力（默认全关，与 hello 快照同一事实源） */
  getAuthorizedCapabilities(): string[] {
    return this.authStore !== undefined ? this.authStore.claimedCapabilities() : [];
  }

  /** H-02：端上可宣称能力全集（设置页渲染授权开关用） */
  allClaimedCapabilities(): string[] {
    return CLAIMED_CAPABILITIES.slice();
  }

  isCapabilityEnabled(action: string): boolean {
    return this.authStore !== undefined && this.authStore.isEnabled(action);
  }

  /** H-02：设置页切换能力授权 → 写 CapabilityAuthStore → 重报 hello */
  setCapabilityEnabled(action: string, enabled: boolean): void {
    if (this.authStore === undefined) {
      return;
    }
    this.authStore.setEnabled(action, enabled);
    this.reportCapabilitiesChanged();
  }

  /** H-03：向服务端申请显式任务窗口（start 帧；armed 以服务端 active 回执为准） */
  startTaskWindow(): string {
    const taskId = `harmony-${Date.now()}-${Math.floor(Math.random() * 100000)}`;
    this.pendingTaskId = taskId;
    const frame: Record<string, Object> = {
      'type': 'device:task',
      'action': 'start',
      'task_id': taskId,
      'app_state': this.appState(),
    };
    this.ws.send(JSON.stringify(frame));
    return taskId;
  }

  /** H-03：结束当前任务窗口（end 帧；本地 armed 以服务端 ended 回执解除） */
  endTaskWindow(): void {
    const armedId = this.taskGate !== undefined ? this.taskGate.currentTaskId() : '';
    const taskId = armedId.length > 0 ? armedId : this.pendingTaskId;
    if (taskId.length === 0) {
      return;
    }
    const frame: Record<string, Object> = {
      'type': 'device:task',
      'action': 'end',
      'task_id': taskId,
      'app_state': this.appState(),
    };
    this.ws.send(JSON.stringify(frame));
    this.pendingTaskId = '';
  }

  /** H-03：消费 device:task（active 武装 / ended·error 解除；expires_at 秒或毫秒） */
  private handleTaskFrame(frame: Record<string, Object>): void {
    const gate = this.taskGate;
    if (gate === undefined) {
      return;
    }
    const taskId = String(frame['task_id'] ?? '');
    if (taskId.length === 0) {
      return;
    }
    const status = String(frame['status'] ?? '');
    const action = String(frame['action'] ?? '');
    if (status === 'active' && (action === 'start' || action === 'renew' || action.length === 0)) {
      const raw = frame['expires_at'] !== undefined ? frame['expires_at'] : frame['window_expires_at'];
      const value = Number(raw ?? 0);
      const expiresMs = value > 0 && value < 100_000_000_000 ? value * 1000 : value;
      gate.arm(taskId, expiresMs);
      return;
    }
    if (status === 'ended' || status === 'error' || action === 'end' || action === 'cancel') {
      gate.disarm(taskId);
    }
  }

  /** H-03：消费 device:cancel（标记在途命令取消 + 解除匹配任务窗口） */
  private handleCancelFrame(frame: Record<string, Object>): void {
    const commandId = String(frame['command_id'] ?? '');
    const taskId = String(frame['task_id'] ?? '');
    if (commandId.length > 0) {
      this.cancelledCommands.add(commandId);
    }
    if (taskId.length > 0 && this.taskGate !== undefined) {
      this.taskGate.disarm(taskId);
    }
  }

  private handleFrame(frame: Record<string, Object>): void {
    const dispatcher = this.dispatcher;
    if (dispatcher === undefined) {
      return;
    }
    dispatcher.handleFrame(frame).then((result) => {
      if (result !== null) {
        const commandId = String(result['command_id'] ?? '');
        if (commandId.length > 0 && this.cancelledCommands.has(commandId)) {
          this.cancelledCommands.delete(commandId);
          const cancelled: Record<string, Object> = {
            'type': 'device:result',
            'command_id': commandId,
            'status': 'error',
            'data': {},
            'error': { 'code': 'cancelled', 'message': '命令已取消' },
          };
          this.ws.send(JSON.stringify(cancelled));
          return;
        }
        this.ws.send(JSON.stringify(result));
      }
    }).catch((e: Error) => {
      this.logger.error(TAG, `设备命令处理失败: ${e.message}`);
    });
  }

  private sendHello(): void {
    const capabilities = this.authStore !== undefined ? this.authStore.claimedCapabilities() : [];
    const hello: Record<string, Object> = {
      'type': 'device:hello',
      'platform': 'harmony',
      'protocol_version': 1,
      'capabilities': capabilities,
      'app_state': this.appState(),
    };
    this.ws.send(JSON.stringify(hello));
    this.logger.info(TAG, `device:hello 已上报 (capabilities=${capabilities.join(',')})`);
  }
}